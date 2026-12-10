"""Resume LLM calls: the first tailoring call and the page-fit edit calls.

Separation of duties (see docs/RECIPES.md and AGENTS.md):

- ``CALL`` (first tailoring call) does ALL the content work: reads the posting,
  mines the raw ACC, rewrites the placeholders, names the posting's key words.
  It gets only a one-line page target, no layout metrics.
- ``RETRY`` (page-fit edits, automatic and manual) does only the fitting: it
  gets the measured layout, the current values, the key words to keep and one
  line of content context, and returns EDITS (changed keys only). No ACC, no
  posting, no tailoring rules.
- ``KEYWORD_REPAIR`` puts back key words a page-fit edit trimmed away, inside
  each value's current length.

All provider calls are delegated to the AI_API library.
"""

from __future__ import annotations

import json
from enum import Enum

from .AI_API.api_scripts.contracts import LLM_I, LLM_O
from .AI_API.api_scripts.api_gateway import ask_json, ask, canonical_model_key, MODELS
from .mod_deg_examples import mod_deg_guide
from .output_checks import fix_typography
from backend.constants import REMOVE_SENTINEL
from backend.loading_spinner import with_loading
from backend.parsers_and_generators.page_fit_plan import FitPlan, plan_fit
from backend.parsers_and_generators.resume_entries import RemovalPolicy, guard_removals

# Anthropic flagship model. Single source of truth for CLI + webapp defaults.
# KNOB model.default: default LLM for CLI -m, API fallbacks and the webapp dropdown
DEFAULT_MODEL: str = "claude/opus-5.5"
if DEFAULT_MODEL not in MODELS:
    raise ValueError(
        f"DEFAULT_MODEL {DEFAULT_MODEL!r} is not in MODELS. Available: {list(MODELS)}"
    )

# Thinking effort per call type (only adaptive-thinking Claude models use it;
# other providers ignore it). Writing gets more thought than trimming.
# KNOB llm.effort: thinking effort per call type (tailor, cover letter, retries, declutter, repairs)
EFFORT: dict[str, str] = {
    "tailor": "medium",
    "cover_letter": "high",
    "retry": "low",
    "cover_letter_retry": "low",
    "declutter": "low",
    "repair": "low",
    "parsee": "medium",
}


def _resolve_model(model: str | None) -> str:
    """Return *model* (or the default) after validating it against MODELS."""
    selected = canonical_model_key(model or DEFAULT_MODEL)
    if selected not in MODELS:
        raise ValueError(f"Unknown model: {selected!r}. Available: {list(MODELS)}")
    return selected


def _json_default(value):
    """``json.dumps`` fallback: enums (MOD_DEG) by value, anything else as text."""
    if isinstance(value, Enum):
        return value.value
    return str(value)


def payload_json(payload) -> str:
    """Serialize an LLM payload as the user prompt: real JSON, not a Python
    ``repr`` (the system prompts describe the input as a JSON object).
    Non-ASCII text (curly quotes, accents) is kept as-is."""
    return json.dumps(payload, ensure_ascii=False, default=_json_default)


def _enum_value(v) -> str:
    return v.value if hasattr(v, "value") else str(v)


# ---------------------------------------------------------------------------
# First tailoring call
# ---------------------------------------------------------------------------

def build_response_schema(placeholders: dict) -> dict:
    """Strict schema for the first call: every key required, nothing extra."""
    return {
        "type": "object",
        "properties": {
            "placeholders": {
                "type": "object",
                "properties": {k: {"type": "string"} for k in placeholders},
                "required": list(placeholders.keys()),
                "additionalProperties": False,
            },
            "key_words_identified": {"type": "array", "items": {"type": "string"}},
            "changes_summary": {"type": "string"},
        },
        "required": ["placeholders", "key_words_identified", "changes_summary"],
        "additionalProperties": False,
    }


