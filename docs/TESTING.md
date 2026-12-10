# Testing and debugging

How to check a change end to end: the one-command check, the sandbox (the
real webapp on throwaway data with a fake or DeepSeek LLM), run traces,
rendered pages and real sessions. Read this before you call a change done.

## Rules for agents (owner's decisions, 2026-12-10)

- **Real provider calls: DeepSeek only** (`deepseek/v4.1-flash` by default,
  `deepseek/v4-pro` when the cheap model is not enough). The sandbox enforces
  it: `RESUMATE_ALLOWED_PROVIDERS=deepseek` makes every other provider fail
  and hides other models from `/models`. Prefer the fake LLM; use DeepSeek
  when the change depends on what a real model writes.
- **Real sessions may be opened** to reproduce a bug. Read them in place, or
  copy one into the sandbox (`sandbox.py import-session`) and run it there,
  so the owner's sessions and outputs are never written by a test. Never
  commit or paste their contents anywhere (they hold a real resume).

## Python

`python` on this machine's PATH may be the Microsoft Store one with none of
the dependencies. Every script below can be started with any python: it
re-runs itself with the project venv, found through `$RESUMATE_PYTHON`, the
first line of `.resumate-python` at the repo root (gitignored; one per
machine), or `.venv/` / `venv/` (`scripts/_venv.py`).

## The one command

```bash
python scripts/check_all.py            # everything offline, about 2 minutes
python scripts/check_all.py --quick    # Python checks only (about 30 s)
python scripts/check_all.py --live     # plus real DeepSeek runs (a few cents)
python scripts/check_all.py -k parsee  # only checks whose name matches
```

It runs `py_compile`, `knobs.py --check`, every `scripts/check_*.py`,
`pipeline_smoke.py`, `vue-tsc`, the frontend persistence test and the
**sandbox e2e** check: seed the fixtures into a temporary folder, tailor each
format through the real API with the fake LLM (DOCX with page fitting and a
cover letter, the Parsee pair, TeX, TXT), and scan every recorded prompt for
the sessions' sensitive values. A summary table ends the output; failing
checks print their last lines.

## Fixtures (`fixtures/`, tracked)

Made-up documents for a made-up person (Jordan Avery, 555 number,
example.com address). `python scripts/make_fixtures.py` rewrites them and
`fixtures/seed.json` (which text to mark, with which key and type).

| File | Use |
|---|---|
| `resume_overflow.docx` | Fills 91% of one page. The fake tailoring lengthens bullets, so it overflows and page fitting runs (2 passes and undo trials). |
| `parsee_resume.docx` | ParseeResume of the Parsee pair: mirrors plus an extra job and bullets (Parsee-only keys). |
| `resume.tex`, `resume.txt` | Same resume in the other formats (`\resumeItem` lists in the TeX). |
| `cover_letter.docx` | Letter with a 3-row requirement table and the reserved `date_0`. |
| `posting.txt` | Long posting with pay, benefits and EEO text, so declutter runs. |
| `acc.md` | ACC that contains the phone number once, so the ACC scrub has work. |

## Sandbox (`scripts/sandbox.py`)

The real FastAPI app and Vue UI, with `RESUMATE_DATA_DIR=sandbox/data`
(gitignored) and a fake LLM by default.

```bash
python scripts/sandbox.py seed [--reset]        # fixtures -> 4 ready sessions
python scripts/sandbox.py tailor DOCX [--cover-letter] [--llm fake|deepseek|replay:<trace>]
python scripts/sandbox.py api [--llm ...] [--delay 3]   # API on :8001
python scripts/sandbox.py ui                     # UI on :5190, proxied to :8001
python scripts/sandbox.py import-session <id>    # copy a real session in (read-only on the original)
python scripts/sandbox.py status | reset
```

- `tailor` runs a whole tailor (and optionally a cover letter) in-process
  against a seeded session (id, name or part of a name), prints each stage,
  the page result, the stages' changed fields and the trace path. It is the
  fastest way to exercise a pipeline change.
- In Claude Code the preview tool starts `sandbox-api` (or
  `sandbox-api-deepseek`) and `sandbox-ui` from `.claude/launch.json`. Open
  a seeded session, paste `fixtures/posting.txt` into Job Posting, click
  Tailor Resume. The model dropdowns only offer DeepSeek models there; the
  fake LLM answers whatever model is picked.
