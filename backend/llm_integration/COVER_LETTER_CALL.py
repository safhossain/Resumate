"""LLM calls for the Generate-CoverLetter pipeline (webapp).

Two modes:

- TEMPLATE mode: the user uploaded a cover letter and marked placeholders.
  The LLM writes the placeholder values. Docx tables whose data rows are all
  placeholders ("requirement tables") are written as a free-length list of
  rows (``tables``): the router fills the existing rows and adds or deletes
  rows to match. Other docx tables keep the older table-action protocol
  (add/delete rows, edit cells) from ``backend/api/table_actions.py``.
- FREEFORM mode: no upload; the LLM writes a complete plain-text letter.
  Personal details are written as neutral markers (e.g. ``[NAME]``) and
  substituted locally after generation.

Voice: the system prompt carries a VOICE GUIDE loaded at call time from
``backend/resources/cover_letter_voice.md`` (gitignored, personal) or, when
that file is missing, the generic ``cover_letter_voice_default.md`` next to
this module. The router redacts sensitive values from it before sending.

Separation of duties, as for resumes: the first call writes the letter at a
higher effort; ``CL_RETRY`` only fits it to the page from layout measurements
and returns edits; ``CL_REPAIR`` rewrites values that broke the voice guide's
strip list. mod_deg does not apply to cover letters; the resume's Additional
Instructions do not either (the letter has its own instructions box).
"""

from __future__ import annotations

from pathlib import Path

from .AI_API.api_scripts.api_gateway import ask_json
from .LLM_CALL import (
    EFFORT,
    _format_lengths,
    _format_mbp_analysis,
    _resolve_model,
    append_additional_instructions,
    merge_edits,
    payload_json,
)
from .output_checks import fix_text, fix_typography
from backend.loading_spinner import with_loading

# KNOB cover_letter.voice_guide: personal voice guide path (gitignored) and the committed generic fallback
VOICE_GUIDE_PATH = Path(__file__).resolve().parents[1] / "resources" / "cover_letter_voice.md"
DEFAULT_VOICE_GUIDE_PATH = Path(__file__).resolve().parent / "cover_letter_voice_default.md"

CL_INSTRUCTIONS_TITLE = "COVER LETTER INSTRUCTIONS"


def cell_key(table_id: str, row: int, col: int) -> str:
    """Flat key for one requirement-table cell (1-based row/col), as the
    page-fit and repair prompts show it."""
    return f"{table_id} row {row} col {col}"


def load_voice_guide() -> tuple[str, str]:
    """Return ``(text, source)``; source is ``"custom"`` or ``"default"``.

    Read on every call, so editing the file needs no restart.
    """
    try:
        text = VOICE_GUIDE_PATH.read_text(encoding="utf-8").strip()
        if text:
            return text, "custom"
    except OSError:
        pass
    return DEFAULT_VOICE_GUIDE_PATH.read_text(encoding="utf-8").strip(), "default"


def voice_guide_status() -> dict:
    """What the UI shows: whether a personal guide is in use, and where it goes."""
    _, source = load_voice_guide()
    return {"custom": source == "custom", "path": "backend/resources/cover_letter_voice.md"}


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


def _rows_schema(cols: int) -> dict:
    names = [f"col_{i + 1}" for i in range(cols)]
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {n: {"type": "string"} for n in names},
            "required": names,
            "additionalProperties": False,
        },
    }


def _tables_schema(list_tables: list[dict]) -> dict:
    return {
        "type": "object",
        "properties": {lt["id"]: _rows_schema(lt["cols"]) for lt in list_tables},
        "required": [lt["id"] for lt in list_tables],
        "additionalProperties": False,
    }


# One flat action object; sentinel values for unused fields (strict-mode
# compatible across all providers, no anyOf/oneOf). Kept in lockstep with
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


def build_template_schema(
    placeholders: dict, with_actions: bool, list_tables: list[dict] | None = None,
) -> dict:
    """Strict schema: placeholder values (+ requirement-table rows) (+ actions) + summary.

    Each property is present only when it applies (an empty strict object
    upsets some providers).
    """
    props: dict = {}
    required: list[str] = []
    if placeholders:
        props["placeholders"] = _placeholders_schema(placeholders)
        required.append("placeholders")
    if list_tables:
        props["tables"] = _tables_schema(list_tables)
        required.append("tables")
    if with_actions:
        props["actions"] = {"type": "array", "items": _ACTION_ITEM_SCHEMA}
        required.append("actions")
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
        "changes_summary": {"type": "string"},
    },
    "required": ["cover_letter_text", "changes_summary"],
    "additionalProperties": False,
}


