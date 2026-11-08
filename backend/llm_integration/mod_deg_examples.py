"""
Few-shot anchor for the discrete ``mod_deg`` levels and the ``faux`` axis.

Independent LLM calls have no relative baseline for what "low" vs "high" mean,
so this module supplies:
  1. a short RUBRIC defining each level on both axes, and
  2. compact, one-line worked examples across three different industries showing
     the SAME source field rewritten at every level, for both ``faux=false`` and
     ``faux=true``.

``mod_deg_guide(level, faux)`` returns only what one call needs: the rubric for
the call's ``faux`` axis (all five levels, so the scale stays visible, with the
selected level marked) and the worked examples for the selected level and its
neighbours (level +/- 1). That keeps the anchor without sending 30 example lines
that describe levels the call is not using.

IMPORTANT: this text contains no ``{`` or ``}`` characters, so it is safe to
interpolate into f-strings and ``.format()`` templates without brace-escaping
issues. Keep it that way.
"""

from __future__ import annotations

# Level order (values match contracts.MOD_DEG).
LEVELS = ("low", "medium-low", "medium", "medium-high", "high")

# KNOB prompt.moddeg_guide: mod_deg rubric + few-shot examples; must contain no { or } characters
_RUBRIC = {
    False: (
        "faux=false (NO new facts; only rephrase / reorder / reframe existing truth)",
        {
            "low": "keyword and terminology alignment + light polish; claims unchanged",
            "medium-low": "stronger action verbs; minor emphasis reordering",
            "medium": "reframe each field around the posting's top priorities; tighten wording",
            "medium-high": "restructure phrasing; foreground the most relevant content; cut weak words",
            "high": "full rewrite of every field for maximal fit and impact; still strictly truthful",
        },
    ),
    True: (
        "faux=true (invention scales WITH the level; higher = bolder, the user accepts the risk)",
        {
            "low": "at most 1-2 minor, plausible additions",
            "medium-low": "a few relevant additions (tools / contexts)",
            "medium": "moderate added skills / scope across fields",
            "medium-high": "bold additions, including plausible metrics and tools",
            "high": "unrestricted plausible invention: scope, metrics, ownership - maximally tailored",
        },
    ),
}

