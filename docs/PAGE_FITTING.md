# Page fitting (`--pages N` / webapp Pages)

How Resumate fits a tailored resume to a page target, and how the layout
analysis behind it works. Applies to `docx` and `tex` with an LLM call. DOCX
needs LibreOffice for PDF measurement; TeX uses the pdflatex output; both are
read with PyMuPDF. TXT has no page processing.

A page target is a goal, not permission to empty an experience entry or to
discard several bullets at once. The policy below replaced an earlier version
that turned last-page line counts into deletion quotas and removed too much.

## Content first, measured edits afterwards

The first `CALL` does the content work. It sees only a soft page-target
paragraph: no layout metrics, no character budgets. The webapp does not
pre-render. The CLI still pre-renders the original values when `--pages` is
set and prints the metrics, but does not send them to the LLM.

After rendering:

1. **First page-fit edit: shorten only.** Local guards reject any new
   deletion (sentinel or blank value) even if the model proposes one.
2. **Later edits, only while still over target:** keep shortening, and
   optionally remove **at most one** structurally safe standalone bullet per
   pass. Removal is never a quota derived from line estimates.
3. **Every entry keeps at least one substantive bullet.** The prompt prefers
   two for current or relevant entries; the template policy and local guards
   enforce the minimum.
4. **Restoration (webapp only):** when a candidate that deleted a bullet
   fits, the app re-renders with that bullet restored (other edits kept) and
   keeps the restoration only if it still fits.

The webapp runs one automatic edit inside `/tailor` and offers manual edits
through `/retry` (each a new output). `_page_fit_edit` in
`routers/tailor.py` calls `RETRY`, renders, measures, tries restoration and
optional key-word repair. Key-word repair cannot delete and must also fit.

The CLI runs up to two edits: `first_retry_fn` / `second_retry_fn` in
`backend/pipeline.py` pick `CALL_RETRY` / `CALL_RETRY2` or the `_TEX`
variants, which delegate through `_retry_from_payload` to `RETRY`, sharing the
prompts and removal guards. The second edit asks for confirmation on a TTY or
runs with `-y`. Restoration, declutter, a separate retry model and key-word
orchestration are not in the CLI yet.

Cover letters use their own `CL_RETRY` loop (up to two automatic edits,
including requirement-table row lists). The resume removal policy does not
govern those.

## Template-derived removal policy

`backend/parsers_and_generators/resume_entries.py`: `RemovalPolicy`,
`build_removal_policy(template_path, format, editable_keys)` and
`guard_removals`. The policy is built from the run's actual template, not
from PDF matches or key names. It lists whole-bullet placeholder keys that
may be removed, grouped by entry, with the number of fixed (non-placeholder)
bullets that also count as survivors.

- **DOCX**: Word numbering with a bullet format (including inherited list
  styles and level overrides) or literal bullet paragraphs define bullets;
  a contiguous run of such paragraphs is one group. Decimal numbering is not
  treated as a removable bullet. Headings are never bullets.
- **TeX**: `\resumeItem{...}` items inside `\resumeItemListStart` /
  `\resumeItemListEnd` or `itemize` / `enumerate` scopes. Plain `\item`
  placeholders cannot be removed (the renderer cannot delete them); fixed
  `\item` text still counts as a survivor. Templates defining macros inside
  the body, or with unbalanced lists, get an empty policy.
- **Never removable**: unknown structures, partial bullet selections (a
  token plus other text), bullets in nested DOCX tables (the renderer does
  not clean sentinels there), TXT, and any key reused somewhere unsafe
  (every occurrence must be a safe whole-bullet slot). A partial-token bullet
  does not count as a fixed survivor.
- The policy sent to the LLM holds keys, group ids and counts only, never
  template text or sensitive values. An unreadable template produces an empty
  policy rather than failing the run.

