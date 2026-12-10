# AGENTS.md

Guide for AI coding agents (Claude Code, Cursor, Codex, ...) working on
Resumate. Read this first; it points to everything else.

## What this is

Resumate tailors a resume (and optionally a cover letter) to a job posting
with an LLM **while keeping the user's own template**. The user marks spans of
their `.docx`, `.tex` or `.txt` file as placeholders. The LLM rewrites only
**tailor** placeholders. **Sensitive** placeholders (name, contact details) are
never sent to the LLM; they are filled in locally at render time.

There are two front ends over one shared Python core:
- **CLI**: `backend/main.py`, driven by `backend/fields.json` +
  `backend/sensitive_fields.json` and master templates in `backend/templates/`.
- **Webapp**: FastAPI (`backend/api/`, port 8000) + Vue 3 / Pinia / Tailwind
  (`frontend/resumate-webapp/`, port 5173). Users highlight text to create
  placeholders; sessions are saved under `backend/sessions/`.

## Changing a setting? Look it up, don't search

Common settings ("knobs") are tagged in code and indexed. Before grepping:

```bash
python scripts/knobs.py <word>        # e.g. model, pages, timeout, color, retry
python scripts/knobs.py <knob.id>     # exact location, current value, every copy to keep in sync
```

Example: `python scripts/knobs.py model.default` prints the one line to edit
in `backend/llm_integration/LLM_CALL.py` plus the README and rule files that
quote the value.

- `docs/KNOBS.md`: every knob, what it controls, its mirrors, what to verify.
- `docs/RECIPES.md`: multi-file changes (add a model or provider, add a
  request field end to end, add an LLM output field, add a reserved key, add
  a CLI flag, endpoint or document format).
- After changing or adding a knob: `python scripts/knobs.py --check`. It fails
  when code tags, `docs/KNOBS.md` and file paths in these docs drift apart.

The script uses only the standard library, so it runs even when the project
venv is missing.

## Repo map

```
backend/
  main.py                  CLI entry point (argparse, page-limit retry loop)
  pipeline.py              shared CLI + webapp helpers (context, page info, retry picker)
  constants.py             REMOVE_SENTINEL, TEMPLATE_MAP
  run_trace.py             per-run JSONL trace (LLM calls + page-fit events)
  llm_integration/
    LLM_CALL.py            resume prompts + schemas: CALL (first call), RETRY
                           (page-fit edits), KEYWORD_REPAIR; DEFAULT_MODEL, EFFORT
    COVER_LETTER_CALL.py   cover-letter prompts + calls (voice guide, retry, repair)
    POSTING_CALL.py        job-posting declutter call
    PARSEE_CALL.py         ParseeResume follow-up call (PARSEE_FILL)
    output_checks.py       local checks: typography, key-word coverage, CL strip list
    cover_letter_voice_default.md  generic voice guide (personal one:
                           backend/resources/cover_letter_voice.md, gitignored)
    mod_deg_examples.py    mod_deg rubric + examples (must stay brace-free)
    sandbox_llm.py         offline LLM: fake + replay modes, call-stage names
    AI_API/api_scripts/
      api_gateway.py       MODELS registry, provider handlers, ask / ask_json
                           (both go through _call: mode, allowlist, trace)
      contracts.py         LLM_I / LLM_O / MOD_DEG
  parsers_and_generators/  per-format handlers (docx, tex, txt), escaping,
                           Jinja render, pdflatex, page counting, MBP analysis;
                           docx_structure.py = the docx body + tables walk
                           (viewer offsets, template tokens, LLM text)
                           resume_entries.py = template-derived bullet groups
                           and removal guards shared by CLI + webapp
                           page_fit_plan.py = fewest, cheapest one-line
                           edits for a measured page overflow
                           placeholder_rebase.py = carry placeholders over
                           to an edited copy of the file (raw_text diff)
  api/
    main.py                FastAPI app, CORS, /api/health, static sessions
    models.py              Pydantic request/response models
    session_store.py       all session.json reads/writes (per-session lock,
                           atomic writes)
    runs.py                background runs: registry, checkpoints, commit
                           gate, cancel (tailor, retry, cover letter)
    routers/               upload, placeholders, tailor (+ /retry, /models),
                           sessions, output, cover_letter (+ link), runs
                           (status/cancel), replace_file (replace a
                           document's file, undo), documents (saved cover
                           letters: list, rename, delete), parsee
                           (regenerate a ParseeResume)
    table_actions.py       docx table add/delete/edit for cover letters
    parsee.py              ParseeResume sessions: mirror links, checks,
                           ParseeJob (first-pass mirror + follow-up + render)
    parsee_autoplace.py    approximate mirror placement (Auto-place mirrors)
    reserved_placeholders.py, preview.py
frontend/resumate-webapp/src/
  api/client.ts            typed fetch client, waitForApi()
  stores/session.ts        session + placeholders + active document
  stores/pipeline.ts       model/settings, activeRun: start/poll/cancel of
                           tailor/retry/cover-letter runs
  components/              TopBar, SessionPanel, CoverLetterPanel, PlaceholderList,
                           JobPostingPanel, DocumentViewer, OutputPanel, FlashToast
docs/                      KNOBS.md, RECIPES.md (this system), TESTING.md
fixtures/                  made-up resumes, letter, posting, ACC + seed.json
scripts/knobs.py           knob lookup + drift check
scripts/check_all.py       every check in one command (see below)
scripts/sandbox.py         sandbox webapp on throwaway data, fake/DeepSeek LLM
scripts/trace.py           read / scan run traces
scripts/render_pages.py    render a document to PNG pages
prototyping/               experiments only; product code lives in backend/
```