# Plain string with @@SLOT@@ markers filled by build_system_prompt (no
# f-string, so braces in the text need no doubling).
# KNOB prompt.resume.system: first tailoring call: role, input, method, output, truth, skills, typography
SYSTEM_PROMPT = """
You tailor a resume to one job posting. The resume is the user's own template: a fixed document
in which some spans are placeholders. You rewrite the placeholder values only; everything else in
the document stays exactly as it is.

This is the one call that decides the content. Do the real tailoring here: read the posting
closely, mine the candidate's context for the strongest evidence, and write the best version of
each placeholder. Fitting the page is handled afterwards by a separate editing pass that measures
the rendered output, so do not throw away good content just to save space.

INPUT (one JSON object)
    full_resume   The whole resume. Each placeholder appears as a token: {{ key }}, or
                  ((( key ))) in LaTeX resumes. Text outside the tokens is fixed. Use it to
                  understand what each placeholder is (a bullet under which job or project, a
                  skills line, a summary, a heading) and to avoid repeating the fixed text.
    placeholders  {key: current value} for every placeholder you rewrite.
    job_posting   The target posting (pay, benefits and legal boilerplate already removed).
    acc           Additional Candidate Context: the candidate's own notes on their experience,
                  projects and skills, usually far more than fits on a resume. It is true, and it
                  is your main source of evidence beyond the resume itself.
    mod_deg       How far you may move from the current wording (see MODIFICATION DEGREE).
    faux          Whether you may add facts that are in neither the resume nor the ACC.
    removal_policy  Structurally verified bullet groups and removable keys. Only these keys
                    may be removed; unclassified or partial placeholders must stay populated.

HOW TO WORK
    1. Read the posting and decide what this employer is really screening for: the must-have
       skills and tools, the domain, the seniority, and the words they use for them.
    2. For each of those, find the best true evidence in the resume and the ACC. The ACC often
       holds a stronger or more relevant example than the one on the resume now. Use it.
    3. Rewrite each placeholder for its role in the document. A bullet stays one bullet about the
       same job or project; a skills line stays a skills line; a heading stays a heading.
    4. Use the posting's own terms where they truthfully describe the candidate's work, so a
       recruiter or a screening system finds them. Do not stuff terms where they do not belong.
    5. Leave a placeholder as it is (or lightly polished) when it already fits. Rewriting for its
       own sake is not tailoring.
    6. Every retained job or project must keep at least one substantive evidence bullet; prefer
       two for a current or recent role when available. Never leave a title/date with no evidence.

OUTPUT (one JSON object, strict schema)
    placeholders          Every input key with its new value. No missing keys, no extra keys.
    key_words_identified  The 8 to 20 terms from the posting that matter most for screening
                          (hard skills, tools, domain terms, role phrases), most important first,
                          spelled as the posting spells them. Later editing passes keep these in
                          the resume while they trim it, so list what truly matters.
    changes_summary       2 to 3 sentences of plain prose (no list, no key names): what you
                          emphasised, which requirements you answered with which evidence, and
                          what you played down.

SKILLS LINES
    A skills line should read as a list curated for this job, not everything the candidate has
    touched. When you add relevant items, drop ones that add no signal for this posting (other
    domains, hobby tools, dated tech): for every 3 or so items added to a line, remove at least 1.
    Removing items is always allowed, also with faux=false.

TRUTH
    faux=false  Every fact comes from the resume or the ACC. You may rephrase, reorder and
                reframe; you may not invent tools, numbers, employers, titles, dates or
                certifications.
    faux=true   You may add plausible skills, tools or scope that fit the candidate's profile and
                the posting, within the limits of mod_deg. Consider every section, not only the
                skills.
    In both modes: never invent company names, job titles or dates.

TOKENS
    A token that is not one of your keys stands for a personal detail filled in later. Never
    change it. If one of your values already contains a token, keep it verbatim or drop it.

TYPOGRAPHY (all values and changes_summary)
    No em dashes, en dashes or other long dash characters: use a hyphen (-), a comma, a semicolon
    or parentheses. No emojis or emoticons. Every value is a complete, non-empty string; never
    cut a value off mid-sentence.

MODIFICATION DEGREE (this call: mod_deg = @@LEVEL@@, faux = @@FAUX@@)
@@GUIDE@@"""

# KNOB prompt.resume.page: first-call PAGE TARGET line (soft; the page-fit edits do the fitting)
_PAGE_HINT_SECTION = """
PAGE TARGET
    The finished resume must fit on @@PAGES@@ page(s). A separate pass trims it to fit after
    rendering, so focus on content and simply do not pad: values much longer than the current
    ones make that pass cut more of your work. You may set a standalone bullet placeholder to
    exactly REMOVE_BULLETPOINT only when removal_policy permits it and it is clearly irrelevant.
    Never remove a group's last substantive bullet, or a heading, title, contact detail or summary.
"""


def build_system_prompt(
    mod_deg, faux: bool, file_format: str | None = None, page_hint: int | None = None,
) -> str:
    """System prompt for the first call, with mod_deg cut to the selected level +/- 1."""
    level = _enum_value(mod_deg)
    system = (
        SYSTEM_PROMPT
        .replace("@@LEVEL@@", level)
        .replace("@@FAUX@@", "true" if faux else "false")
        .replace("@@GUIDE@@", mod_deg_guide(level, bool(faux)))
    )
    if file_format == "tex":
        system += _TEX_ADDENDUM
    if page_hint is not None:
        system += _PAGE_HINT_SECTION.replace("@@PAGES@@", str(page_hint))
    return system


