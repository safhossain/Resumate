"""ParseeResume follow-up call (Parsee sessions; docs/PARSEE_RESUME.md).

A Parsee session tailors the RecruiterResume through the normal pipeline.
The ParseeResume then takes the RecruiterResume's first-pass values for every
placeholder with the same key (MirrorPlaceholders), locally. This call writes
only the ParseeResume's own placeholders (ParseePlaceholders): content that
has no counterpart on the RecruiterResume, such as an extra job. Everything
else is read-only context it must stay consistent with.

It never sees a sensitive value: sensitive spans reach it as ``[KEY]``
markers and the ACC is scrubbed by the caller.

It may remove a Parsee-only bullet that has no honest relevance to the
posting (or would only repeat read-only evidence), but only a key the caller
lists as removable: a whole-line bullet in the template's own structure
(``resume_entries.build_removal_policy``). The caller then keeps at least one
bullet per entry (``guard_removals``). Mirrored text is never editable here.
"""

from __future__ import annotations

from .AI_API.api_scripts.api_gateway import ask_json
from .LLM_CALL import (
    EFFORT,
    _enum_value,
    _resolve_model,
    append_user_instructions,
    payload_json,
)
from .mod_deg_examples import mod_deg_guide
from .output_checks import fix_typography
from backend.constants import REMOVE_SENTINEL


def build_schema(keys: list[str]) -> dict:
    """Strict schema: every Parsee-only key required, nothing extra."""
    return {
        "type": "object",
        "properties": {
            "placeholders": {
                "type": "object",
                "properties": {k: {"type": "string"} for k in keys},
                "required": list(keys),
                "additionalProperties": False,
            },
            "changes_summary": {"type": "string"},
        },
        "required": ["placeholders", "changes_summary"],
        "additionalProperties": False,
    }


# KNOB prompt.parsee.system: ParseeResume follow-up call: writes only Parsee-only placeholders, consistent with the read-only rest
PARSEE_SYSTEM = """
You complete the parser copy of a resume that has already been tailored to a job posting.

The candidate sends two files to the same employer. The recruiter copy is final: its content was
tailored in an earlier step. The parser copy is the file an applicant tracking system reads to
fill in the application form. It is longer, and it holds some sections the recruiter copy does
not have (for example an extra job, or extra bullets). Most of the parser copy is already filled
in with the recruiter copy's text. You write ONLY the parser copy's own placeholders.

Both files go to the same employer, so they must tell one consistent story.

INPUT (one JSON object)
    parser_resume     The parser copy. Text already filled in is final and read-only. Each of
                      your placeholders appears as a token {{ key }}. A marker like [NAME] stands
                      for a personal detail filled in later; leave markers alone.
    placeholders      {key: current value} for every placeholder you write. The current value is
                      the user's own wording before tailoring.
    removable         The keys among yours that you may remove (standalone bullets). Others must
                      always get a value.
    recruiter_only    {key: value} of recruiter-copy content that the parser copy does not show.
                      Read-only facts, for consistency.
    target            Company and role the resumes are tailored for.
    content_brief     What the tailoring step emphasised.
    keywords          The posting's most important screening terms, most important first.
    job_posting       The posting (pay, benefits and legal boilerplate already removed).
    acc               Additional Candidate Context: the candidate's own notes on their experience,
                      projects and skills. True, and usually the main source for your placeholders.
    mod_deg           How far you may move from the current wording (see MODIFICATION DEGREE).
    faux              Whether you may add facts that are in neither the resume nor the ACC.

HOW TO WORK
    1. Read the read-only text first. It is final: never contradict it. Employers, titles, dates,
       numbers, tools and claims in your values must agree with it and with each other.
    2. Each placeholder keeps its role in the document: a bullet stays one bullet about the same
       job or project; a skills line stays a skills line; a heading stays a heading.
    3. Tailor your placeholders to the posting the same way the recruiter copy was: the strongest
       true evidence from the current value and the ACC, in the posting's own terms where they
       truthfully apply.
    4. Do not repeat evidence a read-only bullet already gives. Parser copies are read field by
       field, so each bullet should add something.
    5. Leave a value as it is (or lightly polished) when it already fits.
    6. Removing: you may set a key listed in removable to exactly REMOVE_BULLETPOINT when that
       bullet has no honest relevance to this posting, or when it would only repeat evidence a
       read-only bullet already gives. Prefer rewriting it toward the posting whenever a true,
       relevant angle exists; removing is not a shortcut. Never remove every bullet of a job or
       project, and never remove a key that is not in removable.

OUTPUT (one JSON object, strict schema)
    placeholders     Every input key with its new value. No missing keys, no extra keys. Every
                     value is a complete, non-empty string, or exactly REMOVE_BULLETPOINT for a
                     removed bullet (rule 6). Never return a blank value.
    changes_summary  1 to 2 sentences of plain prose: what you wrote and which evidence you used,
                     and which bullets you removed and why.

TRUTH
    faux=false  Every fact comes from the current value, the read-only text or the ACC.
    faux=true   You may add plausible skills, tools or scope that fit the candidate and the
                posting, within the limits of mod_deg.
    In both modes: never invent company names, job titles or dates.

TOKENS AND TYPOGRAPHY
    Never change a {{ key }} token or a [MARKER]. No em dashes, en dashes or other long dash
    characters: use a hyphen, comma, semicolon or parentheses. No emojis or emoticons.

MODIFICATION DEGREE (this call: mod_deg = @@LEVEL@@, faux = @@FAUX@@)
@@GUIDE@@"""