def _edits_schema(keys: list[str]) -> dict:
    key_schema: dict = {"type": "string"}
    if keys:
        key_schema["enum"] = list(keys)
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"key": key_schema, "value": {"type": "string"}},
            "required": ["key", "value"],
            "additionalProperties": False,
        },
    }


def build_retry_schema(editable_keys: list[str], list_tables: list[dict] | None) -> dict:
    props: dict = {"edits": _edits_schema(editable_keys)}
    required = ["edits"]
    if list_tables:
        props["tables"] = _tables_schema(list_tables)
        required.append("tables")
    props["changes_summary"] = {"type": "string"}
    required.append("changes_summary")
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


# ---------------------------------------------------------------------------
# Prompt sections
# ---------------------------------------------------------------------------

# KNOB prompt.cover_letter: cover-letter prompts: core rules, template / freeform / requirement-table sections, page target
_CORE = """
You write the candidate's cover letter for one job posting. The letter must sound like the
candidate wrote it: follow the VOICE GUIDE at the end of these instructions closely. It was
distilled from letters the candidate rewrote by hand, so where it disagrees with your habits about
how a cover letter "should" sound, the guide wins.

SOURCES (in the JSON input)
    tailored_resume  The candidate's resume, already tailored to this posting. Personal details are
                     masked as [MARKERS]; never copy a marker into the letter unless told to.
    acc              Additional Candidate Context: the candidate's own notes, with far more detail
                     than the resume. The best letter material is usually here: the story behind a
                     project, how long they have used something, what they built themselves, where
                     they are still thin.
    job_posting      The posting (pay, benefits and legal boilerplate already removed). Notice its
                     tone: a casual startup posting allows a more casual letter than a bank's.
    target           Company and role.
    keywords         The posting's main screening terms, found while tailoring the resume. Context
                     only: a letter does not need to hit them and must not read like a keyword list.
    faux             See TRUTH.

HOW TO WORK
    1. Decide what this employer most needs, and pick the two or three things about the candidate
       that answer it best. Prefer evidence the resume does not already spell out.
    2. Do not restate the resume. A letter adds what a resume cannot say: why this role, how the
       candidate works, honest sizing of their experience, a gap and how they would close it.
    3. Every letter is written for its posting. Do not fall back on a stock opener, a stock
       paragraph or the same two projects every time.

TRUTH
    faux=false  Every fact comes from the tailored resume, the ACC or the cover letter itself.
    faux=true   Modest, plausible additions are allowed, but never invented metrics, headcounts
                or awards.

TYPOGRAPHY
    No em dashes, en dashes or other long dashes (use a spaced hyphen " - ", a comma or
    parentheses). No emojis. No markdown.
"""

_TEMPLATE_SECTION = """
TEMPLATE MODE
    The candidate uploaded their own cover letter and marked some spans as placeholders. You write
    the placeholder values; all other text in the letter stays exactly as it is.
    cover_letter   The full letter with each placeholder as a token, {{ key }} (or ((( key ))) in
                   LaTeX). A token that is not one of your keys is a personal detail (name, phone,
                   email, date) filled in later: never write those yourself, and never write
                   {{ }} syntax in a value.
    placeholders   {key: current text}. The current text may be a stub or an old letter's text;
                   either way, write fresh content for this posting. Keep each value in its role:
                   a greeting stays a greeting, a body paragraph a paragraph, an address line an
                   address line (fill it from the posting).

OUTPUT (strict JSON)
    placeholders     Every key with its value (present when the letter has placeholders).
    tables           Present when the letter has requirement tables. See REQUIREMENT TABLES.
    actions          Present when the letter has other tables. See TABLE ACTION PROTOCOL.
    changes_summary  2 to 3 sentences of plain prose: the angle of this letter, which requirements
                     it answers, and with what evidence.
"""