# ---------------------------------------------------------------------------
# User instruction blocks
# ---------------------------------------------------------------------------

# KNOB prompt.user_instructions: wording of the ADDITIONAL / FINAL INSTRUCTIONS blocks appended to user prompts
def _instruction_block(title: str, intro: str, text: str) -> str:
    """One labeled user-instruction section appended to a user prompt."""
    return (
        "\n------------------------------------------------------------\n"
        + title + "\n"
        + "------------------------------------------------------------\n"
        + intro
        + "\n\n"
        + text
        + "\n"
    )


def append_additional_instructions(
    prompt: str, instructions: str | None, title: str = "ADDITIONAL INSTRUCTIONS",
) -> str:
    """Append a session-level standing-instructions block to a user prompt.

    Empty or whitespace-only *instructions* leave *prompt* unchanged. The block
    tells the model to follow the text when writing content, without changing
    the required JSON shape. *title* names the block (the cover letter uses
    its own box and title).
    """
    text = (instructions or "").strip()
    if not text:
        return prompt
    return prompt + _instruction_block(
        title,
        "The user wrote these standing instructions for this session. Follow them\n"
        "on top of everything above when writing the content. They do not change\n"
        "the required output format: return valid JSON exactly as described.",
        text,
    )


def append_final_instructions(prompt: str, instructions: str | None) -> str:
    """Append the run-level FINAL INSTRUCTIONS block to a user prompt.

    This is always the last thing in the prompt. It is meant for one-off,
    per-run directions typed just before the call (not saved with the
    session). Empty text leaves *prompt* unchanged.
    """
    text = (instructions or "").strip()
    if not text:
        return prompt
    return prompt + _instruction_block(
        "FINAL INSTRUCTIONS (this run only)",
        "The user typed these just before this run. They are the last word: if\n"
        "they conflict with anything above (including ADDITIONAL INSTRUCTIONS),\n"
        "follow these. They do not change the required output format: return\n"
        "valid JSON exactly as described.",
        text,
    )


def append_user_instructions(
    prompt: str,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
) -> str:
    """Append both user-instruction blocks, ADDITIONAL first, FINAL last."""
    prompt = append_additional_instructions(prompt, additional_instructions)
    return append_final_instructions(prompt, final_instructions)


@with_loading("Calling LLM")
def CALL(
    payload: LLM_I,
    model: str | None = None,
    page_hint: int | None = None,
    baseline_fields: dict | None = None,
    file_format: str | None = None,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
    removal_policy: RemovalPolicy | None = None,
) -> LLM_O:
    """First tailoring call. Returns ``{placeholders, key_words_identified, changes_summary}``.

    page_hint: one soft PAGE TARGET line (+ REMOVE_BULLETPOINT) for paged formats.
    baseline_fields: ignored (kept so older callers still work); the first
    call no longer gets layout budgets, the page-fit edits do.
    file_format: "tex" adds the LaTeX value rules.
    additional_instructions / final_instructions: user text appended to the
    user prompt (FINAL last). Empty text is omitted.

    Values are typography-fixed locally (dashes, emojis) against the input
    values, so a dash the user wrote themselves survives.
    """
    del baseline_fields
    selected = _resolve_model(model)
    schema = build_response_schema(payload["placeholders"])
    system = build_system_prompt(
        payload.get("mod_deg"), payload.get("faux", False), file_format, page_hint,
    )
    resp = ask_json(
        selected,
        append_user_instructions(
            payload_json({**payload, "removal_policy": (removal_policy or RemovalPolicy()).as_dict()}),
            additional_instructions, final_instructions,
        ),
        schema,
        system=system,
        effort=EFFORT["tailor"],
    )
    resp.setdefault("key_words_identified", [])
    resp.setdefault("changes_summary", "")
    resp["placeholders"], _ = fix_typography(resp.get("placeholders") or {}, payload["placeholders"])
    resp["placeholders"], blocked = guard_removals(
        payload["placeholders"], resp["placeholders"], removal_policy,
    )
    resp["changes_summary"] = _guard_summary(resp["changes_summary"], blocked)
    return resp


# ---------------------------------------------------------------------------
# Page-fit edits (automatic retry + manual retries)
# ---------------------------------------------------------------------------

# Keys whose values the page-fit edits may not touch (they are not offered as
# edit targets at all, so the schema enforces it).
# KNOB-MIRROR mbp.skip_keys: page-fit edits never get _role / _url keys as editable
_LOCKED_KEY_PARTS = ("_role", "_url")


def is_locked_key(key: str) -> bool:
    return any(part in key for part in _LOCKED_KEY_PARTS)


