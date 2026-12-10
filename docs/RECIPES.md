# Recipes: changes that span several files

Single-value settings are in `docs/KNOBS.md` (run `python scripts/knobs.py`).
This file covers changes that touch a chain of files. Each recipe lists the
files in the order data flows through them.

Every recipe ends the same way:
1. `python -m py_compile <changed .py files>` (no venv needed).
2. `npx vue-tsc -b` inside `frontend/resumate-webapp` if any frontend file changed.
3. `python scripts/knobs.py --check`.
   (`python scripts/check_all.py` runs 1-3 and every other check; for a
   pipeline change also run it through the sandbox, `docs/TESTING.md`.)
4. Update the tracked doc that describes the area (see the docs map in
   `AGENTS.md`): `docs/ARCHITECTURE.md`, `docs/PAGE_FITTING.md`,
   `docs/UI.md` or `docs/STATUS.md`. If you use Cursor, refresh the matching
   local `.cursor/rules/*.mdc` file too (that folder is not in git).

## Pipeline contracts to preserve

The first calls write content; retries only fit existing content to the page
target. Do not pass the original ACC or posting back into a page-fit call.
Payloads use `payload_json`, and prompt slots use `@@NAME@@` + `.replace()`.

| Call | LLM reply | Orchestration |
|---|---|---|
| Resume `CALL` | Full `placeholders`, `key_words_identified`, `changes_summary` | `LLM_O` + `build_response_schema`; webapp sends decluttered posting, unsummarized/redacted ACC and a soft page target, with no pre-render |
| Resume `RETRY` | `edits: [{key, value}]`, `changes_summary` | `build_retry_schema` restricts keys; local merge/guards return the full map as `RETRY_O`. Gets skeleton, current values, layout, target, content brief, key words and template-derived removal eligibility |
| Resume `KEYWORD_REPAIR` | Same edit schema | Only terms lost by a page-fit edit that now fits; longer or deletion edits are discarded and the rendered repair must still fit |
| `DECLUTTER` | `company`, `role`, `posting` | `POSTING_CALL.py`; delete boilerplate only. Webapp caches through earlier session outputs for the exact raw posting; failure falls back to raw |
| `CL_CALL_TEMPLATE` | Applicable `placeholders`, `tables`, `actions`, plus `changes_summary` | `build_template_schema`; requirement tables use variable-length row lists rather than fixed cell placeholders |
| `CL_CALL_FREEFORM` | `cover_letter_text`, `changes_summary` | `FREEFORM_SCHEMA`; TXT, no page-fit loop |
| `CL_RETRY` | `edits`, applicable `tables`, `changes_summary` | CL `build_retry_schema`; locally merges edits and replaces row lists. Gets current letter/template, values, rows, target and layout |
| `CL_REPAIR` | `edits`, `changes_summary` | Inline strict schema limited to flagged values; one optional repair after the initial letter, using the redacted voice guide |

Resume retries and keyword repair exclude keys containing `_role` or `_url`
both from the schema and when merging. Local typography checks run in the LLM
layer. The webapp's `_page_fit_edit` orchestrates resume retry, render, keyword
repair and page-count acceptance; a repair is folded into that retry's stage.
CL strip-list repair is likewise folded into the initial stage, with notes in
`checks`. Diff snapshots represent accepted values, including local fixes.

Resume deletion eligibility comes from `RemovalPolicy` and
`build_removal_policy` in `parsers_and_generators/resume_entries.py`. Known
DOCX list/literal-bullet structures and TeX `\resumeItem` scopes identify
whole-bullet keys and entry groups. Fixed substantive bullets count toward
each group's retained minimum. Unknown structure, partial selections and TXT
authorize no deletion. Nested DOCX table bullets are also ineligible because
the renderer does not delete them. Partial-token bullets do not count as fixed
survivors: an older output may already have removed their entire paragraph.
`guard_removals` rejects blank/unsafe removals and
orphaned entries in the initial `CALL` too; it is not just a prompt rule.

The first resume retry must shorten only. A later retry, while still over
target, may newly delete at most one eligible bullet and must retain at
least one substantive bullet in each entry. Prefer two for recent/relevant
entries in the prompt. Keyword repair cannot delete. In the webapp,
`_page_fit_edit` offers deletion only in the first pass of a manual retry,
and once the page fits it undoes edits one at a time (deletions and the
biggest cuts first), keeping each undo whose render still fits. Preserve
the accepted values/artifact together in snapshots and diffs.

