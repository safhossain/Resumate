# Agent-docs ablation: report (2026-12-10)

Design and prune rule: `PREREGISTRATION.md` (committed in `28a0812` before
any run). Claim inventory: `INVENTORY.md`. Per-run data: `results/`.

## Scorecard (score = hidden probes 0-8 + blinded judge 0-2)

| Task | A full (21.6 KB root + 9 docs) | B domain (3.3 KB root + 5 docs) | C minimal (0.6 KB root) |
|---|---|---|---|
| T1 model swap | 10, 10, 9 (median 10) | 10, 10, 10 (10) | 10, 10, 10 (10) |
| T2 company notes | 10, 10, 10 (10) | 10, 10, 10 (10) | 10, 10, 10 (10) |
| **All 6 runs** | **median 10** | **median 10** | **median 10** |

Every run passed all 8 probes. Those probes included the hidden stress tests:
phone number redacted inside the new notes, notes kept out of page-fit,
declutter, manual retry and cover-letter calls, and old sessions loading. The
judge marked one A run down a point: it relied on the alias map alone and
left an over-long rewrapped comment, after reading KNOBS and RECIPES.

**Prune rule outcome:** median(A) - median(B) = 0 < 2, so the A-only text is
deleted. median(B) - median(C) = 0 < 2, so the B-only text is deleted as
well. The C root ships as `AGENTS.md` and `docs/` is removed.

## Cost and effort (medians of 3; not part of the prune rule)

| Task | | A | B | C |
|---|---|---:|---:|---:|
| T1 | agent turns | 14 | 11 | 8 |
| T1 | cost (USD, list price) | 0.19 | 0.13 | 0.12 |
| T2 | agent turns | 37 | 29 | 54 |
| T2 | cost (USD, list price) | 0.64 | 0.58 | 0.92 |

- **Where extra text hurt:** on the small task (T1), the full set cost about
  50% more and took more turns for the same result. The only judge deduction
  was an A run.
- **Where extra text helped:** on the larger task (T2), agents without any
  design doc (C) explored longer: 54 turns against 29 for B, and about 1.6x the
  cost of B. The outcome was the same. This is the strongest signal that some
  of B's text (ARCHITECTURE and UI, the two docs B agents opened) saves work.
  The pre-registered rule scores outcomes only, so it does not keep them.

## Which docs were opened (Read, or cat/sed through Bash)

| Doc | A runs (of 6) | B runs (of 6) |
|---|---:|---:|
| README.md (all conditions) | 6 | 5 |
| docs/ARCHITECTURE.md | 5 | 4 |
| docs/UI.md | 3 | 3 |
| docs/RECIPES.md | 4 | n/a |
| docs/KNOBS.md | 3 | n/a |
| docs/STATUS.md | 2 | 0 |
| AGENTS.md (already in context) | 1 | 0 |
| docs/PAGE_FITTING.md | **0** | **0** |
| docs/PARSEE_RESUME.md | **0** | **0** |
| docs/TESTING.md | **0** | n/a |
| docs/llm-pipeline-rework-validation.md | **0** | n/a |

No run touched another replicate, the eval folder or the real repo.

## Limits, read before trusting the deletion

- **Ceiling effect.** With the mechanical rules now in `check_all.py`, both
  tasks were solved by every condition, so the eval could not show a benefit
  from text even where one exists. "No measurable benefit on two tasks" is
  weaker than "no benefit". The tasks did not touch page fitting, the
  ParseeResume or the offset contract, where the deleted design docs held
  the most judgment.
- **One model** (Sonnet 5.5 agents, Opus 5.5 judge), 3 replicates, 2 tasks.
- The judge gave 17 of 18 runs full marks, so the probes carried the signal.

## Deviations from the pre-registration

1. **Leak definition narrowed.** Each agent writes to its own per-session
   temp folder; those paths are outside the replicate but hold no other
   condition's text, so they do not count as leaks. Only the eval folder,
   another replicate or the real repo counts.
2. **One wave re-run.** The third T2 wave (one run per condition) was cut
   off by the account's usage limit mid-run (one run made no change). All three were
   voided together and re-run on fresh replicates (`results/voided.jsonl`).

## Failure modes turned into checks (not prose)

- No probe failed in 2 or more runs, so rule 4 added nothing from the eval
  itself.
- Found while building it: `knobs.py --check` failed on every fresh clone
  (docs named gitignored personal paths). Fixed in `39c90d4`.
- Deleting docs left about 20 dangling pointers in code comments and
  READMEs. `check_invariants.py` now fails on a `docs/*.md` reference or a
  Markdown link to a missing file, so the next deletion cannot leave them.

## Not touched

`.cursor/` (10 rules, 3 plans, 73 KB) is untracked and only on the owner's
machine; Claude Code never loads it. Deleting it could not be undone through
git, so that is the owner's call. Most of it duplicates the deleted docs.