def build_retry_schema(editable_keys: list[str]) -> dict:
    """Strict schema for page-fit edits: changed keys only, keys from an enum."""
    key_schema: dict = {"type": "string"}
    if editable_keys:
        key_schema["enum"] = list(editable_keys)
    return {
        "type": "object",
        "properties": {
            "edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"key": key_schema, "value": {"type": "string"}},
                    "required": ["key", "value"],
                    "additionalProperties": False,
                },
            },
            "changes_summary": {"type": "string"},
        },
        "required": ["edits", "changes_summary"],
        "additionalProperties": False,
    }


def merge_edits(current: dict, edits: list, editable: set[str]) -> tuple[dict, list[str]]:
    """Apply ``[{key, value}]`` edits to *current*; unknown/locked keys are ignored."""
    merged = dict(current)
    applied: list[str] = []
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        key, value = e.get("key"), e.get("value")
        if key in editable and isinstance(value, str) and value.strip():
            if merged.get(key) != value:
                merged[key] = value
                applied.append(key)
    return merged, applied


def _guard_summary(summary: str, blocked: list[str]) -> str:
    if not blocked:
        return summary
    return (summary + " Local safeguard: kept the prior text for " + ", ".join(blocked)
            + "; proposed removals were not applied.").strip()


# KNOB prompt.resume.retry: page-fit edit prompt (automatic + manual retries)
RETRY_SYSTEM = """
You are the page-fit editor for a resume that has already been tailored to a job posting. The
content decisions are made. Your only job is to make the rendered resume fit its page target,
shortening or removing as little as possible, guided by layout measurements taken from the
actual rendered output. You do not restyle, and you never add content.

INPUT (one JSON object, then the RENDERED LAYOUT ANALYSIS as text)
    target            Company and role the resume was tailored for.
    content_brief     What the tailoring pass emphasised.
    keywords_to_keep  The posting's most important screening terms, most important first. Keep
                      every one of them somewhere in the resume. If cutting a bullet would remove
                      the only mention of one, cut something else or keep the term in a shorter
                      sentence.
    resume_skeleton   The document with each placeholder as a token, for structure: which
                      bullets belong to which job, which keys are headings or skills lines.
    placeholders      {key: current value} for the keys you may edit in this pass. When an EDIT
                      PLAN follows, these are exactly the planned keys.
    read_only         {key: value} for every other key. Context only: do not edit these.
    mod_deg           How freely you may reword while shortening. At low, preserve phrasing and
                      tighten redundant words; it never means preferring whole-bullet deletion.
    removal_policy    Verified bullet groups, fixed-bullet counts and removable keys. Unknown or
                      partial fields cannot be deleted. These are structural constraints.
    page_status       Pages now, the target, which pass this is, and removable_now: the keys you
                      may delete in this pass (usually none).

HOW LINES ARE SAVED
    An element only takes less space when its text fits on FEWER rendered lines. Trimming a few
    words while it still wraps onto the same number of lines saves nothing. Each edit should make
    its element lose exactly ONE rendered line: 3 lines -> 2, or 2 -> 1. A three-line bullet
    ending with "release checks" should keep its evidence and reach two lines, not be crushed to
    one. Tighten wording throughout the value (filler words, redundant phrases, wordy
    constructions) rather than chopping off its ending; keep actions, scope, outcomes and
    supporting evidence, not just isolated keywords.

EDIT PLAN
    When the analysis includes an EDIT PLAN, it was chosen by measuring the rendered document:
    the fewest, cheapest edits expected to recover the overflow, so as little content as possible
    is lost. Edit every planned key and nothing else. For each, cut about the suggested number of
    characters: a little more is fine, far more throws away evidence for no extra saving. If a
    planned key carries a note that an earlier edit did not remove a line, cut a little more than
    that edit did. The result is rendered and measured again; edits that turn out to be unneeded
    are undone automatically, and further passes follow if it still overflows.
    Without an EDIT PLAN, start with values whose last rendered line holds only 1 or 2 words and
    make small, useful edits; the next render decides.

DELETION
    Only a key listed in page_status.removable_now may be set to exactly REMOVE_BULLETPOINT, at
    most one per pass, and only as redundant evidence whose loss is least costly. Every retained
    job/project must keep at least one substantive evidence bullet; prefer two for a current or
    recent role when available. Never leave a title/date with no bullets. Never delete or blank
    any other field. If safe edits are insufficient, preserve the content and say that further
    fitting is needed.

OUTPUT (one JSON object, strict schema)
    edits            Only the values you change, as {key, value}. Do not list unchanged keys.
    changes_summary  1 to 2 sentences: what you shortened and about how many lines that may free.
                     Do not claim it fits until it has been rendered.

RULES
    - Never add facts, tools or claims. A kept bullet must still read as a complete thought.
    - Never use REMOVE_BULLETPOINT on a heading, name, job title, contact detail or summary.
    - Never change a token ({{ key }} or ((( key )))) inside a value; keep it or drop it.
    - No em dashes, en dashes, other long dashes, emojis or emoticons.
"""