## Running and verifying

**Verify your work before calling it done; `docs/TESTING.md` is the guide.**

```bash
python scripts/check_all.py                    # all offline checks + sandbox e2e (~2 min)
python scripts/sandbox.py seed                 # made-up sessions in sandbox/data
python scripts/sandbox.py tailor DOCX          # a whole run, fake LLM, prints the trace path
python scripts/trace.py latest                 # what every LLM call and page-fit pass did
python scripts/render_pages.py <file>          # look at the rendered pages
```

Any python can start these; they re-run themselves with the project venv
(`.resumate-python` holds its path on this machine). For the UI, start the
`sandbox-api` and `sandbox-ui` preview configurations (`.claude/launch.json`).

**Owner's rules for agents (2026-12-10):** real LLM calls go to DeepSeek
only (`--llm deepseek`, `check_all.py --live`); the sandbox enforces it.
Real sessions in `backend/sessions/` may be opened to reproduce a bug: copy
one into the sandbox with `sandbox.py import-session <id>` rather than
running on it, and never commit or paste its contents.

Prerequisites: Python 3.11+, Node 18+, LibreOffice on PATH (docx page
counts), pdflatex (tex to PDF). API keys go in
`backend/llm_integration/AI_API/.env`.

```bash
pip install -r requirements.txt     # inside the project venv
npm install && npm install --prefix frontend/resumate-webapp
npm run dev                         # API :8000 + UI :5173 together
python -m backend.main -h           # CLI help; `examples` prints usage examples
```

- `npm run dev` runs whichever `uvicorn` is on PATH, so **activate the project
  venv first**. The Microsoft Store `python` on PATH has none of the
  dependencies.