_LIST_TABLES_SECTION = """
REQUIREMENT TABLES
    The input "tables" describes table(s) whose data rows you write as a list: in the output,
    tables.<id> is an array of rows, each row an object with one string per column (col_1,
    col_2, ...) in the header's column order. The header stays as it is.
    - The number of rows is yours. Write one row per requirement worth answering, usually 3 to 5;
      fewer for a short posting, more only when the posting truly has more must-haves. The
      current rows are only a format hint (often stubs), not a count to keep.
    - Put the strongest rows first. If the letter runs long, rows are the first thing cut.
    - An empty array removes the whole table. Do that only when a table makes no sense for this
      posting, and then do not introduce a table in the text.
"""

_ACTIONS_PROTOCOL = """
TABLE ACTION PROTOCOL (other docx tables, listed in table_state)
    You may restructure these tables with a list of actions, applied in order (each action sees
    the table as modified by the previous ones; indices are 0-based).
    - add_row: insert a row so it lands at row_index (0..rows; rows = append). cell_texts holds
      exactly one string per column. Unused: col_index=-1, new_text="", row_text_hint="".
    - delete_row: remove the row at row_index. row_text_hint MUST be the row's current text
      (cell texts joined by " | ") at that point, or the action is rejected. Unused:
      col_index=-1, cell_texts=[], new_text="".
    - edit_cell: replace cell (row_index, col_index) with new_text. Unused: cell_texts=[],
      row_text_hint="".
    Never target a cell holding a {{ token }} and never write {{ }} syntax. Never delete header
    rows or leave a table empty. Never target a requirement table (those are in "tables").
    Prefer a few high-value actions; an empty array is fine.
"""

_FREEFORM_SECTION = """
FREEFORM MODE
    The candidate did not upload a cover letter. Write the complete letter as plain text: a
    greeting, a few short paragraphs, a closing and a signature. Usually 200 to 350 words.
    - Where a personal detail belongs (signature, contact line), write the matching marker from
      "markers" verbatim, e.g. [CANDIDATE_NAME]; the pipeline fills it in locally. Never invent a
      name, address, phone number or email.
    - Address the company and role from the posting when known, otherwise "Dear Hiring Manager".
    - Plain text has no tables. If a requirements list suits the posting, write short lines such
      as: "Requirement" - answer.

OUTPUT (strict JSON)
    cover_letter_text  The complete letter as plain text.
    changes_summary    2 to 3 sentences of plain prose: the angle of this letter, which
                       requirements it answers, and with what evidence.
"""

_PAGE_TARGET_SECTION = """
PAGE TARGET
    The rendered letter must fit on @@PAGES@@ page(s). A later pass trims it if needed, but the
    voice guide prefers short letters anyway: write to fit.
"""


def _voice_block(voice_guide: str) -> str:
    return (
        "\n============================================================\n"
        "VOICE GUIDE (follow closely)\n"
        "============================================================\n"
        + voice_guide.strip()
        + "\n"
    )


# ---------------------------------------------------------------------------
# Public call interface
# ---------------------------------------------------------------------------

def _rows_from_resp(raw_tables: dict, list_tables: list[dict]) -> dict[str, list[list[str]]]:
    """``{id: [{col_1..}]}`` -> ``{id: [[cell, ...]]}``, typography-fixed, blank rows dropped."""
    out: dict[str, list[list[str]]] = {}
    for lt in list_tables:
        rows = []
        for r in (raw_tables or {}).get(lt["id"]) or []:
            if not isinstance(r, dict):
                continue
            cells = [fix_text(str(r.get(f"col_{i + 1}", "") or "")) for i in range(lt["cols"])]
            if any(c.strip() for c in cells):
                rows.append(cells)
        out[lt["id"]] = rows
    return out