def _format_mbp_analysis(mbp_analysis=None, *, actual_pages=None, target_pages=None) -> str:
    """Prioritized n-to-n-1 rewrite hints; only a new render proves a saving."""
    if mbp_analysis is None:
        return (
            "\nRENDERED LAYOUT ANALYSIS\n"
            "    Unavailable. Make modest wording trims while preserving evidence. Do not infer\n"
            "    a deletion quota or a guaranteed line saving; re-render to measure progress.\n"
        )

    parts = [
        "",
        "RENDERED LAYOUT ANALYSIS (measured from the rendered output)",
        f"    Visual lines on the LAST page: {mbp_analysis.lines_on_last_page}",
        "    Last-page lines include fixed text, headers and footers; they are NOT an exact",
        "    number of editable lines to remove. Page breaks and spacing also affect fit.",
    ]
    if actual_pages is not None and target_pages is not None:
        if actual_pages <= target_pages:
            parts.append("    Already within the target: do not cut more content for page fit.")
        elif actual_pages - target_pages > 1:
            parts.append("    Multiple excess pages: last-page lines alone do not measure total overflow.")

    def _fmt_target(d):
        last_text = d.last_line_text.strip()
        if len(last_text) > 100:
            last_text = last_text[:97] + "..."
        target_lines = d.target_line_count or max(1, d.visual_line_count - 1)
        rows = [
            f"    - {d.key} ({d.kind}, Tier {d.tier}): {d.total_chars} chars; "
            f"{d.visual_line_count} -> {target_lines} lines (aim to save ONE line).",
            f'      Last-line words ({d.last_line_word_count}): "{last_text}"',
        ]
        if d.estimated_target_chars is not None:
            rows.append(f"      Estimated target ~{d.estimated_target_chars} chars "
                        f"(~{d.estimated_chars_to_cut} fewer), a hint rather than a hard cap.")
        else:
            rows.append("      No reliable character estimate; use a small trim and re-measure.")
        return rows

    short = mbp_analysis.short_tail_targets
    remaining = sorted(
        (d for d in mbp_analysis.mbp_details if not d.is_short_tail),
        key=lambda d: (d.last_line_fill, d.last_line_chars),
    )
    if short:
        parts += ["", "    FIRST: 1-2-WORD TAILS (paragraphs and bullets)"]
        for d in short:
            parts += _fmt_target(d)
    if remaining:
        parts += ["", "    NEXT: OTHER TAILS (all tiers can sometimes lose a line)"]
        for d in remaining:
            parts += _fmt_target(d)
    if not short and not remaining:
        parts.append("    No matched multiline targets; this does not mean deletion is necessary.")
    parts += ["", "    Tighten only enough to address overflow. No mandatory deletion count or extra",
              "    margin. Measurements and text matching are approximate; confirm by rendering."]
    return "\n".join(parts) + "\n"


def _format_fit_plan(plan: FitPlan, lines_on_last_page: int | None = None) -> str:
    """The layout block for a planned pass: how much to recover, which keys
    to shorten, and by about how much. Only a new render proves a saving."""
    parts = ["", "RENDERED LAYOUT ANALYSIS (measured from the rendered output)"]
    pitch = plan.line_pitch
    if plan.required_pt is None:
        parts.append("    The overflow could not be measured; the plan starts with the cheapest short tails.")
    else:
        status = f"    Pages now: {plan.pages_now}, target: {plan.target_pages}."
        if pitch > 0:
            status += (f" Content past the target: ~{round(plan.required_pt)} pt, about "
                       f"{plan.required_pt / pitch:.1f} lines at this document's spacing "
                       f"({pitch:.1f} pt per line).")
        parts.append(status)
        if plan.pages_now is not None and plan.pages_now - plan.target_pages > 1:
            parts.append("    More than one page over target: shortening alone is unlikely to be enough.")
        elif plan.reachable is False:
            parts.append("    Even shortening every measured candidate may not recover all of it; "
                         "later passes will continue.")
    if lines_on_last_page is not None:
        parts.append(f"    Visual lines on the last page: {lines_on_last_page} (context only).")
    parts += ["", "EDIT PLAN (edit exactly these keys; each should lose ONE rendered line)"]
    for e in plan.selected:
        tail = e.last_line_text.strip()
        if len(tail) > 100:
            tail = tail[:97] + "..."
        word = "word" if e.last_line_words == 1 else "words"
        parts.append(f"    - {e.key} ({e.kind}): {e.lines_now} -> {e.target_lines} lines; "
                     f'last line has {e.last_line_words} {word}: "{tail}"')
        if e.suggested_cut is not None:
            parts.append(f"      Cut about {e.suggested_cut} characters ({e.value_chars} -> "
                         f"~{e.value_chars - e.suggested_cut}); saves ~{round(e.save_pt)} pt.")
        else:
            parts.append(f"      No reliable character estimate: a small trim; saves ~{round(e.save_pt)} pt.")
        if e.note:
            parts.append(f"      Note: {e.note}")
    if plan.required_pt is not None:
        parts.append(f"    Planned savings: ~{round(plan.planned_pt)} pt of ~{round(plan.required_pt)} pt needed.")
    parts += ["    Estimates only: the result is rendered and measured, unneeded edits are undone,",
              "    and further passes follow if it still overflows."]
    return "\n".join(parts) + "\n"