- There are **focused regression scripts, not a comprehensive test suite**;
  `scripts/check_all.py` runs all of them. Checks that need no venv or API key:
  - `python -m py_compile <files>` for Python.
  - `npx vue-tsc -b` inside `frontend/resumate-webapp` for the frontend.
  - `python scripts/knobs.py --check` for knob and doc drift.
  - `node --test scripts/check_frontend_persistence.cjs` checks frontend
    persistence with the installed frontend dependencies (Node 22+ for the
    test runner; the app's Node 18+ requirement is unchanged).
- Checks that need the venv (and keys for LLM calls):
  - `python scripts/pipeline_smoke.py` runs the synthetic pipeline with a fake
    LLM by default. Optional `--live` makes at most eight real provider calls
    (DeepSeek by default) and needs API keys. It uses temporary fixtures, not
    personal documents.
  - `python scripts/check_visual_line_targets.py`,
    `python scripts/check_resume_entries.py`, and
    `python scripts/check_page_fit_policy.py` exercise observed line targets,
    structural removal guards, edit planning, the verify loop and undo step.
  - `python scripts/check_session_names.py` checks unique session names
    (upload, rename, legacy duplicates, list order) in a temporary folder.
  - `python scripts/check_replace_file.py` checks replace file / undo /
    re-attach / discard, the detached-sensitive block and frozen outputs in
    a temporary folder. `python scripts/check_placeholder_rebase.py` (no
    venv needed) checks the carry-over rules; `--sessions OLD NEW [doc]`
    prints counts for two local sessions.
  - `python scripts/check_parsee_session.py` checks ParseeResume sessions
    (two-file upload, mirror keys, type-mismatch block, first-pass mirroring,
    follow-up call payload, Parsee-only bullet removal guards, retry
    carry-over, failure and Regenerate, auto-place) with a
    fake LLM in a temporary folder.
  - `python scripts/check_cover_letter_library.py` checks saved cover letters
    (sharing, per-session generated letters, names, delete rules, embedded
    letters, concurrent edits, migration) in a temporary folder.
    `python scripts/migrate_cover_letters.py` (dry run; `--apply`,
    `--restore`) moves embedded letters into the library.
  - `python -m backend.main ... -o stream` prints the raw LLM reply without
    writing files.
  - `python -m backend.main -n -f tex` renders without calling the LLM.
  - `python -m backend.test_all_models --models <key> --formats tex` runs the
    real pipeline per model.
  - `python -m backend.page_metrics --render tex` dumps layout metrics.

See [the pipeline rework validation report](docs/llm-pipeline-rework-validation.md)
for recorded results and coverage limits.

## Invariants (don't break these)

- **Sensitive data never reaches an LLM.** Sensitive placeholders are swapped
  for tokens in the generated template; `_verify_no_sensitive_leak` in
  `backend/api/routers/tailor.py` aborts if their text survives. Cover letters
  see sensitive values only as `[KEY]` markers. The ACC is free text, so
  `scrub_acc` (`backend/sensitive_scan.py`) redacts any sensitive value in it
  to the same `[KEY]` markers before every LLM call that carries it.
  The cover-letter voice guide is redacted the same way, using known sensitive
  values from both the resume and cover letter before the guide is sent.
  After a file replace, a detached sensitive placeholder blocks `/tailor`,
  `/generate-template` and `/cover-letter/generate` until it is re-attached
  or discarded (`reject_if_detached_sensitive`).
  For `.docx`, the text sent to the LLM is `visible_text()` (body + table
  cells, the same walk as the viewer), never `docx2txt`: header, footer and
  text-box text can't be seen or marked, so it is never sent. It stays in the
  file and is rendered locally; the viewer shows a note when it exists
  (`hidden_text_parts`).
  In a ParseeResume session the first call sees only the RecruiterResume;
  `PARSEE_FILL` sees the ParseeResume with sensitive spans as `[KEY]`
  markers (plus `redact` backstops and a scrubbed ACC), and sensitive values
  (mirrored or its own) are filled in locally at render. Mirrors copy the
  RecruiterResume's first-pass values, never page-fit or retry values (by
  decision: the ParseeResume keeps the fuller text). `PARSEE_FILL` may
  remove only Parsee-only standalone bullets (`build_removal_policy` on the
  ParseeResume template, then `guard_removals`: one bullet per entry);
  mirrors are never edited or removed by it.
- **Offset contract.** Every format renders one
  `<div data-element-id data-offset class="resume-element">` per element.
  Placeholder offsets index into `raw_text`. Read the contract in
  `docs/ARCHITECTURE.md` before touching upload processing,
  highlighting or template generation.
- **Template delimiters.** `.tex.j2` uses `((( )))`, `{%% %%}`, `{## ##}`;
  docx and txt use `{{ }}`. Six files must agree (knob `delimiters`).
- **UTF-8 everywhere.** Open JSON and text with `encoding="utf-8"` (the Windows
  default cp1252 breaks on curly quotes). Binary formats stay binary.
