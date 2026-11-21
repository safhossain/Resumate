"""Carry placeholders over to a new version of the same document.

Placeholders store ``start_offset`` / ``end_offset`` into the document's
``raw_text`` (the offset contract in docs/ARCHITECTURE.md). When the user
replaces the file with an edited copy, the new ``raw_text`` is diffed against
the old one and every placeholder is mapped through the diff:

- ``exact``: both ends sit in unchanged text and the span's text is the
  same. Only its offsets shift.
- ``edited``: both ends sit in unchanged text but the text between them
  changed (a word edited inside a bullet). Kept, with the new text, when it is
  still similar enough to the old (``REBASE_MIN_SIMILARITY``).
- ``relocated``: an end moved into changed text, but the old text appears
  exactly once in the new document. Re-attached there.
- ``detached``: anything else. The placeholder keeps its key, type and value
  and waits for the user to re-attach it to new text.

A span never gains or loses a line break when it is carried over (docx
templates replace text within one paragraph). Text inserted right at a
placeholder's edge stays outside it. Pure function: no I/O, no session
access, so the document library can reuse it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher

# KNOB rebase.min_similarity: how similar an edited span must stay to its old text to keep the placeholder
REBASE_MIN_SIMILARITY = 0.5

STATUSES = ("exact", "edited", "relocated", "detached")
# Keep the better-anchored placeholder when two carried spans overlap.
_RANK = {"exact": 0, "edited": 1, "relocated": 2}


@dataclass
class RebaseItem:
    key: str
    type: str
    status: str
    old_text: str
    new_text: str | None = None
    start: int | None = None
    end: int | None = None
    similarity: float = 1.0

    def as_dict(self) -> dict:
        return {
            "key": self.key, "type": self.type, "status": self.status,
            "old_text": self.old_text, "new_text": self.new_text,
            "similarity": round(self.similarity, 3),
        }


@dataclass
class RebaseResult:
    # Carried placeholders, in their original list order, with new offsets.
    placeholders: dict = field(default_factory=dict)
    # Placeholders waiting to be re-attached: their old dict plus ``position``
    # (index in the old list order, used to put them back where they were).
    detached: list[dict] = field(default_factory=list)
    items: list[RebaseItem] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        out = {status: 0 for status in STATUSES}
        for item in self.items:
            out[item.status] += 1
        return out


def _position_maps(old: str, new: str):
    """Map a span's start and end through the diff of *old* -> *new*.

    An end inside unchanged text maps directly. A change that begins exactly
    at a span's start, or ends exactly at its end (the first or last word was
    edited), belongs to the span, so that end maps to the edge of the new
    text. A change that runs past the span's edge leaves the end unmappable.
    Insertions exactly at an edge map through the unchanged text, so they
    stay outside the span.
    """
    ops = SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    equal = [(i1, i2, j1) for tag, i1, i2, j1, _j2 in ops if tag == "equal"]
    changed = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in ops if tag != "equal" and i1 < i2]

    def map_start(p: int) -> int | None:
        for i1, i2, j1 in equal:
            if i1 <= p < i2:
                return j1 + (p - i1)
        for i1, _i2, j1, _j2 in changed:
            if i1 == p:
                return j1
        return None

    def map_end(p: int) -> int | None:
        for i1, i2, j1 in equal:
            if i1 < p <= i2:
                return j1 + (p - i1)
        for _i1, i2, _j1, j2 in changed:
            if i2 == p:
                return j2
        return None

    return map_start, map_end


def _unique_occurrence(text: str, haystack: str) -> int | None:
    if not text:
        return None
    first = haystack.find(text)
    if first < 0 or haystack.find(text, first + 1) >= 0:
        return None
    return first


def _carry_value(ph: dict, new_text: str):
    """A sensitive value that was an unedited copy of the captured text
    follows the new text; a value the user typed is kept (as resize does)."""
    value = ph.get("value")
    if value is not None and value == ph.get("selected_text"):
        return new_text
    return value


def rebase_placeholders(
    old_raw: str,
    new_raw: str,
    placeholders: dict,
    *,
    min_similarity: float = REBASE_MIN_SIMILARITY,
) -> RebaseResult:
    """Map *placeholders* (``{key: placeholder dict}``) from *old_raw* onto *new_raw*."""
    map_start, map_end = _position_maps(old_raw, new_raw)
    carried: list[tuple[int, RebaseItem, dict]] = []  # (old position, item, placeholder)
    result = RebaseResult()

    for position, (key, ph) in enumerate(placeholders.items()):
        old_text = ph.get("selected_text") or ""
        item = RebaseItem(key=key, type=ph.get("type", "tailor"), status="detached", old_text=old_text)
        start, end = map_start(ph["start_offset"]), map_end(ph["end_offset"])
        if start is not None and end is not None and start < end:
            new_text = new_raw[start:end]
            if new_text.count("\n") == old_text.count("\n"):
                if new_text == old_text:
                    item.status = "exact"
                else:
                    item.similarity = SequenceMatcher(None, old_text, new_text, autojunk=False).ratio()
                    if item.similarity >= min_similarity:
                        item.status = "edited"
                if item.status != "detached":
                    item.start, item.end, item.new_text = start, end, new_text
        if item.status == "detached":
            found = _unique_occurrence(old_text, new_raw)
            if found is not None:
                item.status = "relocated"
                item.start, item.end, item.new_text = found, found + len(old_text), old_text
        if item.status == "detached":
            result.detached.append({**ph, "position": position})
        else:
            carried.append((position, item, ph))
        result.items.append(item)

    # Two carried spans must not overlap: keep the better-anchored one.
    kept: list[tuple[int, RebaseItem, dict]] = []
    for entry in sorted(carried, key=lambda e: (e[1].start, e[1].end)):
        if kept and entry[1].start < kept[-1][1].end:
            loser = max(kept[-1], entry, key=lambda e: (_RANK[e[1].status], e[0]))
            if loser is kept[-1]:
                kept[-1] = entry
            loser[1].status = "detached"
            result.detached.append({**loser[2], "position": loser[0]})
            continue
        kept.append(entry)

    for position, item, ph in sorted(kept, key=lambda e: e[0]):
        result.placeholders[item.key] = {
            **ph,
            "start_offset": item.start,
            "end_offset": item.end,
            "selected_text": item.new_text,
            "value": _carry_value(ph, item.new_text),
        }
    for item in result.items:
        if item.status == "detached":
            item.start = item.end = item.new_text = None
    # ``after``: the nearest earlier placeholder that was carried, so a
    # re-attached one can return to its place in the list.
    old_order = list(placeholders)
    for d in result.detached:
        d["after"] = next(
            (k for k in reversed(old_order[: d["position"]]) if k in result.placeholders), None,
        )
    result.detached.sort(key=lambda d: d["position"])
    return result
