"""LLM calls for the Generate-CoverLetter pipeline (webapp).

Two modes:

- TEMPLATE mode — the user uploaded a cover letter and (optionally) marked
  placeholders. The LLM returns new values for those placeholders and — for
  docx uploads with tables — a list of table actions (add/delete rows, edit
  cells) following the protocol validated in ``prototyping/table_actions``
  and ported to ``backend/api/table_actions.py``.

- FREEFORM mode — no upload; the LLM writes a complete cover letter as plain
  text. Personal details it must never see are written as neutral markers
  (e.g. ``[NAME]``) and substituted locally after generation.

Shared with resume tailoring: model selection, faux semantics, typography
rules. NOT shared: mod_deg (ignored for cover letters — the letter is
rewritten to fit the posting, there is no "degree" knob).

Page constraints (docx/tex uploads only): ``CL_CALL_RETRY`` asks for a
shorter letter; the router drives up to 2 automatic retries (3 LLM calls
total, mirroring the resume pipeline). txt has no pages, so no retries.
"""

from __future__ import annotations

from .AI_API.api_scripts.api_gateway import ask_json
from .LLM_CALL import _resolve_model, append_user_instructions, payload_json
from backend.loading_spinner import with_loading


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------

def _placeholders_schema(placeholders: dict) -> dict:
    return {
        "type": "object",
        "properties": {k: {"type": "string"} for k in placeholders},
        "required": list(placeholders.keys()),
        "additionalProperties": False,
    }


# One flat action object; sentinel values for unused fields (strict-mode
# compatible across all providers — no anyOf/oneOf). Kept in lockstep with
# backend/api/table_actions.py.
_ACTION_ITEM_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["add_row", "delete_row", "edit_cell"]},
        "table_index": {"type": "integer"},
        "row_index": {"type": "integer"},
        "col_index": {"type": "integer"},
        "cell_texts": {"type": "array", "items": {"type": "string"}},
        "new_text": {"type": "string"},
        "row_text_hint": {"type": "string"},
    },
    "required": [
        "action", "table_index", "row_index", "col_index",
        "cell_texts", "new_text", "row_text_hint",
    ],
    "additionalProperties": False,
}


def build_template_schema(placeholders: dict, with_actions: bool) -> dict:
    """Combined strict schema: placeholder values (+ table actions) + summary.

    The ``placeholders`` property is only present when the user marked at
    least one tailor placeholder (an empty strict object upsets some
    providers); ``actions`` only when the upload actually has tables.
    """
    props: dict = {}
    required: list[str] = []
    if placeholders:
        props["placeholders"] = _placeholders_schema(placeholders)
        required.append("placeholders")
    if with_actions:
        props["actions"] = {"type": "array", "items": _ACTION_ITEM_SCHEMA}
        required.append("actions")
    props["changes_made"] = {"type": "string"}
    required.append("changes_made")
    props["changes_summary"] = {"type": "string"}
    required.append("changes_summary")
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


