# Architecture

How Resumate is built: the shared core, the LLM pipelines, the webapp API
and frontend, and the contracts that hold them together. For setup see
`README.md`; for agent rules and invariants see `AGENTS.md`; for page
fitting see `docs/PAGE_FITTING.md`; for UI behavior see `docs/UI.md`; for
known issues and to-dos see `docs/STATUS.md`.

## Goal and design decisions

Resumate tailors a resume (and optionally a cover letter) to a job posting
with an LLM while keeping the user's own template.

- **Placeholder-based editing.** Only placeholder values change; everything
  else in the template is read-only. The LLM sees the whole resume with each
  placeholder as a token.
- **Sensitive data stays local.** Sensitive placeholders (CLI:
  `sensitive_fields.json`) become tokens in the generated template and are
  filled in at render time. The ACC and the cover-letter voice guide are
  scanned and known sensitive values replaced with `[KEY]` markers before any
  LLM call (`backend/sensitive_scan.py`).
- **ACC (Additional Candidate Context).** Free text about the candidate, sent
  in full (not summarized) to the first resume call and the cover-letter call.
- **Rewrite controls.** `mod_deg` (5 levels) sets how far wording may move;
  `faux` allows plausible additions. `mod_deg_examples.py` anchors the levels
  with a rubric and examples (only the call's level +/- 1 is sent).
- **Formats.** `.docx` (docxtpl), `.tex.j2` (Jinja2 + pdflatex) and `.txt.j2`
  (Jinja2) through the `FileType` ABC (`file_type_base.py`:
  `get_resume_str()`, `post_llm_process(context, metadata) -> Path`). PDF
  input is a stub. TXT has no page-limit processing.
- **Multi-provider LLM** through `AI_API/api_scripts/api_gateway.py`.
- **Separation of duties.** Writing calls do the content work; page-fit
  calls only fit the measured page (`docs/PAGE_FITTING.md`).
- **ParseeResume sessions** (webapp, DOCX only). A session type chosen at
  upload: each tailor run also writes a ParseeResume, an ATS-autofill copy
  that mirrors the RecruiterResume by placeholder key name. See
  "ParseeResume sessions" below and `docs/PARSEE_RESUME.md`.

## Repo layout

```
backend/
  main.py                    CLI entry point
  pipeline.py                shared helpers: build_context, build_run_meta,
                             page_info_for, analyze_for, PAGE_LIMIT_HANDLERS,
                             CLI retry-wrapper selection
  constants.py               REMOVE_SENTINEL, TEMPLATE_MAP
  sensitive_scan.py          scrub_acc / redact ([KEY] markers)
  test_all_models.py         real pipeline across models x formats
  page_metrics.py, pdf_dump.py   layout debugging tools
  llm_integration/
    LLM_CALL.py              resume calls: CALL, RETRY, KEYWORD_REPAIR,
                             CALL_RETRY* (CLI wrappers), EFFORT, DEFAULT_MODEL
    COVER_LETTER_CALL.py     CL_CALL_TEMPLATE, CL_CALL_FREEFORM, CL_RETRY,
                             CL_REPAIR, voice-guide loading
    POSTING_CALL.py          job-posting declutter
    PARSEE_CALL.py           ParseeResume follow-up call (PARSEE_FILL)
    output_checks.py         typography fix, key-word coverage, CL strip list
    mod_deg_examples.py      mod_deg rubric + examples (brace-free)
    cover_letter_voice_default.md   generic voice guide
    AI_API/api_scripts/      api_gateway.py (MODELS, providers, ask/ask_json),
                             contracts.py (LLM_I, LLM_O, RETRY_O, MOD_DEG)
  parsers_and_generators/    file-type handlers, jinja2_render, tex_to_pdf,
                             escaping, page_count_docx, page_info,
                             visual_lines (MBP), page_fit_plan (edit
                             planning), resume_entries (removal policy),
                             brace_utils, docx_structure
  api/                       FastAPI webapp (below)
  sessions/                  per-session state (gitignored)
frontend/resumate-webapp/    Vue 3 + Pinia + Tailwind
scripts/                     knobs.py and focused regression checks
prototyping/                 experiments only
```

Gitignored personal data: `backend/sessions/`, `backend/documents/` (saved
cover letters), `backend/outputs/`,
`backend/templates/`, `backend/resources/` (ACC, personal voice guide),
`backend/fields*.json`, `backend/sensitive_fields.json`, `.env`.

## LLM gateway (`api_gateway.py`)

- `MODELS` maps a key to `{provider, model_id, tier[, thinking]}`. Tiers
  (`high` / `medium` / `light`) are relative price labels within a provider,
  shown in the webapp dropdowns as `key (tier)`. Current catalog: see the
  table in `README.md`.
- `canonical_model_key()` maps retired model keys to their replacements for
  saved preferences, output-based runs and explicit model selections. Only
  the current keys appear in `/models` and CLI help.
- Provider SDKs (`anthropic`, `openai`, `google.genai`) are imported inside
  handlers only; module-level imports tripled cold start.
- Claude: Messages API with JSON schema in `output_config.format`.
  `CLAUDE_MAX_TOKENS = 16_000` covers thinking plus text; a reply that hits
  `max_tokens` with no text is retried once at double the budget. Models
  flagged `thinking: "adaptive"` (Opus 5.5, Sonnet 5.5, Haiku 5.5) use the
  provider's default adaptive thinking and get the call's effort (`EFFORT`
  in `LLM_CALL.py`, with `CLAUDE_ADAPTIVE_EFFORT` as the fallback).
- OpenAI and xAI: Responses API with `store=False` and strict JSON schema.
  Kimi k2.6: Chat Completions. Gemini and DeepSeek: their own handlers.
  DeepSeek has no schema mode, so the schema goes in the prompt.
- `ask(model, prompt, system, effort)` / `ask_json(..., schema, ...)` are
  the only entry points. Effort is passed per call through a context
  variable, so handlers keep fixed signatures.
- Both go through `_call`, which reads two environment variables on every
  call: `RESUMATE_LLM_MODE` (`real`, `fake` or `replay:<trace.jsonl>`,
  answered by `llm_integration/sandbox_llm.py`) and
  `RESUMATE_ALLOWED_PROVIDERS` (real calls to any other provider raise;
  `/models` hides their models). It also records the call in the current
  run's trace. See `docs/TESTING.md`.

## Resume pipeline

```
posting -> declutter (retry model; cached per raw posting; raw on failure)
{full_resume, placeholders, mod_deg, faux, job_posting, redacted ACC, removal_policy}
  -> CALL: all content work, soft one-line page target
  -> {placeholders, key_words_identified, changes_summary}
  -> local guards (typography, removals) -> render -> page check
  -> over target: planned RETRY passes, verified by render, then undo
     unneeded edits (see docs/PAGE_FITTING.md)
  -> optional KEYWORD_REPAIR when an edit fits but dropped key words
```

- **Declutter** (`POSTING_CALL.py`): removes pay, benefits, EEO and
  accommodation text, privacy notices and application boilerplate, copying the
  rest verbatim, and extracts company and role. No ranking or key-word work.
  Skipped for short postings; a result under a minimum share of the raw text
  is rejected. The webapp reuses an earlier output's result for the same raw
  posting (`declutter_status: "cached"`). CLI: not yet.
- **First call** (`CALL`): the system prompt is built per call
  (`build_system_prompt`) from plain strings with `@@NAME@@` slots, plus the
  LaTeX addendum for `.tex` and a soft page-target paragraph for paged
  formats. The user prompt is the payload as JSON (`payload_json`). Output
  schema: every placeholder key, `key_words_identified` (8-20 posting terms,
  most important first) and `changes_summary`. `changes_made` is no longer
  produced; older outputs still carry it and the UI shows it as legacy text.
- **Page-fit edits** (`RETRY`): no ACC, no posting. They get the resume
  skeleton, the values they may edit, the rest as read-only context
  (`_role` / `_url` keys are never editable), target (role at company), the
  first call's summary, the key words to keep, the removal policy and the
  rendered layout analysis with an edit plan (`page_fit_plan.plan_fit`: the
  fewest, cheapest one-line edits for the measured overflow). They return
  `{key, value}` edits (keys from an enum of the planned keys) merged
  locally. The webapp runs up to 3 passes per run (plan, edit, render,
  verify), then undoes edits the page does not need.
- **Key-word repair** (`KEYWORD_REPAIR`): puts back key words an edit
  trimmed away; any edit longer than the current value is dropped; cannot
  delete; kept only if the re-render still fits.
- **Local checks** (`output_checks.py`): long dashes and emojis fixed unless
  the user's original value used them; key-word coverage reported
  (`keywords_missing`).
- **Models**: resume model for `CALL`; retry model for declutter, page-fit
  edits and key-word repair (defaults to the resume model).
- **Instructions**: Additional Instructions (saved on the session) and Final
  Instructions (this run only, appended last, wins on conflict) go to every
  resume call, retries included. Not to cover letters.

## Cover-letter pipeline (webapp)

- Inputs: the masked tailored resume (sensitive tokens as `[KEY]`), the
  posting the resume call saw (decluttered when available), target, the
  resume output's ACC and key words (context only), `faux`, and the letter's
  own `cl_instructions`. `mod_deg` does not apply.
- **Voice guide**: `backend/resources/cover_letter_voice.md` (personal,
  gitignored) or `backend/llm_integration/cover_letter_voice_default.md`
  (generic). Read on every call, redacted with both documents' sensitive
  values, appended last to the system prompt. `GET /cover-letter/voice-guide`
  tells the UI which one is in use.
- **Template mode** (uploaded docx/tex/txt with placeholders): the model
  writes placeholder values. A docx table whose contiguous data rows are all
  single tailor-placeholder cells is a **requirement table**
  (`table_actions.find_list_tables`): the model returns a free-length row list
  (`tables.T<i>`); the renderer fills the existing rows, clones the last row's
  formatting for extra rows, deletes surplus rows, or removes the table when
  the list is empty. Other docx tables keep the guarded table-action protocol
  (`add_row` / `delete_row` with a safety echo / `edit_cell`, never on
  placeholder cells), validated once and re-applied to every render of the run.
- **Freeform mode** (no upload): a plain-text letter with `[KEY]` markers for
  personal details, substituted locally. No pages, no retries.
- **Strip-list repair**: dollar amounts, percentages, headcounts, rankings,
  "exactly" framing and requisition numbers trigger one `CL_REPAIR` call
  (`checks` notes in the response).
- **Page-fit edits** (docx/tex only): up to two automatic `CL_RETRY` calls on
  the CL retry model, with the current letter, values, requirement rows and
  layout; they return edits plus replacement row lists. No ACC or posting.
- **Models**: CL model (default: the resume output's model) and CL retry
  model (default: the CL model).
- Effort: CL writing `high`; retries and repairs `low`.

## Webapp backend (`backend/api/`)

- `main.py`: app, routers under `/api`, static session artifacts,
  `GET /api/health`.
- `models.py`: Pydantic request/response models.
- `session_store.py`: all `session.json` and library I/O. Per-session
  re-entrant lock around load-modify-save (plus the lock of the saved cover
  letter it links to, see below); atomic writes (temp file + `os.replace`).
  CRUD takes `doc: "resume" | "cover_letter" | "parsee"`. Placeholder dict order is the
  UI list order.
- `runs.py`: background runs (below).
- `table_actions.py`: table state, action validation/application, and
  requirement-table detection/rendering.
- `reserved_placeholders.py`: reserved keys (e.g. `date_0`) forced sensitive
  and filled with today's date in the browser's timezone.
- `preview.py`: `render_preview_html`.

Routes (all under `/api`):

| Router | Routes |
|---|---|
| upload | `POST /upload` |
| placeholders | `POST /placeholder`; `PATCH /placeholder/{sid}/reorder`; `PATCH /placeholder/{sid}/{key}/resize`, `/rename`, `/type`, `/value`; `POST /placeholder/{sid}/{key}/reattach`; `DELETE /placeholder/{sid}/{key}`, `/{key}/detached` (all take `?doc=`) |
| replace_file | `POST /sessions/{sid}/replace-file`, `/replace-file/undo`; `DELETE /sessions/{sid}/replace-file/report` (all take `?doc=`) |
| tailor | `POST /generate-template`; `POST /tailor`, `POST /retry` (202 runs); `GET /models` |
| parsee | `POST /parsee/regenerate` (202 run), `POST /parsee/auto-place` (Parsee sessions) |
| cover_letter | `POST /cover-letter/upload`; `POST /sessions/{sid}/cover-letter/link`; `DELETE /cover-letter/{sid}`; `GET /cover-letter/voice-guide`; `POST /cover-letter/generate` (202 run) |
| documents | `GET /documents?kind=cover_letter`; `PATCH /documents/{id}/name`; `DELETE /documents/{id}` |
| sessions | `GET /sessions`, `GET /sessions/{sid}`; `PATCH /sessions/{sid}/name`, `/starred`, `/acc`, `/additional-instructions`, `/cl-instructions`, `/model-prefs`, `/auto-generate-cover-letter`; `DELETE /sessions/{sid}`, `/sessions/all` |
| output | `GET /output/{sid}/{oid}/preview`, `/download`, `/download/stage/{stage}`, `/download/stage/{stage}/tex`, `/parsee/preview`, `/parsee/download` |
| runs | `GET /runs/{rid}`; `POST /runs/{rid}/cancel`; `GET /sessions/{sid}/active-run` |

Session names: `name` is display-only (folders, paths, runs and URLs use
`session_id`) and unique across sessions, compared without case or extra
spaces (`session_store.session_name_key`). `POST /upload` takes an optional
`name` form field (default: the file name without its extension) and
`PATCH /sessions/{sid}/name` renames; both answer 409 for a taken name. The
check and the save that claims a name hold one cross-session lock
(`names_lock`), always taken before any per-session lock. Sessions saved
before names existed have `name: null`; `effective_name` gives them the
auto-name, so the API always returns a name and old duplicates are visible
without a migration.

Document fields added by "replace file" (resume root, `cover_letter` and `parsee`;
all default safely): `revision` (1), `detached_placeholders` ([]),
`last_replace` (null), `revision_history` ([]).

Session fields added by the rework (all default safely for old sessions):
`cl_instructions`, `model_prefs` (`{resume, resume_retry, cl, cl_retry}`,
`""` = default / same as init), `auto_generate_cover_letter` (UI preference),
placeholder `value` for sensitive values.
Resume outputs add `retry_model`, `keywords`, `posting_clean`,
`posting_company`, `posting_role`, `declutter_status`; cover-letter outputs
add `model`, `retry_model`, `voice_guide`, `checks`, `table_rows`.

Route style: anything touching disk or a subprocess is plain `def` (runs on
FastAPI's threadpool); only `/health` and `/models` are `async def`. An
`async def` route doing blocking work freezes every request.

Errors: LLM/provider failures become a failed run with `error_code` 502 and
`LLM call failed: ...` (`_llm_or_502`). A retry render failure is 500. A TeX
render failure after a successful first call is a partial success with
`render_error`, a red banner in the preview (with "Likely" brace culprits
from `brace_utils.format_brace_culprit_report`) and diffs still returned.

## Cover-letter library (saved, shareable letters)

An uploaded cover letter is saved in `backend/documents/<document_id>/`
(`document.json`: `document_id`, `kind`, `name`, timestamps, plus the same
fields an embedded cover letter has; `cl_original.*`; preview `cl_template.*`;
`revisions/`). The session links to it: `session.json` keeps only
`cover_letter: {document_id, outputs, stale}`, so generated letters stay per
session while the document (file, placeholders, sensitive values, versions)
is shared by every session that links it.

- **One view, two files.** `session_store._load` merges the linked document
  into `cover_letter` (plus `document_name`) and `_save` splits it back out
  (`SESSION_CL_KEYS` stay, everything else is written to the document when
  changed). Every route, run and the replace feature therefore work on
  `session["cover_letter"]` unchanged; file paths (`original_file_path`,
  `template_file_path`, `revision_dir`) point into the library folder.
- **Locks.** `session_lock(sid)` takes the session's lock and then the linked
  document's lock, so two sessions editing one letter never lose an update.
  Nothing takes a session lock while holding a document lock.
- **Embedded letters** (sessions from before the library, freeform-only
  slots) have no `document_id` and work exactly as before.
  `scripts/migrate_cover_letters.py` moves embedded letters into the library
  (dry run by default; byte-identical files become one saved letter using the
  newest mapping; backups under each session's `backup_pre_library/`;
  `--restore` undoes it).
- **Routes.** Upload saves a new document (named after the file, numbered if
  taken; names are unique among saved letters like session names) and links
  it. `.../cover-letter/link` uses a saved one. Linking or uploading replaces
  the session's previous letter and deletes the letters generated from it
  there; the previous document stays in the library. `DELETE
  /cover-letter/{sid}` unlinks (and deletes this session's generated letters).
  `DELETE /documents/{id}` is a 409 while any session links it. A document
  deleted outside the app turns the link into an empty slot on next load,
  keeping the session's generated letters.
- `CoverLetterInfo` adds `document_id`, `document_name` and
  `shared_session_count` (other sessions using the same letter).

## ParseeResume sessions (`api/parsee.py`, `PARSEE_CALL.py`)

Full design and decisions: `docs/PARSEE_RESUME.md`. In short:

- `POST /upload` with a second file (`parsee_file`) creates a session with
  `session_type: "parsee"`. Both files must be `.docx`. The RecruiterResume
  is the session root (doc kind `resume`); the ParseeResume is the embedded
  sub-document `parsee` (doc kind `parsee`, files `parsee_original.docx` /
  `parsee_template.docx`). Sessions without `session_type` are `standard`.
  No route converts an existing session.
- Mirroring is by key name only (`parsee.links`): a Parsee key that also
  exists in the RecruiterResume is a **mirror**; the rest are
  **Parsee-only**. Marking text in the ParseeResume that equals an unused
  Recruiter placeholder's text suggests that key (`_mirror_key`).
- `/tailor` runs `check_parsee` first (400 on a mirror whose type differs
  between files, Jinja hazards or a detached sensitive placeholder in the
  ParseeResume). The first `CALL` sees only the RecruiterResume.
- After the first call, `ParseeJob` takes the **first-pass** values for
  mirrored tailor keys (the removal sentinel included, so a first-pass
  removal is removed in the ParseeResume too; page-fit trims and manual-retry
  removals are not mirrored, so a trimmed bullet reads longer there, by
  decision: see `docs/PARSEE_RESUME.md`, "Why mirrors copy the first pass") and starts `PARSEE_FILL` on a
  helper thread for Parsee-only tailor keys while page fitting runs. That call
  gets the ParseeResume text with mirrored values filled in, sensitive spans
  as `[KEY]` markers and its own keys as tokens, the Recruiter values not
  mirrored, the first call's summary and key words, the decluttered posting
  and the scrubbed ACC. It returns only its own keys. It may also remove a
  Parsee-only key that is a standalone bullet in the ParseeResume template
  (`build_removal_policy`, as for the RecruiterResume); `guard_removals`
  then keeps at least one bullet per entry, with mirrored first-pass
  bullets counting as survivors. Mirrors are never removed by it. Sensitive
  values are filled in locally at render, as in the RecruiterResume.
- The ParseeResume has no page limit or page check. It is stored on the
  output record as `parsee` (`status`, `file_path`, `template_path`,
  `placeholders_snapshot`, `mirrored_keys`, `written_keys`, `removed_keys`, `fields`,
  `original_fields`, `summary`, `model`, `error`). A follow-up or render
  failure gives `status: "failed"`; the RecruiterResume output is committed
  anyway. `/retry` copies the entry unchanged.
- `POST /parsee/auto-place` deletes every ParseeResume placeholder
  (detached ones and the last replace summary too) and places a mirror of
  each RecruiterResume placeholder, same key and type, where its text is
  found (`parsee_autoplace.auto_place`: exact, then ignoring case and
  whitespace, then a fuzzy match within as many lines, kept at
  `parsee.autoplace` or above). Spans never overlap. It returns the placed
  keys and the ones not found; nothing else changes.
- `POST /parsee/regenerate` (run kind `parsee`) remakes the entry from the
  output's stored first-pass values and snapshots and commits it with
  `session_store.set_output_parsee`.

## Replacing a document's file (`routers/replace_file.py`)

`POST /sessions/{sid}/replace-file?doc=` takes an edited copy of the resume or
cover letter (same format; a format change is a 400) and keeps its
placeholders where it can. 409 while a run or another replace is in progress.

1. The new file is processed like an upload (`raw_text`, structure, hazards,
   hidden text) from a staging file, so a failure changes nothing.
2. `placeholder_rebase.rebase_placeholders` diffs the old and new `raw_text`
   (difflib, no autojunk) and maps each placeholder: **exact** (ends in
   unchanged text, same text; offsets shift), **edited** (ends in unchanged
   text, inner text changed but at least `REBASE_MIN_SIMILARITY` similar;
   a change that starts at the span's start or ends at its end belongs to the
   span), **relocated** (the old text occurs exactly once in the new text) or
   **detached**. Spans never gain or lose a line break; insertions at an edge
   stay outside; overlapping carried spans keep the better-anchored one. A
   sensitive `value` that was an unedited copy follows the new text.
3. Resume outputs without a template snapshot (made before runs) get one:
   the pre-replace template is written to the archive folder and recorded as
   their `template_path` / `placeholders_snapshot`, so retries and cover
   letters from them behave as before.
4. The previous file and the document's `DOC_STATE_KEYS` are archived in
   `revisions/<doc>/r<n>/` (`original.*`, `state.json`), then the new file
   replaces `original.*` (resume `.tex`: preview PDF rebuilt) and the document
   gets the carried placeholders, `detached_placeholders` (each with its old
   `position` and the key it followed, `after`), `revision` n+1, a
   `revision_history` entry and `last_replace` (the report: counts and
   per-key status with old/new text). `docx_structure` becomes `"v2"`.

For a saved cover letter the archive lives in the library folder and a
replace or undo from any linked session applies to all of them (one replace
at a time per document).

`/replace-file/undo` restores `r<n-1>` (file and state); the archive stays.
`DELETE /replace-file/report` clears `last_replace`. `POST
/placeholder/{sid}/{key}/reattach` gives a detached placeholder a new span
(same checks as creating one) and reinserts it after `after`; `DELETE
/placeholder/{sid}/{key}/detached` drops it. Detached keys stay reserved for
create and rename. **While a sensitive placeholder is detached, `/tailor`,
`/generate-template` (resume) and `/cover-letter/generate` (either document)
answer 400** (`reject_if_detached_sensitive`): its text may have changed and
`_verify_no_sensitive_leak` only knows the old text.

## Background runs (`backend/api/runs.py`)

`/tailor`, `/retry` and `/cover-letter/generate` return 202 `{run_id}`; the
UI polls `GET /runs/{id}`.

- **Start**: validate fast (4xx immediately), load the session (that dict is
  the snapshot), `start_snapshot_run`: `ensure_idle` -> new `run_id` ->
  `prepare(workdir)` (template snapshot into `sessions/<id>/runs/<run_id>/`)
  -> daemon thread. Request fields are captured at the click.
- **Limits**: one active run per session (409); `MAX_LIVE_RUNS` threads in
  total (429).
- **Lifecycle**: `running` -> `committing` -> `succeeded` | `failed`, or
  `running` -> `cancelled`.
- **Checkpoints**: `ctx.checkpoint("stage")` between slow steps; its label is
  what the UI shows. Pass `llm=True` right before an LLM call so a cancelled
  run can report ignored replies.
- **Commit gate**: `ctx.commit(persist)` is the only session write; it
  raises `RunCancelled` if cancelled. Outputs live in the run folder.
- **Cancel**: frees the session at once; the thread exits at its next
  checkpoint and its folder is deleted. `RunCancelled` is a `BaseException`,
  so `except Exception` never swallows it. Threads are never killed.
- **Trace**: `_worker` opens `<sessions>/<sid>/traces/<run_id>.jsonl`
  (`backend/run_trace.py`, a context variable, copied into the ParseeResume
  helper thread). The gateway writes one line per LLM call (stage, model,
  mode, prompt and reply as sent); `_page_fit_edit` writes the plan, page
  counts, undo trials and key-word repair. It is kept when a run fails or is
  cancelled. Read with `scripts/trace.py`.
- Output records carry `run_id`, `run_dir`, `template_path`,
  `placeholders_snapshot`; retries and cover letters use those, not the live
  session. Run state is in memory: an API restart (including `--reload`)
  loses in-flight runs and the UI reports the run as lost.

## Output diffs

Per-placeholder +/- hunks (`FieldDiff {key, old, new, change_type}`) for each
stage of `original -> initial -> auto_retry -> manual_retry(s)`
(`StageDiff {stage, label, stage_index, vs_original, vs_previous,
previous_label}`). Outputs store `base_fields` and the cumulative `stages`
list; `/retry` extends the previous output's chain. Diffs are returned on
`render_error` paths too. Cover letters use the same machinery (template
mode; requirement-table cells diff under their original cell keys, extra rows
as `T<i>_row<n>_col<m>`); freeform letters have no diffs. Helpers:
`_diff_fields`, `_build_stage_diffs` in `routers/tailor.py`.

## Webapp frontend (`frontend/resumate-webapp/src/`)

- `api/client.ts`: typed fetch client; `waitForApi()` polls `/api/health`
  (up to 120 s) before the first loads.
- `stores/session.ts`: session, placeholders, two-document `activeDoc`;
  `bootstrap()` (health, models, sessions, voice-guide status). Sensitive
  value edits are saved (ordered, awaited before runs, navigation and
  placeholder changes).
- `stores/pipeline.ts`: settings, the four model pickers (saved per session),
  instruction boxes with debounced saving, `activeRun` start/poll/cancel,
  latest outputs.
- `components/`: `TopBar`, `SessionPanel`, `CoverLetterPanel`,
  `PlaceholderList`, `JobPostingPanel`, `DocumentViewer`, `OutputPanel`,
  `FlashToast`. Behavior: `docs/UI.md`.
- Output state is in memory: opening a saved session does not restore its
  earlier outputs (files stay on disk).

## Offset-mapping contract (read before touching highlighting)

All formats render the same DOM: one
`<div data-element-id data-offset class="resume-element ...">` per element,
inner text through one escaper (`\t` -> `<span class="docx-tab">`, `\n` ->
`<br>`). Docx adds cosmetic classes only. Placeholders store
`start_offset` / `end_offset` into `raw_text`, and
`selected_text = raw_text[start:end]` is the source of truth. The frontend's
`charOffsetInElement` walks text nodes (`<br>` = 1 char) and
`buildHighlightedContent` mirrors the backend escaper. Never inject DOM
children into highlight spans in offset-sensitive UI.

Docx tables (`docx_structure: "v2"`) walk body paragraphs and table cells in
document order (`iter_document_paragraphs`); older sessions use body
paragraphs only. Header, footer and text-box text is never shown, marked or
sent to the LLM (`hidden_text_parts`). Hyperlinked runs are flattened so
offsets line up and links survive templating. `_verify_no_sensitive_leak`
aborts when sensitive text survives in the generated template.

## Template delimiters

`.tex.j2` uses `((( key )))` for variables, `{%% %%}` for blocks and
`{## ##}` for comments, because Jinja's defaults clash with LaTeX braces,
`{#1}` macro parameters and `{%`. Docx and `.txt.j2` use the standard
`{{ }}`, `{% %}`, `{# #}`. Six files must agree (knob `delimiters`). The
webapp replaces a marked `.tex` span with `((( key )))` exactly. Uploaded
documents that already contain delimiter sequences are flagged as Jinja
hazards and generation is blocked.

Braces inside LLM-written `.tex` values can still unbalance the document; see
`docs/STATUS.md` (known issue 1).

## Encoding

Open JSON and text with `encoding="utf-8"`; the Windows default cp1252 breaks
on curly quotes and dashes. Binary formats (docx, PDF) stay binary.

## Backward compatibility

- No `session_type` -> `standard` and no `parsee` document.
- No `cover_letter` -> null; no `docx_structure: "v2"` -> body-paragraph
  offsets (re-upload for tables); missing hazard fields are backfilled on load.
- Outputs without `template_path` / `placeholders_snapshot` (pre-runs) fall
  back to the session template and live placeholders.
- Outputs without `keywords` / `posting_clean` (pre-rework) retry with an
  empty key-word list and no target line.