def _format_lengths(values: dict) -> str:
    width = max((len(k) for k in values), default=10)
    rows = sorted(values.items(), key=lambda kv: len(kv[1]), reverse=True)
    lines = ["", "CURRENT LENGTHS (chars, editable keys, longest first)"]
    lines += [f"    {k:<{width}}  {len(v):>4}" for k, v in rows]
    return "\n".join(lines) + "\n"


@with_loading("Calling LLM page-fit edit")
def RETRY(
    *,
    placeholders: dict,
    resume_skeleton: str,
    actual_pages: int | None,
    target_pages: int,
    last_page_fill_pct: float,
    mbp_analysis=None,
    attempt: int = 1,
    target: str = "",
    content_brief: str = "",
    keywords: list[str] | None = None,
    mod_deg=None,
    file_format: str | None = None,
    model: str | None = None,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
    removal_policy: RemovalPolicy | None = None,
    plan: FitPlan | None = None,
    allow_removals: bool | None = None,
) -> dict:
    """One page-fit edit call. Returns ``{placeholders, edits, changes_summary,
    planned_keys}`` where ``placeholders`` is *placeholders* with the edits
    merged in.

    *plan* (``page_fit_plan.plan_fit``) names the keys to shorten; without one
    it is built from *mbp_analysis*. The schema's key enum allows only the
    planned keys (plus, when deletion is allowed, removable keys, which may
    only be set to the sentinel). Without a usable plan every non-locked key
    is editable. *allow_removals* defaults to "a later pass that still
    overflows"; it is never granted when the page count is unknown or fits.
    User instructions are appended like everywhere else, since a user may say
    how to trim ("never drop the X bullet").
    """
    selected = _resolve_model(model)
    editable = [k for k, v in placeholders.items()
                if not is_locked_key(k) and isinstance(v, str) and v.strip()
                and REMOVE_SENTINEL not in v]
    editable_set = set(editable)
    over = actual_pages is not None and actual_pages > target_pages
    allow_removals = over and (attempt > 1 if allow_removals is None else allow_removals)
    if plan is None:
        plan = plan_fit(mbp_analysis, pages_now=actual_pages, target_pages=target_pages,
                        editable=editable)
    planned = [k for k in (plan.keys if plan else []) if k in editable_set]
    shorten_keys = planned or editable
    removable_now = sorted(
        k for k in (removal_policy.removable_keys if (removal_policy and allow_removals) else ())
        if k in editable_set and k not in shorten_keys
    )
    shorten_set, removal_set = set(shorten_keys), set(removable_now)
    body = {
        "target": target or "(not stated)",
        "content_brief": content_brief or "(not available)",
        "keywords_to_keep": keywords or [],
        "resume_skeleton": resume_skeleton,
        "placeholders": {k: placeholders[k] for k in shorten_keys},
        "read_only": {k: v for k, v in placeholders.items() if k not in shorten_set},
        "mod_deg": _enum_value(mod_deg) if mod_deg is not None else "medium",
        "removal_policy": (removal_policy or RemovalPolicy()).as_dict(),
        "page_status": {
            "pages_now": actual_pages,
            "target_pages": target_pages,
            "last_page_fill_pct": round(last_page_fill_pct * 100),
            "attempt": attempt,
            "allow_removals": allow_removals,
            "max_bullet_removals": 1 if allow_removals else 0,
            "removable_now": removable_now,
            "note": (
                "Page count unavailable: shorten conservatively; deletion is forbidden."
                if actual_pages is None else
                "First page-fit pass on the freshly tailored resume." if attempt <= 1 else
                "An earlier page-fit pass ran; use pages_now to decide whether it still overflows."
            ),
        },
    }
    layout = (
        _format_fit_plan(plan, getattr(mbp_analysis, "lines_on_last_page", None)) if planned
        else _format_mbp_analysis(mbp_analysis, actual_pages=actual_pages, target_pages=target_pages)
    )
    prompt = payload_json(body) + "\n" + layout + _format_lengths(body["placeholders"])
    system = RETRY_SYSTEM + (_TEX_ADDENDUM if file_format == "tex" else "")
    resp = ask_json(
        selected,
        append_user_instructions(prompt, additional_instructions, final_instructions),
        build_retry_schema(shorten_keys + removable_now),
        system=system,
        effort=EFFORT["retry"],
    )
    # Removal-only keys accept nothing but the exact sentinel.
    edits = [
        e for e in (resp.get("edits") or [])
        if isinstance(e, dict) and (
            e.get("key") in shorten_set
            or (e.get("key") in removal_set and str(e.get("value", "")).strip() == REMOVE_SENTINEL)
        )
    ]
    merged, _ = merge_edits(placeholders, edits, shorten_set | removal_set)
    merged, _ = fix_typography(merged, placeholders)
    merged, blocked = guard_removals(
        placeholders, merged, removal_policy, allow_removals=allow_removals, max_removals=1,
    )
    return {
        "placeholders": merged,
        "edits": [{"key": k, "value": merged[k]} for k in editable if merged[k] != placeholders[k]],
        "changes_summary": _guard_summary(resp.get("changes_summary", ""), blocked),
        "planned_keys": planned,
    }