@with_loading("Generating cover letter")
def CL_CALL_TEMPLATE(
    payload: dict,
    model: str | None = None,
    page_hint: int | None = None,
    table_state: list[dict] | None = None,
    list_tables: list[dict] | None = None,
    voice_guide: str = "",
    cl_instructions: str | None = None,
) -> dict:
    """Template-mode first call.

    *payload* keys: cover_letter, placeholders, tailored_resume, job_posting,
    target, acc, keywords, faux (+ table_state / tables added here).
    *list_tables*: ``[{id, table_index, cols, header, current_rows}]``.

    Returns ``{placeholders, tables, actions, changes_summary}`` with missing
    keys normalized; ``tables`` is ``{id: [[cell, ...], ...]}``.
    """
    selected = _resolve_model(model)
    list_tables = list_tables or []
    with_actions = bool(table_state)
    schema = build_template_schema(payload.get("placeholders") or {}, with_actions, list_tables)

    system = _CORE + _TEMPLATE_SECTION
    if list_tables:
        system += _LIST_TABLES_SECTION
    if with_actions:
        system += _ACTIONS_PROTOCOL
    if page_hint is not None:
        system += _PAGE_TARGET_SECTION.replace("@@PAGES@@", str(page_hint))
    system += _voice_block(voice_guide)

    body = dict(payload)
    if with_actions:
        body["table_state"] = table_state
    if list_tables:
        body["tables"] = {
            lt["id"]: {"header": lt["header"], "columns": lt["cols"], "current_rows": lt["current_rows"]}
            for lt in list_tables
        }

    resp = ask_json(
        selected,
        append_additional_instructions(payload_json(body), cl_instructions, CL_INSTRUCTIONS_TITLE),
        schema,
        system=system,
        effort=EFFORT["cover_letter"],
    )
    originals = payload.get("placeholders") or {}
    placeholders, _ = fix_typography(resp.get("placeholders") or {}, originals)
    return {
        "placeholders": placeholders,
        "tables": _rows_from_resp(resp.get("tables") or {}, list_tables),
        "actions": resp.get("actions") or [],
        "changes_summary": resp.get("changes_summary", ""),
    }


@with_loading("Generating cover letter (freeform)")
def CL_CALL_FREEFORM(
    payload: dict,
    markers: list[str],
    model: str | None = None,
    voice_guide: str = "",
    cl_instructions: str | None = None,
) -> dict:
    """Freeform-mode call. *payload* keys: tailored_resume, job_posting, target,
    acc, keywords, faux. Returns ``{cover_letter_text, changes_summary}``."""
    selected = _resolve_model(model)
    body = {**payload, "markers": markers}
    resp = ask_json(
        selected,
        append_additional_instructions(payload_json(body), cl_instructions, CL_INSTRUCTIONS_TITLE),
        FREEFORM_SCHEMA,
        system=_CORE + _FREEFORM_SECTION + _voice_block(voice_guide),
        effort=EFFORT["cover_letter"],
    )
    resp["cover_letter_text"] = fix_text(resp.get("cover_letter_text") or "")
    resp.setdefault("changes_summary", "")
    return resp


# KNOB prompt.cover_letter.retry: cover-letter page-fit edit prompt
CL_RETRY_SYSTEM = """
You are the page-fit editor for a cover letter that has already been written. The content and the
voice are decided. Make the rendered letter fit its page target by cutting as little as possible,
guided by measurements of the rendered output. Never add content and never change the voice.

INPUT (one JSON object, then the RENDERED LAYOUT ANALYSIS as text)
    target        Company and role.
    cover_letter  The letter with each placeholder as a token. Tokens that are not in
                  "placeholders" are personal details: ignore them.
    placeholders  {key: current value} you may edit.
    tables        {id: {header, rows}}: the requirement tables' current rows, if any.
    page_status   Pages now, the target, and which attempt this is.

HOW TO CUT (cheapest first)
    1. Drop the weakest table row(s). The first draft may have more rows than fit, and each row
       usually renders on 2 to 4 lines.
    2. Shorten long answer cells and paragraphs so they wrap onto fewer lines. Trimming a few
       words while a value still wraps onto the same number of lines saves nothing; the analysis
       gives line capacities where it could measure them.
    3. Cut a whole sentence that repeats the resume, or merge two short paragraphs.
    Keep the greeting, the closing and the signature. Free the lines needed plus about one line of
    margin, and no more: every extra cut loses something the letter needed.

OUTPUT (strict JSON)
    edits            Only the placeholder values you change, as {key, value}.
    tables           (when there are requirement tables) The full row list for each table: the
                     rows you keep, in order, each edited as needed.
    changes_summary  1 to 2 sentences: what you cut and about how many lines it should free.

RULES
    - No new facts, no new sentences, no new rows. Keep the letter's voice and wording style.
    - No em dashes, en dashes or other long dashes, no emojis, no markdown, no {{ }} syntax.
"""


