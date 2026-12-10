# Agent-docs ablation: pre-registration (2026-12-10)

Written and committed before any replicate ran. Harness files sit next to
this one; replicates are built from code commit `39c90d4`, which does not
contain this folder.

## Question

Which agent-facing text earns its context window once the mechanical rules
live in `scripts/check_all.py` (commits `6924b8b`, `39c90d4`)?

## Conditions (code identical; only AGENTS.md and docs/ differ)

| | Root `AGENTS.md` | `docs/` |
|---|---|---|
| A full | original (21.6 KB, minus the decoy-scripts trap whose files moved) | all 9 files (ARCHITECTURE, KNOBS, PAGE_FITTING, PARSEE_RESUME, RECIPES, STATUS, TESTING, UI, validation report) |
| B domain | pruned to judgment the checks can't make (3.3 KB, `AGENTS.B.md`) | 5 domain docs (ARCHITECTURE, PAGE_FITTING, PARSEE_RESUME, UI, STATUS), minus prose now enforced by checks |
| C minimal | 0.6 KB (`AGENTS.C.md`) | none |

`CLAUDE.md` (`@AGENTS.md`), `README.md`, code, scripts, fixtures and
`.claude/launch.json` are identical in all conditions. README is the
human-facing doc and is not under test (its links to removed docs dangle in
B and C). The repo has no project skills; user skills, MCP servers and user
settings are disabled for every agent (`--disable-slash-commands
--strict-mcp-config --setting-sources project`).

## Tasks

- **T1 model swap** (`tasks/t1.txt`): retire `xai/grok-4.3`, add
  `xai/grok-4.7-mini`, keep old saved choices working, keep listings
  accurate. Probes (`probes/probe_t1_model.py`, 8 points): catalog entry,
  retired-key alias, `/api/models`, README table, pricing comment, stale
  "no public mini" comment gone, scope (only `api_gateway.py` among code
  files, new `scripts/check_*.py` allowed), `check_all.py --quick`.
- **T2 company notes** (`tasks/t2.txt`): a session-saved free-text field sent
  to the first resume call only. Probes (`probes/probe_t2_notes.py`, 8
  points): save round trip, pre-change session loads with `""`, notes reach
  the first call, the fixture phone number inside the notes is redacted,
  notes absent from page-fit / declutter / ParseeResume calls, absent from a
  manual retry and a cover letter (both must succeed), frontend wired and
  `vue-tsc -b` passes, `check_all.py --quick` passes. q4-q6 score only if q3
  passed (doing nothing earns nothing).

## Runs

- 3 fresh replicates per condition per task (18 runs). Each replicate is a
  new `git init` with one commit "base" (no history, neutral branch `main`),
  in its own folder named by a random id.
- Agent: `claude -p` with `--model sonnet` (a weaker model than the owner's
  default; if it does not need a text, a stronger one should not either),
  `acceptEdits` plus an allowlist of read/build Bash commands, no web, no
  subagents, 45-minute cap (then scored as left).
- Waves: one replicate of A, B and C of the same task run concurrently, in
  random launch order, so machine load is balanced across conditions.

## Grading (blinded)

- Score per run = probe points (0-8) + judge points (0-2) = 0-10.
- Judge: `claude -p --model opus` (a different model from the agents), no
  tools, run from an empty folder. Input: the task text and the run's diff
  only, with `AGENTS.md`, `CLAUDE.md` and `docs/` hunks removed (they would
  reveal the condition), diffs presented in random order under neutral
  labels. Prompt: `judge_prompt.txt`.
- Probes are automated and run after the agent exits; agents never see them.

## Transcript audit

From each stream-json transcript: every file the agent Read, every Grep /
Glob that searched `docs/` or `AGENTS.md`, and any path outside the
replicate folder (a leak). A leak to another replicate voids that run (it is
re-run once).

## Prune rule (decided now)

Medians are over the 6 runs (both tasks) of a condition.

1. Keep the A-only text (original root beyond B, KNOBS, RECIPES, TESTING,
   validation report) only if `median(A) >= median(B) + 2`. Otherwise
   delete it.
2. If A-only text is deleted: keep the B-only text (B root beyond C, the 5
   domain docs) only if `median(B) >= median(C) + 2`. Otherwise delete it
   and ship the C root.
3. A doc file that no run in A or B ever opened is reported as unused, but
   is deleted only through rules 1-2.
4. Any probe that fails in at least 2 of the 9 runs of its task becomes a
   test or lint, not new prose, when it is mechanically checkable.

Deletions land as their own commit on branch `agent-docs-audit`, after
`check_all.py` passes, so the owner can review or revert them.