- **Lazy provider SDKs.** `anthropic`, `openai` and `google.genai` are imported
  inside handler functions only; module-level imports triple cold start.
- **Separation of duties.** The first tailoring call does all content work
  (ACC without summarization, decluttered posting in the webapp, soft one-line
  page target) and returns `key_words_identified` + `changes_summary` alongside
  the placeholder values. No new call produces `changes_made`; legacy API
  fields remain for older outputs. The webapp does not pre-render before this
  call. Page-fit retries get no ACC and no posting. Resume retries receive
  the skeleton, current values, measured layout, target, key words and content
  brief; they return edits with `_role`/`_url` keys locked. CL retries receive
  the current letter/template, values, requirement-table rows, target and
  layout, and return edits plus replacement row lists. Each pair has its own
  model (`retry_model`, cover letter `model` / `retry_model`); declutter and
  resume keyword repair run on the resume retry model. The resume's
  Additional / Final Instructions are not sent to cover letters
  (`cl_instructions` is). CLI parity is deferred: legacy retry wrappers,
  one model, informational pre-render, no declutter or keyword-repair loop.
- **Conservative resume page fitting.** Prioritize one- or two-word tails in
  both bullets and paragraphs. Estimate n-to-n-1 line targets from each
  element's observed text; all width tiers may shorten. Measurements are
  heuristic, not minimum-deletion quotas or a reason to add a one-line margin.
  `resume_entries.py` provides `RemovalPolicy`, `build_removal_policy` and
  `guard_removals`: use actual template structure and entry groups, counting
  fixed bullets too; partial-token bullets cannot count as fixed survivors.
  Unknown/partial structures, nested DOCX tables and TXT cannot delete. The
  initial `CALL` guards blanks, illegal sentinels and empty entries.
  `page_fit_plan.plan_fit` picks the fewest, cheapest one-line edits for the
  measured overflow; `RETRY` may edit only planned keys (schema enum). The
  webapp runs up to 3 passes per run (plan, edit, render, verify), then undoes
  edits one at a time and keeps each undo that still fits. The automatic run
  in `/tailor` cannot delete; a manual retry may remove at most one safe
  standalone bullet, in its first pass, only while over target, retaining at
  least one substantive bullet in each entry (the prompt prefers two for
  recent/relevant entries). Missing prior page counts are remeasured; if
  still unavailable, no deletion is authorized. Already-removed keys are
  excluded from retry/repair edits. Keyword repair cannot delete. CLI shares
  the policy, plan and prompts, but not the verify loop or undo step.
- **Prompt string rules.** Prompts are plain strings; slots are `@@NAME@@`
  markers filled with `.replace()`, so braces need no doubling.
  `mod_deg_examples.py` must contain no braces at all. Prompts forbid em/en
  dashes and emojis, and `output_checks.fix_typography` fixes slips locally.
  The user prompt is the payload as real JSON (`payload_json` in
  `LLM_CALL.py`, enums by value, non-ASCII kept), never `str(payload)`.
- **Strict JSON schemas.** Output schemas list every property in `required`
  with `additionalProperties: false`. Adding a field means updating schema,
  prompt and contract together (`docs/RECIPES.md`).
- **Errors.** LLM/provider failures become a failed run with
  `error_code` 502 and `LLM call failed: ...` (raise `HTTPException` inside a
  pipeline; `runs.py` records its code and detail). A tex render failure after
  the first successful LLM call is a partial success with `render_error` set,
  not a failure.
- **Sessions.** Persist only through `backend/api/session_store.py`.
  Placeholder dict order is meaningful (it is the list order in the UI). New
  session fields need defaults so old sessions still load. A linked cover
  letter lives in the library (backend/documents, created on first use);
  `_load`/`_save` merge
  and split it, so always read and write `session["cover_letter"]` through
  the store and take locks with `session_lock` (it also locks the linked
  document). Only `document_id`, `outputs` and `stale` belong in the session.
