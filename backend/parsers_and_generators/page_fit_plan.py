"""Choose the fewest, cheapest page-fit edits expected to reach a page target.

The layout analysis (``visual_lines.analyze_mbps``) lists every wrapped
element that could lose a line. This module decides which of them a page-fit
pass should touch, so the retry model edits as little as possible:

1. Space to recover: the height of the content past the target page
   (``MbpAnalysis.overflow_pt``), counting each line as one pitch. Free space at
   the bottom of the last target page is ignored, so the estimate leans towards
   more savings; the pipeline re-renders and undoes edits that turn out to be
   unneeded.
2. What one edit saves: one line of that element (its own line pitch, so a
   single-spaced skills line is worth less than a 1.5-spaced bullet).
3. What one edit costs: the characters it must cut (information lost), per
   point saved. One- and two-word tails are usually the cheapest.
4. Pick the cheapest candidates until their savings cover the space to
   recover. Expensive rewrites (many characters per point saved) are held back
   while cheap candidates remain: the next render shows whether they are needed
   at all. The rest stay in reserve for a later pass.

Everything here is an estimate; only a new render proves a saving.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .visual_lines import MbpAnalysis, MbpDetail

# KNOB fit.buffer_lines: extra lines of savings the planner adds on top of the measured overflow
FIT_BUFFER_LINES = 0.0
# KNOB fit.cut_margin_chars: characters added to each planned edit's minimum cut, so the wrap point actually moves
CUT_MARGIN_CHARS = 3
# KNOB fit.cheap_cost_per_pt: chars cut per point saved above which an edit waits until cheaper ones are used up
CHEAP_COST_PER_PT = 2.0


@dataclass
class PlannedEdit:
    """One element the retry should shorten by exactly one rendered line."""
    key: str
    kind: str
    lines_now: int
    target_lines: int
    last_line_text: str
    last_line_words: int
    value_chars: int
    min_cut: int | None         # estimated characters to lose the last line
    suggested_cut: int | None   # min_cut plus a small margin
    save_pt: float              # vertical space one line of this element takes
    note: str = ""              # e.g. an earlier edit did not drop a line

    @property
    def cost_per_pt(self) -> float:
        """Characters lost per point saved (unknown estimates rank last)."""
        cut = self.min_cut if self.min_cut is not None else self.value_chars
        return cut / self.save_pt if self.save_pt > 0 else float("inf")


@dataclass
class FitPlan:
    pages_now: int | None
    target_pages: int
    required_pt: float | None       # None when the geometry was not measured
    line_pitch: float
    selected: list[PlannedEdit] = field(default_factory=list)
    reserve: list[PlannedEdit] = field(default_factory=list)

    @property
    def keys(self) -> list[str]:
        return [e.key for e in self.selected]

    @property
    def planned_pt(self) -> float:
        return sum(e.save_pt for e in self.selected)

    @property
    def available_pt(self) -> float:
        return self.planned_pt + sum(e.save_pt for e in self.reserve)

    @property
    def reachable(self) -> bool | None:
        """Whether shortening every candidate could cover the overflow."""
        if self.required_pt is None:
            return None
        return self.available_pt >= self.required_pt


def _planned_edit(detail: MbpDetail, pitch: float, cut_margin: int, note: str) -> PlannedEdit:
    min_cut = detail.estimated_chars_to_cut
    suggested = None
    if min_cut is not None:
        suggested = min(detail.total_chars - 1, min_cut + cut_margin)
    return PlannedEdit(
        key=detail.key,
        kind=detail.kind,
        lines_now=detail.visual_line_count,
        target_lines=detail.target_line_count or max(1, detail.visual_line_count - 1),
        last_line_text=detail.last_line_text,
        last_line_words=detail.last_line_word_count,
        value_chars=detail.total_chars,
        min_cut=min_cut,
        suggested_cut=suggested,
        save_pt=detail.line_pitch_pt or pitch,
        note=note,
    )


def plan_fit(
    analysis: MbpAnalysis | None,
    *,
    pages_now: int | None,
    target_pages: int,
    editable: Iterable[str] | None = None,
    exclude: Iterable[str] = (),
    notes: dict[str, str] | None = None,
    buffer_lines: float = FIT_BUFFER_LINES,
    cut_margin: int = CUT_MARGIN_CHARS,
    cheap_cost_per_pt: float = CHEAP_COST_PER_PT,
) -> FitPlan | None:
    """The cheapest set of one-line edits expected to reach *target_pages*.

    Returns None without an analysis. *editable* limits candidates to keys the
    retry may edit; *exclude* drops keys (for example, ones already shortened
    in this run); *notes* attaches a per-key hint such as "the previous edit
    did not drop a line".
    """
    if analysis is None:
        return None
    allowed = set(editable) if editable is not None else None
    skip = set(exclude)
    pitch = analysis.line_pitch or 0.0
    candidates = [
        _planned_edit(d, pitch, cut_margin, (notes or {}).get(d.key, ""))
        for d in analysis.mbp_details
        if d.key not in skip and (allowed is None or d.key in allowed)
    ]
    candidates = [c for c in candidates if c.save_pt > 0]
    candidates.sort(key=lambda c: (c.cost_per_pt, -c.save_pt, c.key))

    if pages_now is not None and pages_now <= target_pages:
        return FitPlan(pages_now, target_pages, 0.0, pitch, reserve=candidates)
    required = analysis.overflow_pt(target_pages) if pages_now is not None else None
    plan = FitPlan(pages_now, target_pages, required, pitch)

    cheap = [c for c in candidates if c.cost_per_pt <= cheap_cost_per_pt]
    pool = cheap or candidates
    if required is None:
        # No geometry (or no page count): start with the cheap short tails.
        chosen = [c for c in pool if 1 <= c.last_line_words <= 2] or pool[:1]
    else:
        goal = required + buffer_lines * pitch
        chosen, saved = [], 0.0
        for candidate in pool:
            if saved >= goal:
                break
            chosen.append(candidate)
            saved += candidate.save_pt
        # Greedy picks can overshoot (a small-saving line picked early). Drop
        # any pick the goal no longer needs, biggest cut first, so the plan
        # touches as few values as possible.
        if saved >= goal:
            for candidate in sorted(chosen, key=lambda c: c.min_cut or c.value_chars, reverse=True):
                if saved - candidate.save_pt >= goal:
                    chosen.remove(candidate)
                    saved -= candidate.save_pt
    chosen_keys = {c.key for c in chosen}
    plan.selected = chosen
    plan.reserve = [c for c in candidates if c.key not in chosen_keys]
    return plan