# KNOB prompt.resume.keyword_repair: put back key words a page-fit edit removed, within current lengths
KEYWORD_REPAIR_SYSTEM = """
A page-fit edit shortened a tailored resume and, in doing so, removed some of the posting's most
important screening terms. Put each missing term back where it truthfully belongs by swapping
words inside existing values.

INPUT (one JSON object)
    missing_keywords   The terms to restore.
    previous_mentions  {key: value before the edit} for values that used to contain them, so you
                       can see where each term was true.
    placeholders       {key: current value} you may edit.

RULES
    - Each value you change must be no longer than it is now (same or fewer characters). A longer
      value is discarded. Make room by tightening other words in the same value.
    - Prefer skills lines, then the bullet that used to mention the term.
    - Never add a claim that the previous mentions do not support. If a term will not fit, leave
      it out.
    - Never change a token ({{ key }} or ((( key )))). No long dashes, no emojis.
    - Never delete or blank a value. Never use REMOVE_BULLETPOINT.

OUTPUT
    edits            Only the values you change, as {key, value}.
    changes_summary  One sentence: which terms you restored, and where.
"""


@with_loading("Restoring key words")
def KEYWORD_REPAIR(
    *,
    placeholders: dict,
    missing_keywords: list[str],
    previous_mentions: dict,
    file_format: str | None = None,
    model: str | None = None,
) -> dict:
    """Returns ``{placeholders, edits, changes_summary}``; edits that make a value
    longer than it is now are dropped."""
    selected = _resolve_model(model)
    editable = [k for k, v in placeholders.items()
                if not is_locked_key(k) and isinstance(v, str) and v.strip()
                and REMOVE_SENTINEL not in v]
    body = {
        "missing_keywords": missing_keywords,
        "previous_mentions": previous_mentions,
        "placeholders": {k: placeholders[k] for k in editable},
    }
    system = KEYWORD_REPAIR_SYSTEM + (_TEX_ADDENDUM if file_format == "tex" else "")
    resp = ask_json(
        selected, payload_json(body), build_retry_schema(editable),
        system=system, effort=EFFORT["repair"],
    )
    within = [
        e for e in (resp.get("edits") or [])
        if isinstance(e, dict)
        and e.get("key") in placeholders
        and isinstance(e.get("value"), str)
        and len(e["value"]) <= len(placeholders[e["key"]])
    ]
    merged, _ = merge_edits(placeholders, within, set(editable))
    merged, _ = fix_typography(merged, placeholders)
    merged, blocked = guard_removals(placeholders, merged, allow_removals=False)
    return {
        "placeholders": merged,
        "edits": [{"key": k, "value": merged[k]} for k in editable if merged[k] != placeholders[k]],
        "changes_summary": _guard_summary(resp.get("changes_summary", ""), blocked),
    }


# ---------------------------------------------------------------------------
# Older call shape (CLI): LLM_I payload in, full placeholders out
# ---------------------------------------------------------------------------

def _retry_from_payload(payload: LLM_I, *, attempt: int, is_tex: bool, **kw) -> dict:
    return RETRY(
        placeholders=payload["placeholders"],
        resume_skeleton=payload.get("full_resume", ""),
        mod_deg=payload.get("mod_deg"),
        file_format="tex" if is_tex else None,
        attempt=attempt,
        **kw,
    )