`guard_removals(previous, proposed, policy, allow_removals, max_removals)`
turns accepted blanks into the exact sentinel, restores blocked deletions,
restores all new deletions in a group that would be left empty, and applies
the cap. It never resurrects an earlier deletion. The first `CALL` uses it to
reject blank values, illegal sentinels and orphaned entries; `RETRY` adds
`allow_removals = attempt > 1 and pages_now > target` and `max_removals=1`;
`KEYWORD_REPAIR` allows none. Keys already set to the sentinel are excluded
from retry and repair edits.

`REMOVE_BULLETPOINT` is only the rendering protocol for an accepted deletion:
DOCX removes sentinel paragraphs from the body and immediate table cells
after render; TeX strips the `\resumeItem{REMOVE_BULLETPOINT}` line before
pdflatex.

## Page measurement

`get_docx_page_info` converts through LibreOffice and delegates to
`get_pdf_page_info`; TeX calls the PDF helper directly. Result:
`{page_count, last_page_fill_pct}` (fill = fraction of page height reached by
the last page's blocks). A missing measurement can prove neither fit nor
overflow. A manual retry remeasures a missing previous page count; if it is
still unavailable it stays unknown and no deletion is authorized.

## Layout analysis (MBP)

**MBP** = multi-line bullet or paragraph: a rendered element that wraps to two
or more visual lines. **Visual line** = a row of text grouped by
Y-coordinate, not PyMuPDF's block/line structure (one visual line can be
split across PyMuPDF lines, and lines can sit in separate blocks).

`visual_lines.analyze_mbps(pdf_path, mod_fields)` (DOCX wrapper:
`page_count_docx.analyze_mbps_from_docx`):

1. Flatten spans per page and cluster them by Y (`Y_CLUSTER_TOLERANCE`, about
   3 pt); each cluster is a visual line.
2. Group visual lines into elements: bullets start with a marker; continuation
   lines are indented past it (the first continuation's x sets the reference).
3. Skip headings and keys ending in `_name`, `_role`, `_url`, `_tech`
   (template-combined fields; knob `mbp.skip_keys`).
4. Classify each MBP by last-line fill against the 75th-percentile line width:
   Tier A < 25 %, Tier B < 55 %, Tier C otherwise (knob `mbp.tiers`).
5. Fuzzy-match element text to placeholder values (SequenceMatcher, threshold
   0.55, knob `mbp.match_threshold`).
6. Count last-line words (punctuation-only tokens ignored) and estimate the
   source length for **one fewer line** from the element's own rendered text:
   the share of characters in its first n-1 lines, applied to the value's
   length (`_one_fewer_line_estimate`). A four-line paragraph targets three
   lines, not one. No usable observation gives no estimate.

`MbpDetail` adds `last_line_word_count`, `is_short_tail` (one or two words),
`target_line_count` (n-1), `estimated_target_chars` and
`estimated_chars_to_cut`. `one_line_cap` / `chars_over` remain only for the
CLI and debug tools. `MbpAnalysis.short_tail_targets` sorts short tails first.

`LLM_CALL._format_mbp_analysis` writes the retry's layout block: short tails
(bullets and paragraphs, any tier) first, then the remaining targets, each
with its line count, n-1 target, last-line words and estimated cut. All tiers
may be shortened. The last-page line count is shown as context only: it
includes fixed text and is not a number of lines to delete. There is no
mandatory deletion count and no extra margin line. Without analysis the
retry may still shorten conservatively but gets no line estimates.

These are heuristics: fuzzy matching, glyph widths, word boundaries and
template text mean only the next render shows the real saving.

MBP analysis needs a successful PDF render; a TeX render failure takes the
`render_error` path instead.

## Tools and checks

- `python -m backend.page_metrics --render tex`: render without the LLM and
  dump visual lines and elements.
- `python -m backend.pdf_dump`: raw PyMuPDF block/line/span boxes.
- `page_info.py` holds the old block-based analysis (kept, not used by the
  pipelines).
- Focused checks (project venv): `scripts/check_visual_line_targets.py`,
  `scripts/check_resume_entries.py`, `scripts/check_page_fit_policy.py`.