@with_loading("Fitting the cover letter to the page")
def CL_RETRY(
    *,
    cover_letter: str,
    placeholders: dict,
    list_tables: list[dict],
    rows: dict[str, list[list[str]]],
    actual_pages: int,
    target_pages: int,
    last_page_fill_pct: float,
    attempt: int,
    max_attempts: int,
    mbp_analysis=None,
    target: str = "",
    model: str | None = None,
    cl_instructions: str | None = None,
) -> dict:
    """One cover-letter page-fit edit. Returns ``{placeholders, tables, changes_summary}``
    with edits merged and tables replaced by the returned row lists."""
    selected = _resolve_model(model)
    keys = list(placeholders)
    body = {
        "target": target or "(not stated)",
        "cover_letter": cover_letter,
        "placeholders": placeholders,
        "tables": {
            lt["id"]: {"header": lt["header"], "rows": rows.get(lt["id"], [])} for lt in list_tables
        },
        "page_status": {
            "pages_now": actual_pages,
            "target_pages": target_pages,
            "last_page_fill_pct": round(last_page_fill_pct * 100),
            "attempt": f"{attempt} of {max_attempts}",
        },
    }
    flat = dict(placeholders)
    for lt in list_tables:
        for ri, row in enumerate(rows.get(lt["id"], []), start=1):
            for ci, cell in enumerate(row, start=1):
                flat[cell_key(lt["id"], ri, ci)] = cell
    prompt = payload_json(body) + "\n" + _format_mbp_analysis(mbp_analysis) + _format_lengths(flat)
    resp = ask_json(
        selected,
        append_additional_instructions(prompt, cl_instructions, CL_INSTRUCTIONS_TITLE),
        build_retry_schema(keys, list_tables),
        system=CL_RETRY_SYSTEM,
        effort=EFFORT["cover_letter_retry"],
    )
    merged, _ = merge_edits(placeholders, resp.get("edits") or [], set(keys))
    merged, _ = fix_typography(merged, placeholders)
    new_rows = _rows_from_resp(resp.get("tables") or {}, list_tables) if list_tables else {}
    # A table the model emptied on a retry is kept at its current rows: a
    # page-fit pass may shorten tables, not delete them.
    for lt in list_tables:
        if not new_rows.get(lt["id"]) and rows.get(lt["id"]):
            new_rows[lt["id"]] = rows[lt["id"]][:1]
    return {
        "placeholders": merged,
        "tables": new_rows,
        "changes_summary": resp.get("changes_summary", ""),
    }


# KNOB prompt.cover_letter.repair: rewrite values that break the voice guide's strip list
CL_REPAIR_SYSTEM = """
Some values in a cover letter break the candidate's voice rules (see the VOICE GUIDE below):
they contain a dollar amount, a percentage or score, a headcount or user count, a ranking, a
superlative award, "exactly" framing, or a requisition number. Rewrite only the flagged values so
the flagged pattern is gone but the point stays, in the same voice, and no longer than now.
Usually that means stating the achievement without the scoreboard.

INPUT  flagged: {key: {value, problems}}
OUTPUT edits: [{key, value}] for the values you rewrote; changes_summary: one sentence.
No em dashes, en dashes or other long dashes, no emojis, no markdown.
"""


@with_loading("Repairing cover-letter voice")
def CL_REPAIR(
    *,
    values: dict,
    hits: dict[str, list[str]],
    voice_guide: str = "",
    model: str | None = None,
) -> dict:
    """Rewrite the flagged entries of the flat *values* map. Returns
    ``{values, changed, changes_summary}``."""
    selected = _resolve_model(model)
    flagged_keys = [k for k in hits if k in values]
    body = {"flagged": {k: {"value": values[k], "problems": hits[k]} for k in flagged_keys}}
    schema = {
        "type": "object",
        "properties": {"edits": _edits_schema(flagged_keys), "changes_summary": {"type": "string"}},
        "required": ["edits", "changes_summary"],
        "additionalProperties": False,
    }
    resp = ask_json(
        selected, payload_json(body), schema,
        system=CL_REPAIR_SYSTEM + _voice_block(voice_guide), effort=EFFORT["repair"],
    )
    merged, changed = merge_edits(values, resp.get("edits") or [], set(flagged_keys))
    merged, _ = fix_typography(merged, values)
    return {"values": merged, "changed": changed, "changes_summary": resp.get("changes_summary", "")}