# (industry label, posting focus, source line, {faux: {level: rewrite}})
_EXAMPLES = [
    (
        "Software Engineer",
        "senior backend - scalable microservices, Python, AWS, performance",
        "Built internal REST APIs in Python and fixed bugs for a team web app.",
        {
            False: {
                "low": "Developed internal REST APIs in Python and resolved bugs for a team web application.",
                "medium-low": "Built and maintained internal REST APIs in Python, resolving bugs across a team web app.",
                "medium": "Engineered internal Python REST APIs and resolved backend defects for a team web app.",
                "medium-high": "Designed and maintained internal Python REST API services, clearing backend defects to improve reliability.",
                "high": "Owned design and upkeep of internal Python REST API services, hardening backend reliability by clearing defects across a team web app.",
            },
            True: {
                "low": "Built internal REST APIs in Python (basic AWS deploy) and fixed bugs for a team web app.",
                "medium-low": "Built and tested internal Python REST APIs deployed on AWS, resolving bugs across a team web app.",
                "medium": "Built scalable Python REST microservices on AWS, added CI tests, and resolved defects for a team web app.",
                "medium-high": "Designed scalable Python microservices on AWS (ECS, Lambda), cut p95 latency ~30% via caching, and added CI/CD.",
                "high": "Architected high-throughput Python microservices on AWS (ECS, Lambda, DynamoDB), cut p95 latency 40%, scaled to 1M+ daily requests, and owned CI/CD and on-call.",
            },
        },
    ),
    (
        "Registered Nurse",
        "ICU / critical-care RN - acute care, ventilators, Epic EHR, fast-paced",
        "Cared for patients on a medical-surgical floor and recorded vitals.",
        {
            False: {
                "low": "Provided patient care on a medical-surgical floor and documented vital signs.",
                "medium-low": "Delivered direct patient care on a med-surg floor, monitoring and documenting vital signs.",
                "medium": "Delivered acute patient care on a fast-paced med-surg floor, monitoring and charting vital signs.",
                "medium-high": "Managed acute care on a high-acuity med-surg floor, closely tracking and charting vitals to flag deterioration.",
                "high": "Led bedside care for high-acuity med-surg patients in a fast-paced unit, tracking vitals to catch early deterioration and escalate promptly.",
            },
            True: {
                "low": "Cared for med-surg patients, recorded vitals, and assisted with Epic EHR charting.",
                "medium-low": "Provided acute med-surg care, charted vitals in Epic, and supported ventilator-assisted patients.",
                "medium": "Delivered acute care for med-surg and step-down patients, managed ventilators, and charted in Epic.",
                "medium-high": "Provided critical care for ventilated ICU patients, titrated drips per protocol, and precepted new nurses in Epic.",
                "high": "Led critical care for ventilated ICU patients, managed vasoactive drips and rapid-response events, precepted 5+ nurses, and drove an Epic workflow that cut charting time 25%.",
            },
        },
    ),
    (
        "Brand / Growth Marketer",
        "growth marketing manager - paid acquisition, analytics, ROAS, A/B testing",
        "Ran social media posts and helped with email campaigns for a small brand.",
        {
            False: {
                "low": "Managed social media posts and supported email campaigns for a small brand.",
                "medium-low": "Managed social content and assisted email campaigns to grow a small brand's audience.",
                "medium": "Drove social media and email campaigns to grow audience and engagement for a small brand.",
                "medium-high": "Owned social and email campaign execution, growing audience engagement for an emerging brand.",
                "high": "Led end-to-end social and email campaign strategy, building audience and engagement for an emerging brand.",
            },
            True: {
                "low": "Ran social posts and email campaigns, tracking basic open and click rates for a small brand.",
                "medium-low": "Managed social and email campaigns, A/B tested subject lines, and reported open and click metrics.",
                "medium": "Ran paid social and email acquisition, A/B tested creative, and tracked ROAS in Google Analytics.",
                "medium-high": "Owned paid acquisition across Meta and Google Ads, lifting ROAS ~35% via A/B testing and audience segmentation.",
                "high": "Directed a 50K/mo paid budget across Meta, Google, and TikTok Ads, lifting ROAS 60% and cutting CAC 30% through funnel analytics and continuous A/B testing.",
            },
        },
    ),
]


def _neighbours(level: str) -> list[str]:
    i = LEVELS.index(level) if level in LEVELS else 0
    return [LEVELS[j] for j in range(max(0, i - 1), min(len(LEVELS), i + 2))]


def mod_deg_guide(level: str, faux: bool) -> str:
    """Rubric for *faux*'s axis (selected *level* marked) + examples for level +/- 1."""
    level = level if level in LEVELS else "low"
    faux = bool(faux)
    title, rubric = _RUBRIC[faux]
    width = max(len(lv) for lv in LEVELS)
    lines = [f"LEVEL RUBRIC, {title}:"]
    for lv in LEVELS:
        mark = "  <-- THIS CALL" if lv == level else ""
        lines.append(f"    {lv:<{width}} - {rubric[lv]}{mark}")
    lines.append("    The levels are a strict, monotonic increase in aggressiveness.")
    lines.append("")
    shown = _neighbours(level)
    lines.append(
        "WORKED EXAMPLES (the same source line at this call's level and its neighbours, "
        "so you can see where the boundaries are):"
    )
    for industry, focus, source, rewrites in _EXAMPLES:
        lines.append("")
        lines.append(f"  [{industry}]  posting focus: {focus}")
        lines.append(f"    SOURCE: {source}")
        for lv in shown:
            mark = "  <-- THIS CALL" if lv == level else ""
            lines.append(f"    {lv:<{width}} : {rewrites[faux][lv]}{mark}")
    return "\n".join(lines) + "\n"