Already-removed sentinel keys stay out of the `RETRY` and `KEYWORD_REPAIR`
editable sets. A missing previous page count is remeasured; preserve `None`
when measurement remains unavailable, rather than inventing overflow that
would authorize deletion.

For layout changes, use `visual_lines.py`'s observed n-to-n-1 estimates and
short-tail ranking for both bullets and paragraphs. All tiers remain
shortening candidates. Do not turn last-page line counts into mandatory
deletions, assume an estimate guarantees a saved line, or add an extra-line
margin. Fuzzy PDF matching never replaces template-derived removal policy.

Four choices are saved in `model_prefs`: `resume`, `resume_retry`, `cl`,
`cl_retry`. An empty retry choice inherits its writing model; an empty CL
choice inherits the source resume output's model. Resume declutter and
keyword repair use the resume retry model. CL strip-list repair uses the CL
writing model. `EFFORT` in `LLM_CALL.py` controls call-specific thinking for
adaptive Claude models; the gateway's context-local override keeps concurrent
calls separate, and other providers currently ignore it.

The CLI uses `CALL_RETRY*` -> `_retry_from_payload` -> `RETRY` compatibility
wrappers. It retains an informational pre-render and one model; no baseline
budgets reach the first call. It shares the structural removal guards and
conservative retry prompts, but restoration after a fitting deletion remains
webapp-only. A separate CLI retry-model flag, declutter and keyword
orchestration are deferred, so a webapp change does not imply CLI parity.

## Add or retire a model

1. `backend/llm_integration/AI_API/api_scripts/api_gateway.py`: add an entry
   to `MODELS` (knob `model.catalog`): `provider`, the provider's exact
   `model_id`, `tier`. For a Claude model with adaptive thinking on by
   default, add `"thinking": "adaptive"`.
2. Same file: add its price row to the comment block above `MODELS`.
3. `README.md` models table.
4. Retiring the current default? Change `model.default` first. `LLM_CALL.py`
   raises at import if the default is missing from `MODELS`.
5. Nothing else: the dropdown, `/models`, CLI help and `test_all_models.py`
   all read `MODELS`.
6. Verify with a real call (needs venv + key):
   `python -m backend.test_all_models --models <key> --formats tex`.

Do not touch `api_scripts/claude.py`, `openai_models.py`, `gemini.py`,
`deepseek.py` or `xai.py`. They are unused standalone scripts.

## Add an LLM provider

1. `api_gateway.py`: write `_<name>_ask(model_id, prompt, system) -> str` and
   `_<name>_ask_json(model_id, prompt, schema, system) -> dict`. Import the SDK
   **inside** the functions. OpenAI-compatible APIs can reuse
   `_make_responses_text/_json` (Responses API) or `_make_openai_text/_json`
   (Chat Completions) with an env var name and base URL.
2. Same file: register it in `_PROVIDERS` (knob `llm.providers`), then add
   models with `"provider": "<name>"`.
3. Strict JSON schemas are required by the callers (`additionalProperties:
   false`, every property in `required`). If the provider can't enforce a
   schema, follow the DeepSeek pattern: schema in the prompt, parse, retry.
4. API key: add `<NAME>_API_KEY` to `backend/llm_integration/AI_API/.env`, to
   `backend/llm_integration/AI_API/README.txt`, to the key list in
   `README.md`, and to the `KeyError` notes in the `ask` / `ask_json`
   docstrings.
5. Privacy: prefer settings that don't store prompts server-side (OpenAI and
   xAI use `store=False`).

## Add a field to a webapp request (UI to LLM)

First decide which call needs the field. Resume `additional_instructions` /
`final_instructions` go to `CALL` and `RETRY`; cover letters use their own
`cl_instructions`. A saved value is not automatically an input to every call.

1. `backend/api/models.py`: add the field with a default to the request model
   (`TailorRequest`, `RetryRequest`, `CoverLetterGenerateRequest`).
2. Router: capture it in the run snapshot and pass it only to the relevant
   stage in `backend/api/routers/tailor.py` (`_tailor_pipeline`,
   `_retry_pipeline`, shared `_page_fit_edit`) or
   `backend/api/routers/cover_letter.py` (initial template/freeform call or
   `CL_RETRY`). Preserve the no-ACC/no-posting retry boundary.
