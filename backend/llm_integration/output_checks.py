"""Deterministic checks on LLM output: what code can verify, code enforces.

- ``fix_typography``: the prompts forbid em/en dashes and emojis; models still
  slip. Fixed locally (no LLM call). A dash or emoji that was already in the
  user's ORIGINAL value is left alone: that is the user's own style.
- ``keyword_coverage`` / ``dropped_keywords``: which of the first call's
  ``key_words_identified`` appear in a set of placeholder values. Used to
  report coverage and to notice when a page-fit retry trimmed a keyword away.
- ``strip_list_hits``: cover-letter patterns the voice guide says never to
  write (dollar savings, headcounts, award rankings, "exactly"...). A hit
  triggers one repair call in the cover-letter pipeline.

Pure functions, standard library only.
"""

from __future__ import annotations

import re
from typing import Iterable

from backend.constants import REMOVE_SENTINEL

# Long dashes the prompts forbid: figure dash, en dash, em dash, horizontal bar,
# minus sign. Replaced by an ASCII hyphen; between words it gets spaces
# (" - "), between digits (date ranges) it stays tight ("2021-2023").
# KNOB checks.typography: dash / emoji characters fixed locally in LLM output
_DASHES = "‒–—―−"
_DASH_RE = re.compile(r"(\S?)\s*[" + _DASHES + r"]+\s*(\S?)")
_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"  # pictographs, emoticons, transport, symbols ext.
    "\U00002600-\U000027BF"  # misc symbols + dingbats
    "\U0001F1E6-\U0001F1FF"  # flags
    "️‍"           # variation selector + zero-width joiner
    "]+"
)


def _dash_sub(m: re.Match) -> str:
    left, right = m.group(1), m.group(2)
    if left.isdigit() and right.isdigit():
        return f"{left}-{right}"
    sep = " - " if left and right else ("- " if right else (" -" if left else "-"))
    return f"{left}{sep}{right}"


def fix_text(text: str, original: str = "") -> str:
    """Return *text* with forbidden dashes/emojis fixed, unless *original* used them."""
    if not text:
        return text
    if not any(ch in original for ch in _DASHES):
        text = _DASH_RE.sub(_dash_sub, text)
    if not _EMOJI_RE.search(original or ""):
        text = re.sub(r"[ \t]{2,}", " ", _EMOJI_RE.sub("", text)).strip() if _EMOJI_RE.search(text) else text
    return text


def fix_typography(values: dict, originals: dict | None = None) -> tuple[dict, list[str]]:
    """Fix every value in *values*; return (fixed values, keys that changed)."""
    originals = originals or {}
    fixed: dict = {}
    changed: list[str] = []
    for key, value in values.items():
        if not isinstance(value, str) or value == REMOVE_SENTINEL:
            fixed[key] = value
            continue
        new = fix_text(value, originals.get(key, ""))
        fixed[key] = new
        if new != value:
            changed.append(key)
    return fixed, changed


# ── keywords ───────────────────────────────────────────────────────


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w+#./]+", " ", text.lower()).split())


def clean_keywords(raw: Iterable) -> list[str]:
    """Dedupe (case-insensitive), drop blanks, keep order."""
    out: list[str] = []
    seen: set[str] = set()
    for kw in raw or []:
        if not isinstance(kw, str):
            continue
        kw = kw.strip()
        n = _norm(kw)
        if n and n not in seen:
            seen.add(n)
            out.append(kw)
    return out


# Names whose stem is an everyday word: without ".js" they only count capitalised.
# KNOB checks.keyword_variants: ".js" stems that are ordinary words
_WORD_STEMS = {"chart", "express", "moment", "next", "three"}


def _spellings(keyword: str) -> list[str]:
    """The keyword, plus both halves of "Amazon Web Services (AWS)"."""
    m = re.fullmatch(r"\s*(.+?)\s*\(([A-Z]{2,})\)\s*", keyword)
    if m and "".join(w[0] for w in re.findall(r"[A-Za-z]+", m[1])).upper() == m[2]:
        return [m[1], m[2]]
    return [keyword]


