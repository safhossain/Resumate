# Agent-facing text inventory (2026-12-10)

Bytes and claim counts are from `inventory.py` (a claim is a bullet,
paragraph or table row over 25 characters). "Points at code" counts claims
whose backticked identifiers resolve in tracked code: a rough upper bound on
"restates code", not a verdict.

| File | Bytes | Claims | Points at code | Loaded how |
|---|---:|---:|---:|---|
| `AGENTS.md` (via `CLAUDE.md` `@AGENTS.md`) | 21,852 | 52 | 37 (71%) | always in context |
| `docs/KNOBS.md` | 32,876 | 152 | 109 (72%) | on demand; also printed by `knobs.py <id>` |
| `docs/ARCHITECTURE.md` | 29,743 | 101 | 93 (92%) | on demand |
| `README.md` | 20,113 | 87 | 36 (41%) | human-facing, on demand |
| `docs/RECIPES.md` | 17,609 | 79 | 70 (89%) | on demand |
| `docs/UI.md` | 15,182 | 59 | 15 (25%) | on demand |
| `docs/PARSEE_RESUME.md` | 14,784 | 67 | 36 (54%) | on demand |
| `docs/PAGE_FITTING.md` | 11,923 | 47 | 34 (72%) | on demand |
| `docs/llm-pipeline-rework-validation.md` | 10,041 | 44 | 15 (34%) | on demand (historical record) |
| `docs/STATUS.md` | 8,920 | 43 | 24 (56%) | on demand |
| `docs/TESTING.md` | 8,306 | 33 | 30 (91%) | on demand |
| `backend/README.md` | 1,963 | 9 | 7 (78%) | on demand |
| `frontend/resumate-webapp/README.md` | 1,223 | 7 | 5 (71%) | on demand |
| `.cursor/rules/*.mdc` (10 files, untracked) | 46,678 | 234 | 119 (51%) | Cursor only, owner's machine |
| `.cursor/plans/*.md` (3 files, untracked) | 26,440 | 89 | 36 (40%) | Cursor only, owner's machine |
| **Total** | **267,664** | **1,103** | **666 (60%)** | |

No project skills exist (`.claude/` holds only `launch.json`). User-level
skills are generic web skills, unrelated to this repo.

## AGENTS.md, claim by claim

The "Now" column is the pruned root (condition B). After the eval the
prune rule shipped the minimal root (condition C) instead; see `REPORT.md`.

| Section | Bytes (approx.) | Class | Now |
|---|---:|---|---|
| What this is | 900 | judgment (product promise) | kept, 5 lines |
| Changing a setting / knobs.py | 1,000 | restates `knobs.py` docstring | one command line |
| Repo map | 4,600 | restates code layout | deleted |
| Running and verifying: individual check list | 2,600 | restates `check_all.py` | deleted (`check_all.py` runs all) |
| Owner's rules (DeepSeek only, real sessions) | 400 | judgment / policy | kept |
| Prerequisites, `npm run dev` venv note | 700 | restates README | deleted |
| Invariant: sensitive data never reaches an LLM | 1,500 | mostly enforced (`_verify_no_sensitive_leak`, `reject_if_detached_sensitive`, e2e prompt scan) | one judgment line: redact any new free-text source |
| Invariant: offset contract | 300 | restates ARCHITECTURE | pointer |
| Invariant: template delimiters | 200 | enforced (knob mirrors) | deleted |
| Invariant: UTF-8 everywhere | 200 | **now lint** (`check_invariants`: utf8 I/O) | deleted |
| Invariant: lazy provider SDKs | 200 | **now lint + cold-start import test** | deleted |
| Invariant: separation of duties | 1,400 | restates code; ACC/posting boundary **now e2e check** | one judgment line |
| Invariant: conservative page fitting | 1,700 | restates PAGE_FITTING; guards tested by `check_page_fit_policy` etc. | three-line judgment |
| Invariant: prompt string rules | 600 | **now runtime check** (unfilled `@@SLOT@@`), **lint** (brace-free mod_deg, no `str(payload)`); typography is code | deleted |
| Invariant: strict JSON schemas | 300 | **now runtime check** in `api_gateway._call` | deleted |
| Invariant: errors (502, partial success) | 300 | convention for new code | kept, two lines |
| Invariant: sessions | 700 | persistence **now lint**; defaults and dict order are judgment | two lines |
| Invariant: runs | 900 | convention for new runs | three lines |
| Trap: decoy provider scripts | 300 | **removed the trap** (scripts moved to `prototyping/`) | deleted |
| Trap: `CALL_RETRY*` wrappers | 300 | restates code | deleted |
| Trap: async routes | 400 | **now lint** | deleted |
| Trap: providers only via ask/ask_json; new stage needs classify | 500 | **now lint**; unknown stage **now fails e2e** | deleted |
| Trap: traces never record sensitive values | 150 | enforced by e2e scan | deleted |
| Trap: run state in memory; outputs not restored | 300 | restates STATUS | deleted |
| Trap: gitignored personal data | 350 | policy; `.gitignore` enforces commits | folded into owner's rules |
| Trap: TeX brace known issue | 300 | judgment (decided, leave alone) | kept, one line |
| Deeper docs table, keep docs current | 1,300 | pointers + judgment | short pointer list |

New mechanical checks: `scripts/check_invariants.py` (7 static rules + cold
start), `api_gateway.assert_strict_schema` and the unfilled-slot check, two
new e2e assertions in `check_all.py`, and `knobs.py --check` flags KNOB tags
inside Python strings (the KNOBS.md "never put a tag in a string" rule). It
also stopped failing on fresh clones (gitignored paths), a bug the eval
harness exposed.

## Other files

- `docs/KNOBS.md`: per-knob "also update" lists are judgment about mirrors
  that are not tagged; the rest restates code that `knobs.py <id>` prints.
- `docs/RECIPES.md`: ordered file lists for multi-file changes; mostly
  restates code paths, with a few judgment lines (redact new free text,
  no-ACC retry boundary) that now also live in the root or in checks.
- `docs/TESTING.md`: restates `check_all.py`, `sandbox.py` and `trace.py`
  usage strings, plus the owner's rules (also in the root).
- `docs/llm-pipeline-rework-validation.md`: a historical verification record,
  not instructions.
- Design docs (ARCHITECTURE, PAGE_FITTING, PARSEE_RESUME, UI, STATUS):
  mostly restate code, but carry decisions and their reasons ("why mirrors
  copy the first pass", rejected alternatives) that code cannot.
- `.cursor/` is untracked and exists only on the owner's machine; Claude
  Code never loads it. Not deleted here (it is not in git, so a deletion
  could not be undone); see the report.