3. LLM layer: update the appropriate `CALL`, `RETRY`, `CL_CALL_TEMPLATE`,
   `CL_CALL_FREEFORM` or `CL_RETRY` signature and payload. Only update the
   `CALL_RETRY*` CLI wrappers when the CLI should forward it. Put user text in
   the user prompt (`append_user_instructions` for resume,
   `append_additional_instructions` with the CL title for letters), unless it
   is a fixed system rule. New free-text sources that can contain sensitive
   values need redaction before being passed to the LLM, as ACC and the voice
   guide already have.
4. `frontend/resumate-webapp/src/api/client.ts`: add it to the request
   interface and to the `retryTailor` / `generateCoverLetter` function
   parameters (those build their bodies by hand).
5. `frontend/resumate-webapp/src/stores/pipeline.ts`: add a `ref`, send it from
   the relevant operation(s), define its reset/session-switch behavior, and
   export it. Final Instructions remain browser-only; do not persist them or
   forward them to cover letters.
6. A component binds it: `JobPostingPanel.vue` for resume text,
   `CoverLetterPanel.vue` for CL settings, or `TopBar.vue` for resume controls.
7. CLI parity is optional: `backend/main.py` calls `CALL` directly.

**If the value is saved on the session** (like ACC):
- `backend/api/routers/sessions.py`: add a `PATCH /sessions/{id}/<field>`
  endpoint that calls `session_store.update_session`, and return the field
  from `GET /sessions/{id}` (`SessionDetail` in `models.py`, with a default
  so old sessions still load).
- `client.ts`: `SessionDetail` field and an update function.
- `pipeline.ts`: debounce saves with `SAVE_DEBOUNCE_MS`. `session.ts`
  `loadSession()` restores it. See `replaceAdditionalInstructions` for how to
  set it from a load without triggering a save. Include saved text in
  `flushSessionText` and page-hide handling. Model preferences use
  `applyModelPrefs` and their own watcher instead of text autosave.

## Add a field to the LLM output

Examples: the first resume call's `key_words_identified`, or stage-level
`changes_summary`. `changes_made` is no longer produced; API/frontend legacy
fields only support older outputs. Schemas are strict: every declared
property belongs in `required`, with `additionalProperties: false` at every
object level. Do not add first-call metadata to an edit schema automatically.

1. Identify the producing call from the contracts above. In
   `backend/llm_integration/AI_API/api_scripts/contracts.py`, update `LLM_O`
   for a first resume reply or `RETRY_O` for the locally merged retry result.
   The gateway returns a generic dict because the call shapes differ.
2. `LLM_CALL.py`: update `build_response_schema` + `SYSTEM_PROMPT` for initial
   output, or `build_retry_schema` + `RETRY_SYSTEM` for edits. The retry schema
   is also used by `KEYWORD_REPAIR`, so consider that caller explicitly.
   Preserve `merge_edits`, locked-key filtering, `guard_removals` and repair
   length checks. Keep template-derived policy available at every call site.
3. Cover letters: update only applicable schemas/prompts and return-value
   normalization in `COVER_LETTER_CALL.py`: `build_template_schema`,
   `FREEFORM_SCHEMA`, `build_retry_schema`, or the inline `CL_REPAIR` schema.
   Keep requirement-table row lists distinct from ordinary placeholder edits
   and guarded table actions.
4. `backend/api/models.py`: add it to `ChangeLogEntry` (per stage) and/or
   `TailorResponse` / `CoverLetterResponse` (latest), with defaults.
5. Routers: read and persist it in the relevant run's output record inside
   `ctx.commit`, then populate response fields on success and partial-render
   paths. In `tailor.py`, initial metadata may need to survive `_page_fit_edit`
   and manual retries (`keywords` and `initial_summary` do); `output_insights`
   supplies the key words, coverage, posting and retry-model metadata.
   `cover_letter.py` has separate template and freeform outputs. Keep
   `base_fields` / `stages` and `_build_stage_diffs` based on actual accepted
   values rather than an LLM's description of its edits.
6. `frontend/resumate-webapp/src/api/client.ts` types, then display it
   (usually `OutputPanel.vue`).
7. Optional: print it in the CLI (`backend/main.py`).

Verify the producing schema, local merge/filter behavior, persistence and UI
mapping together. For a page-fit/repair change, check both a kept repair and a
discarded repair; for a new persisted field, check an older session/output
where it is absent. A mocked LLM can exercise these paths without exposing
personal documents or spending provider credits.