def _found(pattern: str, haystack: str) -> bool:
    return re.search(r"(?<![\w])(?:" + pattern + r")(?![\w])", haystack) is not None


def _present(keyword: str, text: str) -> bool:
    """Whether *text* names *keyword*, allowing the usual spellings of one term:
    "React.js" / "ReactJS" / "React", singular / plural, "front-end" / "frontend"."""
    if not _norm(keyword):
        return True
    hays = (_norm(text), _norm(text.replace("-", "")))
    for spelling in _spellings(keyword):
        for n in {_norm(spelling), _norm(spelling.replace("-", ""))}:
            if not n:
                continue
            js = re.fullmatch(r"(.+?)(?:\.js|(?<=\w{3})js| js)", n)
            stem = js[1] if js else n
            if len(stem) > 3 and stem.endswith("s") and not stem.endswith(("ss", "js")):
                singular = stem[:-1]
            else:
                singular = stem
            pattern = re.escape(singular) + (r"(?:s|es)?" if len(singular) > 2 else "")
            # ".js" is optional on either side ("React" ~ "React.js" ~ "ReactJS").
            suffixed = pattern + r"(?:\.js|js| js)"
            if any(_found(suffixed, h) for h in hays):
                return True
            if stem in _WORD_STEMS and js:
                if re.search(r"(?<![\w])" + re.escape(stem.capitalize()) + r"(?![\w])", text):
                    return True
            elif any(_found(pattern, h) for h in hays):
                return True
    return False


def keyword_coverage(keywords: list[str], values: dict) -> tuple[list[str], list[str]]:
    """Return (present, missing) keywords across all placeholder *values*."""
    hay = " \n ".join(v for v in values.values() if isinstance(v, str) and v != REMOVE_SENTINEL)
    present = [k for k in keywords if _present(k, hay)]
    missing = [k for k in keywords if not _present(k, hay)]
    return present, missing


def dropped_keywords(keywords: list[str], before: dict, after: dict) -> list[str]:
    """Keywords present in *before* that no longer appear anywhere in *after*."""
    had, _ = keyword_coverage(keywords, before)
    _, missing_now = keyword_coverage(had, after)
    return missing_now


# ── cover-letter strip list ────────────────────────────────────────

# KNOB checks.cl_strip_list: patterns the cover-letter voice guide forbids; a hit triggers one repair call
_STRIP_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("dollar amount", re.compile(r"\$\s?\d")),
    ("percentage or score", re.compile(r"\b\d+(?:\.\d+)?\s?%")),
    (
        "headcount or user count",
        re.compile(
            r"\b\d[\d,]*\+?\s+(?:staff|users|employees|contractors|people|customers|"
            r"clients|members|engineers|students)\b",
            re.I,
        ),
    ),
    ("ranking", re.compile(r"\b(?:top\s+\d+|ranked\s+#?\d+|#\d+\s+(?:of|out of))\b", re.I)),
    ("superlative award", re.compile(r"\bhighest\b.{0,40}\b(?:score|grade|rating|history)\b", re.I)),
    ("'exactly' framing", re.compile(r"\bexactly\b", re.I)),
    ("requisition number", re.compile(r"\b(?:requisition|req\.?|job id)\s*(?:#|no\.?|number)?\s*\d+", re.I)),
]


def strip_list_hits(values: dict) -> dict[str, list[str]]:
    """Map key -> labels of forbidden patterns found in that value."""
    hits: dict[str, list[str]] = {}
    for key, value in values.items():
        if not isinstance(value, str):
            continue
        labels = [label for label, rx in _STRIP_PATTERNS if rx.search(value)]
        if labels:
            hits[key] = labels
    return hits
