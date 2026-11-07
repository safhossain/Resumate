# Recipes: changes that span several files

Single-value settings are in `docs/KNOBS.md` (run `python scripts/knobs.py`).
This file covers changes that touch a chain of files. Each recipe lists the
files in the order data flows through them.

Every recipe ends the same way:
1. `python -m py_compile <changed .py files>` (no venv needed).
2. `npx vue-tsc -b` inside `frontend/resumate-webapp` if any frontend file changed.
3. `python scripts/knobs.py --check`.
4. Update the `.cursor/rules/*.mdc` file that describes the area (see the
   docs map in `AGENTS.md`).

## Add or retire a model

1. `backend/llm_integration/AI_API/api_scripts/api_gateway.py`: add an entry
   to `MODELS` (knob `model.catalog`): `provider`, the provider's exact
   `model_id`, `tier`. For a Claude model with adaptive thinking on by
   default, add `"thinking": "adaptive"`.
2. Same file: add its price row to the comment block above `MODELS`.
3. `README.md` models table and the "Current catalog" line in
   `.cursor/rules/current-context.mdc`.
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

Example already in the code: `additional_instructions` / `final_instructions`.

1. `backend/api/models.py`: add the field with a default to the request model
   (`TailorRequest`, `RetryRequest`, `CoverLetterGenerateRequest`).
2. Router: pass it through in `backend/api/routers/tailor.py` (`/tailor`, the
   auto-retry inside it, and `/retry`) and/or
   `backend/api/routers/cover_letter.py` (template loop and freeform).
3. LLM layer: add a keyword argument to `CALL`, `_call_retry` and the four
   `CALL_RETRY*` wrappers in `LLM_CALL.py`, and/or `CL_CALL_TEMPLATE` /
   `CL_CALL_FREEFORM` in `COVER_LETTER_CALL.py`. Put prompt text in the user
   prompt (like `append_user_instructions`) unless it is a fixed rule.
4. `frontend/resumate-webapp/src/api/client.ts`: add it to the request
   interface and to the `retryTailor` / `generateCoverLetter` function
   parameters (those build their bodies by hand).
5. `frontend/resumate-webapp/src/stores/pipeline.ts`: add a `ref`, send it in
   `tailor()`, `retry()` and the cover-letter call, clear it in `reset()`,
   and export it.
6. A component binds it, usually `JobPostingPanel.vue` (left sidebar) or
   `TopBar.vue`.
7. CLI parity is optional: `backend/main.py` calls `CALL` directly.

**If the value is saved on the session** (like ACC):
- `backend/api/routers/sessions.py`: add a `PATCH /sessions/{id}/<field>`
  endpoint that calls `session_store.update_session`, and return the field
  from `GET /sessions/{id}` (`SessionDetail` in `models.py`, with a default
  so old sessions still load).
- `client.ts`: `SessionDetail` field and an update function.
- `pipeline.ts`: debounce saves with `SAVE_DEBOUNCE_MS`. `session.ts`
  `loadSession()` restores it. See `replaceAdditionalInstructions` for how to
  set it from a load without triggering a save.

## Add a field to the LLM output

Example already in the code: `changes_summary`. Schemas are strict, so a new
property must also be listed in `required` or OpenAI-style providers reject it.

1. `backend/llm_integration/AI_API/api_scripts/contracts.py`: add it to `LLM_O`
   (this also feeds the OUTPUT section of the system prompt).
2. `LLM_CALL.py`: add it to `build_response_schema` (properties + required) and
   describe it in the OUTPUT section of `SYSTEM_PROMPT`.
3. Cover letters, if they need it: `build_template_schema`, `FREEFORM_SCHEMA`,
   both OUTPUT sections, and a `resp.setdefault(...)` in each call function in
   `COVER_LETTER_CALL.py`.
4. `backend/api/models.py`: add it to `ChangeLogEntry` (per stage) and/or
   `TailorResponse` / `CoverLetterResponse` (latest), with defaults.
5. `backend/api/routers/tailor.py`: read it from the LLM reply in `/tailor`
   (initial call, the auto-retry, and the render-error early return) and in
   `/retry`. `cover_letter.py`: template loop and freeform.
6. `frontend/resumate-webapp/src/api/client.ts` types, then display it
   (usually `OutputPanel.vue`).
7. Optional: print it in the CLI (`backend/main.py`).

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
   in `.cursor/rules/current-context.mdc`.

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
   read the contract in `.cursor/rules/webapp-architecture.mdc` first), plus
   hazard sequences in `_JINJA_HAZARD_SEQS`.
4. Template generation: token insertion in `_generate_template_files`
   (`tailor.py`) and the masked-resume regex in `cover_letter.py` (knob
   `delimiters`).
5. Routing: `_handler_for` / `_handler_class` in `tailor.py`, `escape_chars`
   in `context_helpers.py`, `render_preview_html` in `backend/api/preview.py`.
6. Page limits: add the class to `PAGE_LIMIT_HANDLERS` in `backend/pipeline.py`
   and teach `page_info_for` / `analyze_for` to get a PDF from it.
7. Accepted file types: every mirror of knob `formats.upload`.