- **Runs.** `/tailor`, `/retry` and `/cover-letter/generate` return 202
  `{run_id}` at once; the work runs on a background thread
  (`backend/api/runs.py`) and the UI polls `GET /runs/{id}`. One active run
  per session (409 otherwise). A run works only from a snapshot taken at the
  click (its own template copy in `sessions/<id>/runs/<run_id>/`, which also
  holds its outputs) and writes to the session only inside `ctx.commit(...)`.
  Call `ctx.checkpoint(stage)` between slow steps so Cancel can stop it there
  (pass `llm=True` on the one right before an LLM call, so a cancelled run can
  report the reply it threw away as `ignored_replies`); `RunCancelled` is a
  `BaseException` so `except Exception` never swallows it.
  Cancel (`POST /runs/{id}/cancel`) frees the session at once; the cancelled
  thread exits at its next checkpoint and its folder is deleted.

## Traps

- `backend/llm_integration/AI_API/api_scripts/claude.py`, `openai_models.py`,
  `gemini.py`, `deepseek.py`, `xai.py` are old standalone scripts with their
  own `MODELS` dicts. Nothing imports them. The real registry is `MODELS` in
  `api_gateway.py`.
- `CALL_RETRY*` still expose the CLI's payload-shaped interface through
  `_retry_from_payload` to `RETRY`; `backend/pipeline.py` picks the right
  wrapper per format. The webapp calls `RETRY` directly.
- Routes that touch disk or run subprocesses are plain `def` (FastAPI runs
  them on a worker thread). An `async def` route that does blocking work
  freezes every other request, which is why edits used to hang during a
  tailor. Keep new disk/LLM routes `def`, and keep LLM work in runs.
- Call providers only through `ask` / `ask_json` in `api_gateway.py`: both
  go through `_call`, which applies `RESUMATE_LLM_MODE` (fake / replay),
  the `RESUMATE_ALLOWED_PROVIDERS` allowlist and the run trace. A new call
  type also needs a stage name in `sandbox_llm.classify` and a fake reply in
  `sandbox_llm._fake` (otherwise the fake falls back to a generic filler).
- Run traces record prompts as sent. Never record anything a provider would
  not get (no raw sensitive values) with `run_trace.event`.
- Run state is in memory: restarting the API (including `--reload` on a
  backend save) drops in-flight runs, and the UI reports the run as lost.
- Gitignored personal data: `backend/sessions/`, backend/documents (saved
  cover letters), `backend/outputs/`,
  `backend/templates/`, `backend/resources/`, `backend/fields*.json`,
  `backend/sensitive_fields.json`, `.env`. The untracked `me/` folder also
  holds a real resume. Never commit these or paste their contents anywhere.
- Opening a saved session does not restore its previous outputs in the UI;
  they exist on disk only (open to-do).
- Known open issue: a tex placeholder whose selection includes a structural
  `}` can render or fail depending on whether the model keeps the brace. By
  decision the user re-selects; don't add auto-repair unasked.

## Deeper docs

Design notes live in `docs/` (tracked in git):

| File | Read when touching |
|---|---|
| `docs/ARCHITECTURE.md` | anything; goals, LLM pipelines, API routes, sessions, runs, diffs, offset contract, delimiters |
| `docs/PAGE_FITTING.md` | `--pages`, page-fit retries, removal policy, REMOVE_BULLETPOINT, MBP layout analysis |
| `docs/UI.md` | webapp panels, highlight/resize/rename UX, run buttons, Output panel |
| `docs/PARSEE_RESUME.md` | ParseeResume sessions: two templates, mirroring by key name, the follow-up call |
| `docs/STATUS.md` | known issues, decisions, to-dos, CLI flags |
| `docs/TESTING.md` | checking a change: check_all, sandbox, fake/replay LLM, traces, rendered pages |
| `docs/KNOBS.md`, `docs/RECIPES.md` | settings and multi-file changes |
| `docs/llm-pipeline-rework-validation.md` | what the pipeline rework was verified with |

`.cursor/` (Cursor rules and feature plans) is excluded from git, so it exists
only on the owner's machine. Treat `docs/` as the source of truth; if you use
Cursor, keep the matching `.cursor/rules/*.mdc` file in step.

**Keep docs current:** when behavior changes, update the matching `docs/`
file and `README.md` in the same change, and keep `docs/KNOBS.md` in step with
the `KNOB` tags.