def build_system_prompt(mod_deg, faux: bool) -> str:
    level = _enum_value(mod_deg) if mod_deg is not None else "low"
    return (
        PARSEE_SYSTEM
        .replace("@@LEVEL@@", level)
        .replace("@@FAUX@@", "true" if faux else "false")
        .replace("@@GUIDE@@", mod_deg_guide(level, bool(faux)))
    )


def PARSEE_FILL(
    *,
    parser_resume: str,
    placeholders: dict,
    recruiter_only: dict,
    target: str,
    content_brief: str,
    keywords: list[str],
    job_posting: str,
    acc: str,
    mod_deg,
    faux: bool,
    model: str | None = None,
    removable: list[str] | None = None,
    additional_instructions: str | None = None,
    final_instructions: str | None = None,
) -> dict:
    """Write the ParseeResume's own placeholders. Returns
    ``{placeholders, changes_summary}``.

    A key in *removable* may come back as exactly ``REMOVE_SENTINEL`` (a
    proposed removal; the caller still applies ``guard_removals``). A blank
    value, or the sentinel on any other key, keeps the current value.
    Typography is fixed locally against the current values, so a dash the
    user wrote themselves survives.
    """
    removable_keys = [k for k in (removable or []) if k in placeholders]
    selected = _resolve_model(model)
    body = {
        "parser_resume": parser_resume,
        "placeholders": placeholders,
        "removable": removable_keys,
        "recruiter_only": recruiter_only,
        "target": target or "(not stated)",
        "content_brief": content_brief or "(not available)",
        "keywords": keywords or [],
        "job_posting": job_posting,
        "acc": acc,
        "mod_deg": _enum_value(mod_deg) if mod_deg is not None else "low",
        "faux": bool(faux),
    }
    resp = ask_json(
        selected,
        append_user_instructions(payload_json(body), additional_instructions, final_instructions),
        build_schema(list(placeholders)),
        system=build_system_prompt(mod_deg, faux),
        effort=EFFORT["parsee"],
    )
    raw = resp.get("placeholders") or {}
    values: dict = {}
    removed: dict = {}
    kept: list[str] = []
    for key, current in placeholders.items():
        value = raw.get(key)
        if isinstance(value, str) and REMOVE_SENTINEL in value and key in removable_keys:
            removed[key] = REMOVE_SENTINEL
        elif not isinstance(value, str) or not value.strip() or REMOVE_SENTINEL in value:
            values[key] = current
            if value != current:
                kept.append(key)
        else:
            values[key] = value
    values, _ = fix_typography(values, {k: placeholders[k] for k in values})
    summary = resp.get("changes_summary", "") or ""
    if kept:
        summary = (summary + " Local safeguard: kept the current text for " + ", ".join(kept)
                   + " (a blank value, or a removal of a key that is not a standalone bullet,"
                   " is not applied).").strip()
    return {"placeholders": {k: removed.get(k, values.get(k)) for k in placeholders},
            "changes_summary": summary}
