"""Job-posting declutter call (one cheap call before tailoring).

Postings carry a lot of text no tailoring decision depends on: pay ranges,
benefits, accommodation and equal-opportunity statements, privacy notices,
application boilerplate. This call removes it, copying the rest verbatim.

It deliberately does NO qualitative work (no keyword picking, no ranking, no
summarizing): that is the first tailoring call's job. It also pulls out the
company name and role title, which the page-fit retries use as their one line
of content context.

The webapp runs it with the retry model and caches the result per posting
(see ``backend/api/routers/tailor.py``). Any failure falls back to the raw
posting, so declutter can never block a tailor.
"""

from __future__ import annotations

from .AI_API.api_scripts.api_gateway import ask_json
from .LLM_CALL import EFFORT, _resolve_model
from backend.loading_spinner import with_loading

# KNOB declutter.min_chars: postings shorter than this skip the declutter call
DECLUTTER_MIN_CHARS = 1200

# A declutter result shorter than this share of the raw posting is treated as
# a failure (the model summarized or truncated instead of removing boilerplate).
# KNOB declutter.min_keep: smallest kept share of the raw posting accepted from the declutter call
DECLUTTER_MIN_KEEP = 0.25

DECLUTTER_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "company": {"type": "string"},
        "role": {"type": "string"},
        "posting": {"type": "string"},
    },
    "required": ["company", "role", "posting"],
    "additionalProperties": False,
}

# KNOB prompt.declutter: what the posting declutter call removes and keeps
DECLUTTER_SYSTEM = """
You clean up job postings before another model reads them. You remove text that no hiring
decision about the candidate depends on, and copy everything else exactly.

REMOVE whole sentences, bullets or sections that are only about:
- pay: salary ranges, hourly rates, bonus or equity amounts, pay transparency notes
- benefits and perks: insurance, vacation, retirement plans, wellness, snacks, stipends
- equal-opportunity, diversity and non-discrimination statements
- accommodation statements (disability, accessibility, how to request accommodations)
- privacy, data-processing and consent notices; notices about AI used in hiring
- application mechanics: how to apply, deadlines, "only shortlisted candidates will be
  contacted", recruiter or agency disclaimers, background-check and work-authorization
  boilerplate, links to careers pages or social media

KEEP, copied word for word:
- company name, role title, team, location, work mode (remote / hybrid / on-site), term or
  start date, employment type
- everything about the company, product, team or culture (its wording carries the tone of the
  posting; do not shorten it)
- responsibilities, requirements, qualifications, nice-to-haves, tech stack, tools
- anything you are unsure about

RULES
- Never paraphrase, summarize, reorder or fix anything you keep. Only delete.
- Keep line breaks and bullet characters of the kept text as they are.
- "company" and "role": the company name and the role title as written in the posting
  (empty string if the posting does not say).
"""


@with_loading("Decluttering the job posting")
def DECLUTTER(posting: str, model: str | None = None) -> dict:
    """Return ``{"company", "role", "posting"}``; raises on provider failure."""
    selected = _resolve_model(model)
    resp = ask_json(
        selected,
        posting,
        DECLUTTER_SCHEMA,
        system=DECLUTTER_SYSTEM,
        effort=EFFORT["declutter"],
    )
    return {
        "company": (resp.get("company") or "").strip(),
        "role": (resp.get("role") or "").strip(),
        "posting": (resp.get("posting") or "").strip(),
    }


def declutter_or_raw(posting: str, model: str | None = None) -> dict:
    """``DECLUTTER`` with every failure mode falling back to the raw posting.

    Returns ``{"company", "role", "posting", "status"}`` where status is one of
    ``"decluttered"``, ``"skipped"`` (too short), ``"rejected"`` (result too
    short to trust) or ``"failed: <error>"``.
    """
    raw = posting or ""
    if len(raw.strip()) < DECLUTTER_MIN_CHARS:
        return {"company": "", "role": "", "posting": raw, "status": "skipped"}
    try:
        res = DECLUTTER(raw, model=model)
    except Exception as exc:  # provider error: never block the tailor
        print(f"DECLUTTER FAILED: {exc}")
        return {"company": "", "role": "", "posting": raw, "status": f"failed: {exc}"}
    if len(res["posting"]) < DECLUTTER_MIN_KEEP * len(raw.strip()):
        return {**res, "posting": raw, "status": "rejected"}
    return {**res, "status": "decluttered"}