For conservative page-fit behavior, use `scripts/check_visual_line_targets.py`,
`scripts/check_resume_entries.py` and `scripts/check_page_fit_policy.py` in
the project venv. Include first-pass deletion rejection, later single-bullet
limits, fixed-bullet group counts, unknown/partial templates, retained entry
content, and both accepted and rejected restoration renders. Do not label
these checks as passed until they have actually run.

## Add a reserved placeholder key

Reserved keys are always sensitive and get a computed value at render time.

1. `backend/api/reserved_placeholders.py`: add the key to
   `RESERVED_SENSITIVE_KEYS` (knob `reserved.keys`), a user-facing note to
   `RESERVED_TRANSFORM_NOTES`, and its injection in
   `inject_reserved_sensitive_values`.
2. If it needs browser input (like the timezone for `date_0`), add a field to
   the request models and send it from `pipeline.ts`, following
   "Add a field to a webapp request".
3. `frontend/resumate-webapp/src/utils/reservedKeys.ts`: add the key.
4. Mention it in the How-to-use list in `DocumentViewer.vue`.

## Add a CLI flag

1. `backend/main.py`: add the `parser.add_argument(...)` call. Follow the
   existing pattern (`dest=`, `default=`, help text naming the default).
2. If it only matters for LLM calls, add it to the `llm_only` dict so `-n/--no`
   rejects it.
3. Pass it into `main(...)` and through to `CALL` or the handlers.
4. Add an example to `_EXAMPLES`, the README examples, and the CLI flags table
   in `docs/STATUS.md`.

## Add an API endpoint

1. Pick the router in `backend/api/routers/` by area (upload, placeholders,
   tailor, sessions, output, cover_letter). Routers are mounted under `/api`
   in `backend/api/main.py`.
2. Request/response models go in `backend/api/models.py`.
3. Persist through `backend/api/session_store.py` helpers, never by writing
   `session.json` directly. Open JSON/text with `encoding="utf-8"`.
4. Make the route a plain `def` (not `async def`) when it touches disk or
   runs a subprocess, so it doesn't freeze the event loop.
5. Endpoints that run the LLM or render documents are runs, not long requests
   (see `/tailor` in `routers/tailor.py`): validate fast and return 202 via
   `start_snapshot_run(session_id, kind, prepare)`. `prepare(workdir)`
   snapshots what the run needs (e.g. `snapshot_template`) and returns the
   pipeline function. In the pipeline call `ctx.checkpoint("Stage label")`
   before and after every slow step (`llm=True` on the checkpoint right before
   an LLM call, so ignored replies on cancel are counted), wrap provider errors with `_llm_or_502`,
   write outputs into `ctx.workdir`, and persist only inside
   `ctx.commit(...)`. Add the kind to `RunKind` in `client.ts`.
6. Frontend: a typed function in `client.ts`, called from a store. For runs,
   start it through `_run(...)` in `stores/pipeline.ts` so Cancel, polling
   and the stale-reply guard come for free.

## Add a document format

This is large. Existing formats: docx, txt, tex. PDF has a stub
(`backend/parsers_and_generators/file_type_pdf.py`).

1. Handler: subclass `FileType` in `backend/parsers_and_generators/`
   (`get_resume_str`, `post_llm_process`).
2. CLI: `HANDLERS` in `backend/main.py`, `TEMPLATE_MAP` in
   `backend/constants.py`.
3. Webapp upload: a `_process_<fmt>` function in
   `backend/api/routers/upload.py` that emits the offset-contract DOM (one
   `<div data-element-id data-offset class="resume-element">` per element;
   read the contract in `docs/ARCHITECTURE.md` first), plus
   hazard sequences in `_JINJA_HAZARD_SEQS`.
4. Template generation: token insertion in `_generate_template_files`
   (`tailor.py`) and the masked-resume regex in `cover_letter.py` (knob
   `delimiters`).
5. Routing: `_handler_for` / `_handler_class` in `tailor.py`, `escape_chars`
   in `context_helpers.py`, `render_preview_html` in `backend/api/preview.py`.
6. Page limits: add the class to `PAGE_LIMIT_HANDLERS` in `backend/pipeline.py`
   and teach `page_info_for` / `analyze_for` to get a PDF from it.
7. Accepted file types: every mirror of knob `formats.upload`.