FREEFORM_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "cover_letter_text": {"type": "string"},
        "changes_made": {"type": "string"},
        "changes_summary": {"type": "string"},
    },
    "required": ["cover_letter_text", "changes_made", "changes_summary"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# Prompt sections
# ---------------------------------------------------------------------------

# KNOB prompt.cover_letter: cover-letter prompts: shared rules here; template, freeform (letter length) and retry sections below
_SHARED_RULES = """
------------------------------------------------------------
SHARED RULES
------------------------------------------------------------
    TRUTHFULNESS / FAUX MODE (faux)
    - faux=false: only draw on facts present in the tailored resume, the cover letter, or the
      Additional Candidate Context (ACC). Rephrase and reframe aggressively, but invent nothing.
    - faux=true: you may introduce skills or experience that are plausible given the candidate's
      profile and directly relevant to the job posting. Keep inventions modest and credible.

    TYPOGRAPHY
    - Do not use em dashes (U+2014), en dashes (U+2013), figure dashes, horizontal bars, or any
      other long Unicode hyphen/dash characters. Use an ASCII hyphen-minus (-), commas,
      semicolons, or parentheses instead.
    - No emojis, emoticons, or kaomoji.

    VOICE
    - Confident, specific, professional. No cliches ("I am writing to express..."), no filler.
    - Mirror the job posting's key requirements with concrete evidence from the resume/ACC.
"""

_TEMPLATE_SYSTEM = """
GOAL
    You are a cover-letter tailoring engine. The user uploaded a cover letter and marked a set of
    Jinja2-style placeholder fields. Rewrite the placeholder values so the letter targets the job
    posting, using the candidate's TAILORED RESUME and ACC as the source of truth.

INPUT (JSON object)
    - cover_letter: the full cover-letter text. Placeholder tokens look like {{ key }}.
    - placeholders: {key: current_text} — the fields you must rewrite. May be empty.
    - table_state: JSON state of every table in the document (docx only; may be absent).
    - tailored_resume: the candidate's resume AFTER tailoring to this posting. Personal details
      are masked as [MARKERS]; ignore the markers, never copy them into your output.
    - job_posting, acc, faux: as described below.

OUTPUT (JSON object, strict schema)
    - "placeholders": every input placeholder key with its rewritten value (only when the input
      had placeholders).
    - "actions": table actions (only when table_state was provided; may be an empty array).
    - "changes_made": a numbered list summarizing what changed and why. Include one entry per
      changed placeholder and one per table action. Write NONE for untouched placeholders.
    - "changes_summary": at most 2-3 sentences of plain prose (no list, no key names) giving
      the higher-level picture: what the letter now emphasises, which posting requirements it
      answers, and what was cut. It complements changes_made, it does not repeat it.

PLACEHOLDER RULES
    - Return exactly the same keys as the input "placeholders" object — no more, no less.
    - Do not modify or copy any {{ token }} that is NOT one of your keys (sensitive-field tokens
      are resolved later in the pipeline). Never emit {{ }} syntax inside your values.
    - Keep each value consistent with its role in the letter (a greeting stays a greeting, a
      body paragraph stays a body paragraph).
"""

_ACTIONS_PROTOCOL = """
------------------------------------------------------------
TABLE ACTION PROTOCOL (docx tables)
------------------------------------------------------------
    You may restructure the document's tables with a list of actions. Typical use: a
    requirement-vs-qualification table should gain rows for posting requirements you can match
    and lose rows that are irrelevant to this posting.

    Semantics — actions are applied SEQUENTIALLY: each action sees the table as modified by the
    previous ones. Row and column indices are 0-based.

    - add_row: insert a new row so it lands at row_index (0..rows; rows = append at end).
      cell_texts must contain exactly one string per column. Formatting is cloned from the row
      at that position (header styling from row 0 is never cloned).
      Unused fields: col_index=-1, new_text="", row_text_hint="".
    - delete_row: remove the row at row_index. SAFETY ECHO REQUIRED: set row_text_hint to the
      row's CURRENT text — all cell texts joined by " | " — exactly as it exists when this
      action runs (account for your own earlier actions). Mismatched hints are rejected.
      Unused fields: col_index=-1, cell_texts=[], new_text="".
    - edit_cell: replace the text of cell (row_index, col_index) with new_text, keeping the
      cell's formatting. Unused fields: cell_texts=[], row_text_hint="".

    RESTRICTIONS
    - Never target a row or cell whose text contains a {{ token }} — that content is managed by
      its placeholder; such actions are rejected. Never write {{ }} syntax in cell_texts/new_text.
    - Do not delete header rows. Keep tables coherent (no zero-row tables).
    - Prefer a small number of high-value actions. An empty actions array is fine.
"""

_FREEFORM_SYSTEM = """
GOAL
    You are a cover-letter writing engine. The candidate did NOT upload a cover letter. Write a
    complete, ready-to-send cover letter from scratch, targeted at the job posting, using the
    candidate's TAILORED RESUME and ACC as the source of truth.

INPUT (JSON object)
    - tailored_resume: the candidate's resume AFTER tailoring to this posting. Personal details
      are masked as [MARKERS] (e.g. [NAME]); treat them as the real values without knowing them.
    - job_posting, acc, faux: as described below.
    - markers: the list of neutral markers available to you.

OUTPUT (JSON object, strict schema)
    - "cover_letter_text": the complete letter as plain text (no markdown, no HTML).
    - "changes_made": 2-4 numbered lines summarizing how the letter targets this posting.
    - "changes_summary": at most 2-3 sentences of plain prose (no list) describing the overall
      angle of the letter: the main strengths it leads with and which posting requirements it
      answers. It complements changes_made, it does not repeat it.

LETTER RULES
    - Structure: greeting, 2-4 body paragraphs, closing + signature line.
    - Length: roughly 250-400 words. Concise beats long.
    - PERSONAL DETAILS: you do not know the candidate's name or contact details. Wherever one
      belongs, write the corresponding marker from the provided markers list VERBATIM (e.g.
      [NAME] in the signature). The pipeline substitutes real values locally afterwards.
      Do not invent names, addresses, phone numbers, or emails.
    - Address the company/role from the job posting when identifiable; otherwise stay generic
      ("Dear Hiring Manager").
"""

_PAGE_TARGET_SECTION = """
------------------------------------------------------------
PAGE TARGET
------------------------------------------------------------
    The rendered cover letter must fit within {pages} page(s). Be concise; avoid padding and
    redundancy. Shorter paragraphs and tighter sentences are preferred.
"""

_RETRY_SECTION = """
------------------------------------------------------------
PAGE CONSTRAINT RETRY (attempt {attempt} of {max_attempts})
------------------------------------------------------------
    The rendered cover letter came out at {actual_pages} page(s) — last page approximately
    {fill_pct_display}% filled — but the target is {target_pages} page(s).

    The placeholder values below are YOUR OWN previous output. Shorten aggressively:
    - Cut the least essential sentences entirely; merge overlapping points.
    - Tighten every remaining sentence (shorter synonyms, drop qualifiers).
    - If tables are in play, prefer deleting less-relevant rows over adding any.
    - Do not drop the greeting, closing, or signature.
"""


# ---------------------------------------------------------------------------
# Public call interface
# ---------------------------------------------------------------------------

@with_loading("Generating cover letter")
def CL_CALL_TEMPLATE(
    payload: dict,
    model: str | None = None,
    page_hint: int | None = None,
    table_state: list[dict] | None = None,
    retry_info: dict | None = None,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
) -> dict:
    """Template-mode call (uploaded cover letter).

    *payload* keys: cover_letter, placeholders, tailored_resume, job_posting,
    acc, faux (+ table_state added here when provided).
    *retry_info* (page retries): {attempt, max_attempts, actual_pages,
    target_pages, last_page_fill_pct}.

    Returns {placeholders?, actions?, changes_made, changes_summary} — missing
    keys are normalized to {} / [] / "".
    """
    selected = _resolve_model(model)
    with_actions = bool(table_state)
    schema = build_template_schema(payload.get("placeholders") or {}, with_actions)

    system = _TEMPLATE_SYSTEM + _SHARED_RULES
    if with_actions:
        system += _ACTIONS_PROTOCOL
    if page_hint is not None:
        system += _PAGE_TARGET_SECTION.format(pages=page_hint)
    if retry_info is not None:
        system += _RETRY_SECTION.format(
            attempt=retry_info["attempt"],
            max_attempts=retry_info["max_attempts"],
            actual_pages=retry_info["actual_pages"],
            target_pages=retry_info["target_pages"],
            fill_pct_display=round(retry_info["last_page_fill_pct"] * 100),
        )

    body = dict(payload)
    if with_actions:
        body["table_state"] = table_state

    resp = ask_json(
        selected,
        append_user_instructions(payload_json(body), additional_instructions, final_instructions),
        schema,
        system=system,
    )
    resp.setdefault("placeholders", {})
    resp.setdefault("actions", [])
    resp.setdefault("changes_made", "")
    resp.setdefault("changes_summary", "")
    return resp


@with_loading("Generating cover letter")
def CL_CALL_FREEFORM(
    payload: dict,
    markers: list[str],
    model: str | None = None,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
) -> dict:
    """Freeform-mode call (no uploaded cover letter) → plain-text letter.

    *markers* are the neutral placeholders (e.g. ``["[NAME]", "[EMAIL]"]``)
    the LLM may use for personal details; the caller substitutes them locally.
    """
    selected = _resolve_model(model)
    body = dict(payload)
    body["markers"] = markers
    system = _FREEFORM_SYSTEM + _SHARED_RULES
    resp = ask_json(
        selected,
        append_user_instructions(payload_json(body), additional_instructions, final_instructions),
        FREEFORM_SCHEMA,
        system=system,
    )
    resp.setdefault("cover_letter_text", "")
    resp.setdefault("changes_made", "")
    resp.setdefault("changes_summary", "")
    return resp