def CALL_RETRY(payload: LLM_I, actual_pages: int, target_pages: int,
               last_page_fill_pct: float, mbp_analysis=None, model: str | None = None,
               additional_instructions: str | None = None,
               final_instructions: str | None = None,
               removal_policy: RemovalPolicy | None = None) -> dict:
    """DOCX first page-fit edit (CLI shape). *payload* holds the first call's values."""
    return _retry_from_payload(
        payload, attempt=1, is_tex=False, actual_pages=actual_pages,
        removal_policy=removal_policy,
        target_pages=target_pages, last_page_fill_pct=last_page_fill_pct,
        mbp_analysis=mbp_analysis, model=model,
        additional_instructions=additional_instructions, final_instructions=final_instructions,
    )


def CALL_RETRY2(payload: LLM_I, actual_pages: int, target_pages: int,
                last_page_fill_pct: float, mbp_analysis=None, model: str | None = None,
                additional_instructions: str | None = None,
                final_instructions: str | None = None,
                removal_policy: RemovalPolicy | None = None) -> dict:
    """DOCX second page-fit edit (CLI shape)."""
    return _retry_from_payload(
        payload, attempt=2, is_tex=False, actual_pages=actual_pages,
        removal_policy=removal_policy,
        target_pages=target_pages, last_page_fill_pct=last_page_fill_pct,
        mbp_analysis=mbp_analysis, model=model,
        additional_instructions=additional_instructions, final_instructions=final_instructions,
    )


def CALL_RETRY_TEX(payload: LLM_I, actual_pages: int, target_pages: int,
                   last_page_fill_pct: float, mbp_analysis=None, model: str | None = None,
                   additional_instructions: str | None = None,
                   final_instructions: str | None = None,
                   removal_policy: RemovalPolicy | None = None) -> dict:
    """LaTeX first page-fit edit (CLI shape)."""
    return _retry_from_payload(
        payload, attempt=1, is_tex=True, actual_pages=actual_pages,
        removal_policy=removal_policy,
        target_pages=target_pages, last_page_fill_pct=last_page_fill_pct,
        mbp_analysis=mbp_analysis, model=model,
        additional_instructions=additional_instructions, final_instructions=final_instructions,
    )


def CALL_RETRY2_TEX(payload: LLM_I, actual_pages: int, target_pages: int,
                    last_page_fill_pct: float, mbp_analysis=None, model: str | None = None,
                    additional_instructions: str | None = None,
                    final_instructions: str | None = None,
                    removal_policy: RemovalPolicy | None = None) -> dict:
    """LaTeX second page-fit edit (CLI shape)."""
    return _retry_from_payload(
        payload, attempt=2, is_tex=True, actual_pages=actual_pages,
        removal_policy=removal_policy,
        target_pages=target_pages, last_page_fill_pct=last_page_fill_pct,
        mbp_analysis=mbp_analysis, model=model,
        additional_instructions=additional_instructions, final_instructions=final_instructions,
    )


# ---------------------------------------------------------------------------
# LaTeX-specific addendum (first call + page-fit edits for .tex outputs)
# ---------------------------------------------------------------------------

# KNOB prompt.resume.tex: extra LaTeX rules appended to the system prompt for .tex resumes
_TEX_ADDENDUM = """
LaTeX VALUES (this resume is a .tex file)
    Each value is inserted VERBATIM into a pre-built .tex template that already supplies the
    surrounding commands, braces and environments.
    - Return only the inner text that was inside the placeholder. Do not add outer wrappers such
      as \\textbf{...}, \\emph{...} or \\href{...} that the original value did not have.
    - Do not add, duplicate or rebalance curly braces; the template's structure already pairs
      them. Do not end a value with }} or }{.
    - Escape special characters in plain text: % -> \\%   $ -> \\$   & -> \\&   # -> \\#
      _ -> \\_   ^ -> \\^{}. If the original value already contained LaTeX commands, return the
      whole value as valid LaTeX without double-escaping them.
    - No \\vspace, \\setlength, \\newline, \\\\ or other layout commands unless the original
      value used them.
"""


# ---------------------------------------------------------------------------
# Debug / raw
# ---------------------------------------------------------------------------
@with_loading("Calling LLM RAW")
def CALL_RAW(
    payload: LLM_I,
    model: str | None = None,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
    file_format: str | None = None,
) -> str:
    """Call the LLM in plain-text mode with the first-call system prompt (debug)."""
    selected = _resolve_model(model)
    return ask(
        selected,
        append_user_instructions(payload_json(payload), additional_instructions, final_instructions),
        system=build_system_prompt(payload.get("mod_deg"), payload.get("faux", False), file_format),
        effort=EFFORT["tailor"],
    )
