"""Auto-place mirror placeholders in a ParseeResume (docs/PARSEE_RESUME.md).

One-off, approximate placement: each RecruiterResume placeholder is looked
for in the ParseeResume's ``raw_text`` and, when found, becomes a ParseeResume
placeholder with the same key and type (a mirror). The user fixes the rest by
hand. Three passes, each one only for keys the previous passes did not place:

1. **exact**: the Recruiter placeholder's text, verbatim.
2. **loose**: the same text ignoring case and runs of whitespace.
3. **fuzzy**: the most similar span inside the same number of consecutive
   lines (``difflib``), trimmed to its matched part and widened to whole
   words. Kept only at ``AUTOPLACE_MIN_SCORE`` or above.

Spans never overlap: a later match may not cut into an earlier one. With
repeated text, keys are matched in RecruiterResume order to the first free
occurrence, so the n-th copy tends to land on the n-th copy.

Pure functions, no session I/O: the route in ``routers/parsee.py`` saves.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

# KNOB parsee.autoplace: lowest fuzzy score kept, and the shortest text tried fuzzily
AUTOPLACE_MIN_SCORE = 0.6
AUTOPLACE_MIN_FUZZY_CHARS = 6

_WS = re.compile(r"\s+")


def _overlaps(start: int, end: int, taken: list[tuple[int, int]]) -> bool:
    return any(start < t_end and t_start < end for t_start, t_end in taken)


def _exact(needle: str, hay: str, taken: list[tuple[int, int]]) -> tuple[int, int] | None:
    pos = hay.find(needle)
    while pos != -1:
        end = pos + len(needle)
        if not _overlaps(pos, end, taken):
            return pos, end
        pos = hay.find(needle, pos + 1)
    return None


def _normalize(text: str) -> tuple[str, list[int]]:
    """Lower-cased *text* with whitespace runs collapsed to one space, plus
    the index in *text* of every kept character."""
    chars: list[str] = []
    index: list[int] = []
    prev_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if prev_space:
                continue
            prev_space = True
            chars.append(" ")
        else:
            prev_space = False
            chars.append(ch.lower())
        index.append(i)
    return "".join(chars), index


def _loose(needle: str, hay_norm: str, hay_index: list[int],
           taken: list[tuple[int, int]]) -> tuple[int, int] | None:
    target = _WS.sub(" ", needle.strip()).lower()
    if not target:
        return None
    pos = hay_norm.find(target)
    while pos != -1:
        start = hay_index[pos]
        end = hay_index[pos + len(target) - 1] + 1
        if not _overlaps(start, end, taken):
            return start, end
        pos = hay_norm.find(target, pos + 1)
    return None


def _lines(text: str) -> list[tuple[int, int]]:
    """(start, end) of every line of *text* (without its newline)."""
    out, start = [], 0
    for m in re.finditer(r"\n", text):
        out.append((start, m.start()))
        start = m.end()
    out.append((start, len(text)))
    return out


def _widen_to_words(hay: str, start: int, end: int, lo: int, hi: int) -> tuple[int, int]:
    while start > lo and not hay[start - 1].isspace():
        start -= 1
    while end < hi and not hay[end].isspace():
        end += 1
    return start, end


def _fuzzy_candidates(key: str, needle: str, hay: str,
                      lines: list[tuple[int, int]]) -> list[tuple[float, str, int, int]]:
    """Best fuzzy span for *needle* in each window of as many lines as it has."""
    n = needle.count("\n") + 1
    target = needle.lower()
    out = []
    for i in range(len(lines) - n + 1):
        lo, hi = lines[i][0], lines[i + n - 1][1]
        window = hay[lo:hi]
        if not window.strip():
            continue
        sm = SequenceMatcher(None, target, window.lower(), autojunk=False)
        blocks = [b for b in sm.get_matching_blocks() if b.size]
        matched = sum(b.size for b in blocks)
        if not blocks or matched < len(target) / 2:
            continue
        start = lo + blocks[0].b
        end = lo + blocks[-1].b + blocks[-1].size
        start, end = _widen_to_words(hay, start, end, lo, hi)
        while start < end and hay[start].isspace():
            start += 1
        while end > start and hay[end - 1].isspace():
            end -= 1
        if start >= end:
            continue
        score = 2 * matched / (len(target) + (end - start))
        if score >= AUTOPLACE_MIN_SCORE:
            out.append((score, key, start, end))
    return out


def auto_place(recruiter_phs: dict, raw_text: str) -> tuple[dict, list[str]]:
    """Mirror placeholders for a ParseeResume with *raw_text*.

    *recruiter_phs*: the RecruiterResume's placeholders (key -> dict with
    ``type``, ``selected_text``, ``start_offset``). Returns the new ParseeResume
    placeholders (key -> placeholder dict, in document order) and the keys
    that could not be placed (in RecruiterResume order).
    """
    order = sorted(recruiter_phs.values(), key=lambda p: p.get("start_offset", 0))
    placed: dict[str, tuple[int, int]] = {}
    taken: list[tuple[int, int]] = []

    def claim(key: str, span: tuple[int, int] | None) -> None:
        if span:
            placed[key] = span
            taken.append(span)

    # 1. exact, longest text first so a short value cannot cut into a long one
    for ph in sorted(order, key=lambda p: -len(p.get("selected_text") or "")):
        text = ph.get("selected_text") or ""
        if text.strip():
            claim(ph["key"], _exact(text, raw_text, taken))

    # 2. ignoring case and whitespace
    hay_norm, hay_index = _normalize(raw_text)
    for ph in order:
        if ph["key"] not in placed and (ph.get("selected_text") or "").strip():
            claim(ph["key"], _loose(ph["selected_text"], hay_norm, hay_index, taken))

    # 3. fuzzy, best score first across all remaining keys
    lines = _lines(raw_text)
    candidates = []
    for ph in order:
        text = (ph.get("selected_text") or "").strip()
        if ph["key"] not in placed and len(text) >= AUTOPLACE_MIN_FUZZY_CHARS:
            candidates.extend(_fuzzy_candidates(ph["key"], text, raw_text, lines))
    for _score, key, start, end in sorted(candidates, key=lambda c: -c[0]):
        if key not in placed and not _overlaps(start, end, taken):
            claim(key, (start, end))

    new_phs = {}
    for key, (start, end) in sorted(placed.items(), key=lambda kv: kv[1][0]):
        new_phs[key] = {
            "key": key,
            "type": recruiter_phs[key]["type"],
            "selected_text": raw_text[start:end],
            "start_offset": start,
            "end_offset": end,
            "value": None,
        }
    missing = [ph["key"] for ph in order if ph["key"] not in placed]
    return new_phs, missing