- `--delay 3` makes every fake reply wait 3 s, to test spinners, Cancel and
  the ignored-reply notice.

### LLM modes (`backend/llm_integration/sandbox_llm.py`)

Set through `RESUMATE_LLM_MODE`, read by `api_gateway._call` on every call:

- `real` (default): the providers. `RESUMATE_ALLOWED_PROVIDERS` limits them.
- `fake`: deterministic, schema-valid replies shaped like real ones, no
  network. Tailoring appends a clause to sentence-like values (turn off with
  `RESUMATE_FAKE_GROWTH=0`); page-fit edits cut about what the EDIT PLAN
  asks; letters, repairs and the ParseeResume call get plausible text. It
  never deletes a bullet. Good for orchestration, rendering, UI, runs and
  privacy checks, not for judging prompt quality.
- `replay:<trace.jsonl>`: the replies recorded in a trace, in order per
  stage, fitted to the current schema; then fake. Reproduces a real run's
  LLM side for free while you change the code around it (planner, guards,
  rendering).

## Run traces (`backend/run_trace.py`, `scripts/trace.py`)

Every background run (tailor, retry, cover letter, ParseeResume regenerate)
writes `<sessions>/<session_id>/traces/<run_id>.jsonl`, in the sandbox and
in real use alike. It survives failed and cancelled runs. Lines:

- `llm`: stage (`tailor`, `retry`, `keyword_repair`, `declutter`,
  `cover_letter`, `cl_retry`, `cl_repair`, `parsee`...), model, mode, effort,
  duration, and the system prompt, user prompt and reply exactly as sent and
  received (errors too).
- `pages`: page count and fill after each render (`initial`, `fit pass n`),
  with the values that pass edited.
- `fit_plan`: each page-fit pass's plan (overflow in pt, planned keys, cuts,
  notes from earlier passes).
- `undo_trial`, `keyword_repair`, `run_start`, `run_end` (status, error).

```bash
python scripts/trace.py                  # recent sandbox traces (--real: backend/sessions)
python scripts/trace.py latest           # numbered timeline
python scripts/trace.py <run_id> --show 4 --part prompt
python scripts/trace.py <run_id> --scan  # any sensitive value in a prompt? exit 1 if so
```

Prompts in a trace are what the provider already received, so a trace holds
no more than that; it lives in the gitignored sessions folder.

## Looking at rendered pages

```bash
python scripts/render_pages.py fixtures/resume_overflow.docx
python scripts/render_pages.py --output <session_id> <output_id> [--real]
```

Converts DOCX/TXT (LibreOffice) or TeX (pdflatex) to PDF, prints the page
count and last-page fill, and writes one PNG per page to
`sandbox/renders/<name>/`. Claude Code can open the PNGs with Read.

## Debugging recipes

- **"Why did page fitting cut this?"** `trace.py <run>`: the `fit_plan`
  lines show what was planned and why, `pages` lines what each render
  measured, `undo_trial` lines which cuts were reverted. `--show N` for the
  exact RETRY prompt and reply.
- **A bug in a real session.** `sandbox.py import-session <id>`, then
  `sandbox.py tailor <id> --llm replay:backend/sessions/<id>/traces/<run>.jsonl`
  to rerun its recorded replies against your fix (or `--llm deepseek`).
- **A prompt change.** `sandbox.py tailor DOCX --llm deepseek` before and
  after, then compare the two traces' replies and the rendered pages.
- **A UI change.** Start `sandbox-api` and `sandbox-ui`, drive the page,
  check the console, take a screenshot.
- **Privacy.** `trace.py <run> --scan` on every trace the change touched;
  the sandbox e2e check does this for all seeded sessions.

## Coverage limits

The fake LLM never removes bullets and writes no real content, so removal
guards with a real model, prompt quality and model-specific quirks (TeX
braces) still need DeepSeek or replayed traces. DeepSeek is not the default
model (Claude Opus), so provider-specific behavior of other models is not
covered. The CLI (`backend/main.py`) has no sandbox mode beyond `-n`.
