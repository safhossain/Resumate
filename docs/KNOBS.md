# Knobs: where to change common settings

A **knob** is a setting someone could reasonably ask to change ("make Opus the
default", "allow 3 cover-letter retries", "change the highlight color"). Each
knob has one id, one source-of-truth location in code, and an entry below.

## How to find one

```bash
python scripts/knobs.py                # list all knobs with file:line
python scripts/knobs.py timeout        # filter by id or description word
python scripts/knobs.py model.default  # source, mirrors, current value, this entry
python scripts/knobs.py --check        # drift check: tags vs this file vs paths
```

The script only uses the standard library, so it runs with any Python, even
without the project venv. You can also search the tags directly:
`grep -rn "KNOB model.default" backend frontend/resumate-webapp/src`.

## Tag convention

- `KNOB <id>: <what it controls>` goes in a comment on the line just above
  the source of truth. There is exactly one per id.
- `KNOB-MIRROR <id>: <why this copy exists>` marks every copy that must change
  in lockstep (frontend copies of backend values, CLI and API defaults, prompt
  text that quotes a value).
- Any comment style works: `#`, `//`, `/* */`, `<!-- -->`. In `.vue` files use
  `//` inside `<script>` and `<!-- -->` inside `<template>`. Never put a tag
  inside a Python string, because a tag inside a prompt string becomes part of
  the prompt.

**When you change a knob:** edit the SOURCE, then every MIRROR the script
lists, then the docs named under "Also update", then run
`python scripts/knobs.py --check`.

**When you add a knob:** tag it in code, add a `### <id>` entry here in the
right area, and run `--check`. If you remove or rename one, do both sides.

## Index

| Area | Knobs |
|---|---|
| LLM and models | model.default, model.catalog, model.tiers, llm.providers, llm.claude.max_tokens, llm.claude.effort, llm.deepseek.max_tokens, llm.deepseek.json_attempts, env.file |
| Prompts | prompt.resume.system, prompt.resume.page, prompt.resume.retry, prompt.resume.tex, prompt.user_instructions, prompt.moddeg_guide, prompt.cover_letter, prompt.parsee.system |
| Rewrite controls | moddeg.levels, moddeg.default, faux.default |
| Page limit and retries | pages.default, fit.max_passes, fit.max_prune_renders, fit.buffer_lines, fit.cut_margin_chars, fit.cheap_cost_per_pt, retry.cover_letter.max |
| Background runs | runs.max_live, ui.run_poll, ui.ignored_reply_notice |
| Layout analysis (MBP) | mbp.tiers, mbp.bullet_overhead, mbp.y_tolerance, mbp.line_gap_factor, mbp.match_threshold, mbp.skip_keys |
| Rendering toolchain | render.libreoffice_timeout, render.pdflatex |
| Templates and formats | template.cli, delimiters, sentinel.remove, sentinel.tex_macro, escape.latex, escape.xml, formats.upload |
| Privacy and placeholders | reserved.keys, reserved.date_format, placeholder.key_rules, placeholder.autoname, rebase.min_similarity, parsee.autoplace, cover_letter.marker, sensitive_scan.min_len |
| Webapp UI | ui.quick_label.default, ui.auto_cover_letter.default, ui.session_reset.remember, ui.how_to_use.open, ui.output_panel.size, ui.placeholder_list.size, ui.autosave.debounce, ui.toast.durations, ui.api_health, ui.highlight.colors, branding |
| Dev, storage, CLI | dev.ports, dev.sandbox, storage.sessions_dir, storage.documents_dir, session.name_max, cli.paths, cli.default_posting, cli.default_format, test.matrix |

## LLM and models

### model.default
Default model key for the CLI `-m` flag, the `/tailor` and cover-letter
fallbacks, and the webapp dropdown. The frontend reads it from `GET /models`
(`default_model`), so there is no frontend copy.
- **Must be** a key in `model.catalog`. `LLM_CALL.py` raises at import if not.
- **Also update:** `README.md` (CLI default line, `DEFAULT_MODEL` note,
  **default** marker in the models table), the CLI flags table in
  `docs/STATUS.md`, and the "Default run" example comment in `backend/main.py`.
- **Verify:** restart the API, then reload the page: the dropdown preselects
  it. A browser tab that already picked a model keeps it until reload.

### model.catalog
Every selectable model: key, `provider`, `model_id`, `tier`, and for Claude
models whose thinking is on by default, `"thinking": "adaptive"`. The dropdown,
CLI help and `backend/test_all_models.py` read it automatically.
- **Decoys:** `backend/llm_integration/AI_API/api_scripts/claude.py`,
  `openai_models.py`, `gemini.py`, `deepseek.py` and `xai.py` each define their
  own `MODELS` / `MODEL_NAME`. They are old standalone scripts that nothing
  imports. Do not edit them for model changes.
- **Also update:** the pricing comment block above `MODELS` and the models
  table in `README.md`.
- **Recipe:** see "Add or retire a model" in `docs/RECIPES.md`.

### model.tiers
Allowed pricing-tier labels (`high`, `medium`, `light`), relative within each
provider. Unknown tiers fall back to `medium` in `model_tier()`.
- **Mirror (untagged):** the `ModelInfo.tier` comment in `backend/api/models.py`
  and `ModelInfo` in `frontend/resumate-webapp/src/api/client.ts`.

### llm.providers
Provider name to `(text_handler, json_handler)`. This is where API-key env var
names (`ANTHROPIC_API_KEY`, ...) and OpenAI-compatible base URLs live.
- Provider SDKs must be imported **inside** handler functions, never at module
  scope, to keep the webapp's cold start fast.
- **Recipe:** "Add an LLM provider" in `docs/RECIPES.md`.

### llm.claude.max_tokens
Claude output cap. It covers thinking plus visible text. `_claude_create_text`
retries once at double the cap when a reply hits `max_tokens` with no text.
You are billed only for tokens generated, so a high cap is cheap.

### llm.claude.effort
Fallback `output_config.effort` for models flagged `"thinking": "adaptive"`
when a call names no effort (callers normally pass one, see `llm.effort`).
All three current Claude models use adaptive thinking by default and receive
the per-call effort.

### llm.effort
`EFFORT` in `LLM_CALL.py`: thinking effort per call type (`tailor`,
`cover_letter`, `retry`, `cover_letter_retry`, `declutter`, `repair`,
`parsee`). Passed
as `ask_json(..., effort=...)`; only adaptive-thinking Claude models use it.
Writing calls get more thought than trimming calls.

### llm.deepseek.max_tokens
DeepSeek output cap. V4 models reason by default and reasoning shares this
budget, so keep it generous.

### llm.deepseek.json_attempts
DeepSeek only supports `json_object` (no schema), so the schema goes into the
prompt and the reply is re-requested on empty or invalid JSON this many times.

### env.file
API keys live in `backend/llm_integration/AI_API/.env` (gitignored). The
webapp loads it by absolute path in `backend/api/main.py`. The CLI relies on
`load_dotenv()` in `api_gateway.py` walking up from that file.
- **Also update:** `backend/llm_integration/AI_API/README.txt` and the key
  list in `README.md` when adding a provider key.

## Prompts

All prompt text is plain Python strings. Changing wording needs no other code
change, but keep these rules:
- Prompts are plain strings (no f-strings, no `.format()`). Slots are
  `@@NAME@@` markers filled with `.replace()` (`build_system_prompt`, page
  target sections), so braces need no doubling.
- Separation of duties: the first call does all content work; page-fit edit
  prompts get no ACC or posting. Keep layout talk out of the first call and
  tailoring rules out of the retries.
- `mod_deg_examples.py` text must contain no `{` or `}` at all.
- Typography rules (no em/en dashes, no emojis) appear in both the resume and
  the cover-letter prompts. Change both.

**Verify a prompt change:** `python -m backend.main -m <model> -p posting_1.txt -o stream`
prints the raw reply without writing files (needs the venv and API key).

### prompt.resume.system
First tailoring call (`SYSTEM_PROMPT`, assembled by `build_system_prompt`):
role, input, method, output (`placeholders`, `key_words_identified`,
`changes_summary`), skills balance, truth/faux, tokens, typography, then the
mod_deg guide for this call's level. The initial reply is also checked by
`guard_removals` against template-derived eligibility and entry groups so
blank values, unsafe sentinels and orphaned entries do not slip through.
See "Add a field to the LLM output" in `docs/RECIPES.md` before adding a field.

### prompt.resume.page
`_PAGE_HINT_SECTION`: a soft PAGE TARGET paragraph appended to the first call
for paged formats. No layout metrics or character budgets: fitting is the
page-fit edits' job. Any removal must also satisfy the template-derived local
policy; the page target does not authorize emptying an entry.

### prompt.resume.retry
`RETRY_SYSTEM`: the page-fit editor used by every page-fit pass (`RETRY`).
Returns edits only. With an edit plan (`page_fit_plan.plan_fit`), the key enum
from `build_retry_schema` holds only the planned keys (plus, when deletion is
allowed, removal-only keys that accept nothing but the sentinel), and
`_format_fit_plan` writes the overflow and the EDIT PLAN; without one,
`_format_mbp_analysis` writes the unplanned layout text. `_format_lengths`
follows either. Each planned edit aims to lose exactly one rendered line by
about its suggested cut. No forced minimum deletion. `CALL_RETRY*` are thin
CLI-shape wrappers. The automatic run in `/tailor` only shortens; a manual
retry may delete at most one structurally safe bullet, in its first pass,
enforced locally, with at least one substantive bullet retained per entry.
Unknown page count cannot authorize removal; retries remeasure missing
counts and keep them unknown if measurement fails. Already-removed keys are
not offered for retry/repair edits. The webapp re-renders after each pass and
undoes edits the page does not need (`docs/PAGE_FITTING.md`).

### prompt.resume.keyword_repair
`KEYWORD_REPAIR_SYSTEM`: after a page-fit edit that fits but removed key
words, one call puts them back; edits longer than the current value are
dropped in code, deletion is forbidden, and the repair is kept only if the
render still fits.

### prompt.declutter
`DECLUTTER_SYSTEM` in `POSTING_CALL.py`: what the posting declutter removes
(pay, benefits, EEO/accommodation, privacy, application boilerplate) and
keeps verbatim. No qualitative work. Runs on the retry model.

### declutter.min_chars
Postings shorter than this skip the declutter call and are sent as is.

### declutter.min_keep
A declutter result shorter than this share of the raw posting is rejected
(the model summarized instead of deleting); the raw posting is sent.

### prompt.resume.tex
LaTeX rules appended for `.tex` resumes: return inner text only, never add
braces or wrapper commands, escape specials. Related to the open brace issue
in `docs/STATUS.md` (known issue 1).

### prompt.user_instructions
Headings and intro text of the ADDITIONAL INSTRUCTIONS (saved on the session)
and FINAL INSTRUCTIONS (this run only, always last, wins on conflict) blocks.
Used by the resume and cover-letter calls through `append_user_instructions`.

### prompt.moddeg_guide
Rubric plus one-line examples that anchor what each mod_deg level means, for
`faux=false` and `faux=true`. `mod_deg_guide(level, faux)` sends only the
call's faux axis and the examples for level +/- 1. Must stay brace-free.
Covers all five levels, so it changes whenever `moddeg.levels` does.

### prompt.cover_letter
Cover-letter prompts in `COVER_LETTER_CALL.py`: `_CORE`, `_TEMPLATE_SECTION`,
`_LIST_TABLES_SECTION` (requirement tables as row lists), `_ACTIONS_PROTOCOL`
(other docx tables), `_FREEFORM_SECTION` (200-350 words), and
`_PAGE_TARGET_SECTION`. The VOICE GUIDE (`cover_letter.voice_guide`) is
appended last. mod_deg does not apply to cover letters.

### prompt.parsee.system
`PARSEE_SYSTEM` in `PARSEE_CALL.py`: the ParseeResume follow-up call
(`PARSEE_FILL`, Parsee sessions only, see `docs/PARSEE_RESUME.md`). Writes
only the ParseeResume-only tailor placeholders; the rest of the ParseeResume
(mirrored first-pass RecruiterResume values, `[KEY]` markers for sensitive
spans) is read-only context it must not contradict or repeat. It may remove
a key listed in `removable` (standalone Parsee-only bullets) when it has no
honest relevance or only repeats read-only evidence (rule 6); the local
`guard_removals` keeps one bullet per entry. Ends with the
mod_deg guide for the call's level, like `prompt.resume.system`. Runs on the
resume model at `EFFORT["parsee"]`.

### prompt.cover_letter.retry
`CL_RETRY_SYSTEM`: cover-letter page-fit editor (edits + full row lists),
run on the CL retry model.

### prompt.cover_letter.repair
`CL_REPAIR_SYSTEM`: rewrites values flagged by `checks.cl_strip_list`.

### cover_letter.voice_guide
`VOICE_GUIDE_PATH` (personal, `backend/resources/cover_letter_voice.md`,
gitignored) and `DEFAULT_VOICE_GUIDE_PATH` (generic, committed). Read on every
call; redacted with the sensitive values before sending.

### checks.typography
`output_checks.py`: dash and emoji characters fixed locally in LLM output,
unless the user's original value already used them.

### checks.cl_strip_list
`_STRIP_PATTERNS` in `output_checks.py`: cover-letter patterns (dollar
amounts, percentages, headcounts, rankings, "exactly", requisition numbers)
that trigger one repair call.

## Rewrite controls

### moddeg.levels
The five rewrite levels (`MOD_DEG` enum). Values are what the CLI `--moddeg`
flag and the API `moddeg` field accept; the CLI choices are built from it.
- **Mirror:** the dropdown labels in `TopBar.vue`.
- **Also update:** `prompt.moddeg_guide` (rubric covers each level), the
  `INTERACTION: mod_deg x faux` section of `prompt.resume.system`, and the CLI
  flags table in `docs/STATUS.md`.

### moddeg.default
Default rewrite level. The webapp always sends the store's value, so the
frontend default is what users see. The CLI and API defaults are separate
copies that should agree.
- **Mirrors:** CLI `--moddeg` default and the `-n/--no` conflict check in
  `backend/main.py`, `TailorRequest.moddeg` in `backend/api/models.py`, and
  the unknown-value fallback in `backend/api/routers/tailor.py`.
- **Also update:** CLI flags table in `docs/STATUS.md`.

### faux.default
Default for Faux (allow plausible invented skills). Same split as
`moddeg.default`: webapp store, CLI flag, API request model.
- **Also update:** the CLI flags table in `docs/STATUS.md`.

## Page limit and retries

### pages.default
Webapp page target for both the resume (`pages`) and the cover letter
(`clPages`). `null` means no limit. Page limits only apply to docx and tex. The
CLI `--pages` flag has no default (off) on purpose.
- **Mirror:** the How-to-use text in `DocumentViewer.vue` quotes the value.
- **Structural, not a knob:** the resume runs one automatic page-fit run
  inside `/tailor` (up to `fit.max_passes` shorten-only passes), then
  unlimited manual retries through `/retry` (each also up to
  `fit.max_passes` passes). The CLI runs up to two single-pass retries (the
  second asks first unless `-y`). Changing that structure is a code change in
  `backend/api/routers/tailor.py` / `backend/main.py`.
- **Structural, not a knob:** resume removal policy is derived by
  `resume_entries.py` from recognized DOCX list/literal-bullet structures or
  TeX `\resumeItem` scopes. It counts fixed bullets, rejects unknown/partial
  or TXT deletion, excludes nested DOCX tables, preserves entry content, and
  limits a manual retry
  to one new deletion. CLI shares these guards; undoing unneeded edits after
  a fitting render is webapp-only. See `docs/PAGE_FITTING.md`.
  A partial-token bullet cannot be counted as a fixed survivor.

### fit.max_passes
Page-fit LLM passes per resume run (`MAX_FIT_PASSES` in
`backend/api/routers/tailor.py`, 3): plan, edit, render, verify, repeat while
still over target. Applies to the automatic run in `/tailor` and to each
manual retry. Higher fits more stubborn overflows at the cost of more
retry-model calls and renders.
**Verify:** `python scripts/check_page_fit_policy.py`.

### fit.max_prune_renders
Renders spent, once the page fits, trying to undo edits one at a time
(deletions and the biggest cuts first); an undo is kept when its render still
fits (`MAX_PRUNE_RENDERS` in `tailor.py`, 8). About 3 to 4 s per DOCX render.

### fit.buffer_lines
Extra lines of savings the planner adds on top of the measured overflow
(`FIT_BUFFER_LINES` in `page_fit_plan.py`, 0). The overflow estimate already
ignores free space at the bottom of the last target page, so it leans
towards more savings; the undo step removes what is not needed.

### fit.cut_margin_chars
Characters added to each planned edit's estimated cut (`CUT_MARGIN_CHARS`,
3) so the wrap point actually moves. Shown to the model as "Cut about N
characters".

### fit.cheap_cost_per_pt
Characters cut per point saved above which a candidate waits until cheaper
ones are used up (`CHEAP_COST_PER_PT`, 2.0, about 36 characters for one
18 pt line). Lower holds back more rewrites for a later pass.

### retry.cover_letter.max
Automatic page-fit retries per cover-letter run (total LLM calls = 1 + this).
Cover letters have no manual retry.
- **Also update:** the module docstrings of `backend/api/routers/cover_letter.py`
  and `backend/llm_integration/COVER_LETTER_CALL.py` ("up to 2").

## Background runs

Tailor, retry and cover-letter generation run as cancellable background jobs
(`backend/api/runs.py`; the UI follows them in `stores/pipeline.ts`).
**Verify:** start a tailor in the webapp, click Cancel, and check the server
log shows `RUN CANCEL` then `RUN CANCELLED ... stopped at: <stage>`, and that
no new output appears in the session.

### runs.max_live
Maximum run threads alive at once across all sessions, counting cancelled runs
that are still finishing their current LLM call. Past it, starting a run
answers 429. Each cancelled run lingers for at most one LLM call.

### ui.run_poll
How often the UI polls `GET /runs/{id}` (750 ms) and how many failed polls in
a row (10) make it give up and report the run as lost.

### ui.ignored_reply_notice
After a Cancel, the UI keeps checking the cancelled run (every 2 s, for up to
15 min) until its thread exits. If an LLM reply arrived and was thrown away
(`ignored_replies` > 0 on `GET /runs/{id}`), a popup to the left of the mute
button says so for 8 s (click to dismiss).

## Layout analysis (MBP)

Background: `docs/PAGE_FITTING.md` (Layout analysis). These tune how retry prompts
rank bullets and paragraphs for shortening. All live in `visual_lines.py`.
One- or two-word tails are prioritized regardless of width tier. Per-element
`estimated_target_chars` / `estimated_chars_to_cut` estimate n-to-n-1 lines
from observed text; they are heuristic hints, not enforced limits or proof
that a bullet must be deleted.
**Verify:** `python -m backend.page_metrics --render tex` (or `--render doc`)
renders the CLI template without an LLM call and dumps the visual-line
breakdown. `python -m backend.page_metrics path/to/output.pdf` analyzes an
existing PDF.

### mbp.tiers
Last-line fill cutoffs: below A is Tier A (likely small trim), below B is
Tier B, the rest is Tier C. All tiers may shorten; no tier guarantees a saved
line or authorizes deletion. **Also update:** the percentages in
`docs/PAGE_FITTING.md`.

### mbp.bullet_overhead
Characters subtracted from the legacy rough `one_line_cap` for the bullet
marker and indent. Retained for debug/CLI compatibility; the retry prompt's
observed n-to-n-1 estimate does not use this document-wide capacity.
**Also update:** `docs/PAGE_FITTING.md` if it quotes the value.

### mbp.y_tolerance
Points within which text spans count as the same visual line.
**Also update:** `docs/PAGE_FITTING.md` if it quotes the value.

### mbp.line_gap_factor
A vertical gap larger than this multiple of the document's line pitch (the
median line-to-line distance) starts a new element (`LINE_GAP_FACTOR`, 1.35).
It replaced a fixed 18 pt gap that split every wrapped line of 1.5-spaced
DOCX templates into separate elements.
**Verify:** `python scripts/check_visual_line_targets.py` (includes a
LibreOffice-rendered DOCX fixture with Symbol bullets at 1.5 spacing).

### mbp.match_threshold
Minimum `SequenceMatcher` ratio to map rendered text back to a placeholder
key. Lower matches more (with more false links).
**Also update:** `docs/PAGE_FITTING.md` if it quotes the value.

### mbp.skip_keys
Key suffixes (`_name`, `_role`, `_url`, `_tech`) excluded from fuzzy MBP
shortening targets. **Mirror:** `_LOCKED_KEY_PARTS` in `LLM_CALL.py` excludes
keys containing `_role` / `_url` from resume retry and keyword-repair edits.
These filters do not establish whether another key is safe to delete; that
requires the template-derived removal policy.

## Rendering toolchain

### render.libreoffice_timeout
Seconds allowed for `soffice --headless --convert-to pdf` when counting docx
pages. On timeout, page info is skipped (no retry happens).

### render.pdflatex
pdflatex flags (`PDFLATEX_FLAGS`) and per-compile timeout (`PDFLATEX_TIMEOUT_S`,
120 s) used for every `.tex` render (CLI, webapp, and the upload preview) in
`tex_to_pdf.py`. On timeout the whole process tree is killed (MiKTeX's
`pdflatex.exe` is a launcher with a child engine). On failure the raised error
carries the `file.tex:N:` / `! ...` lines from the `.log` (up to 3), which the
webapp shows in `render_error`.
- **Verify:** compile a `.tex` with an undefined command and check the error
  names the line; a document with `\def\x{\x}\x` should stop at the timeout.

## Templates and formats

### template.cli
CLI `-f` choice to master template filename in `backend/templates/resume/`
(gitignored). The webapp does not use this; it builds templates from uploads.
- **Mirror:** `HANDLERS` in `backend/main.py` maps the template suffix to a
  handler class. `constants.py` is also read by `backend/page_metrics.py`.

### delimiters
Jinja2 delimiters. `.tex.j2` uses `((( )))`, `{%% %%}` and `{## ##}` so they
don't clash with LaTeX braces; docx and txt use the standard `{{ }}` family.
Background: `docs/ARCHITECTURE.md` (Template delimiters).
- **Mirrors (all must change together):** the upload hazard scan, the token
  strings written by `_generate_template_files` in `tailor.py`, the
  masked-resume regexes in `cover_letter.py`, nested-reference resolution in
  `context_helpers.py`, the protected-cell regex in `table_actions.py`, the
  ParseeResume token pattern in `backend/api/parsee.py`.
- **Untagged mentions:** the cover-letter prompts say `{{ key }}`, and the
  Tailor-disabled tooltip in `TopBar.vue` lists the markers.
- **Warning:** existing sessions already have templates on disk with the old
  tokens. Changing delimiters needs a template regeneration.

### sentinel.remove
The exact string (`REMOVE_BULLETPOINT`) used to render an accepted bullet
deletion. `resume_entries.py` authorizes removal only for recognized whole
bullets and guards entry retention; blank strings are also checked as
removal attempts. First resume retries and keyword repair cannot newly
delete; later still-overflowing retries allow at most one safe new deletion.
- **Mirror:** `_SENTINEL_RE` in `file_type_tex_j2.py` (built from the constant).
- **Untagged mentions:** prompt text in `LLM_CALL.py` spells the string out
  literally in several places. Search `REMOVE_BULLETPOINT` there.

### sentinel.tex_macro
The LaTeX bullet macro (`\resumeItem`) whose sentinel lines are stripped
before pdflatex. If a template uses a different bullet macro, sentinel removal
silently does nothing for it.

### escape.latex
LaTeX escaping of placeholder values. Idempotent (already-escaped `\#` passes
through) and skips any value containing a `\command`.

### escape.xml
XML escaping of placeholder values for docx (`&`, `<`, `>`).

### formats.upload
File types the webapp accepts (`.docx`, `.txt`, `.tex`).
- **Mirrors:** cover-letter upload check, `_FMT_SUFFIX` in `session_store.py`,
  `accept=` on the file inputs in `SessionPanel.vue` and `CoverLetterPanel.vue`.
- Adding a real new format is bigger than this list: see "Add a document
  format" in `docs/RECIPES.md`.

## Privacy and placeholders

### reserved.keys
Placeholder keys that are always sensitive and filled locally at render time
(today only `date_0`, set to today's date in the browser's timezone).
- **Mirrors:** the injection logic in `inject_reserved_sensitive_values`, the
  frontend set in `reservedKeys.ts`.
- **Also update:** `RESERVED_TRANSFORM_NOTES` (user-facing toast text), and
  the How-to-use text in `DocumentViewer.vue` if it mentions the key.
- **Recipe:** "Add a reserved placeholder key" in `docs/RECIPES.md`.

### reserved.date_format
How `date_0` is written (`July 7, 2026`). Uses the browser's IANA timezone,
falling back to UTC, then the server clock.

### placeholder.key_rules
Allowed placeholder key characters: lowercase `a-z`, `0-9`, `_`, no leading or
trailing underscore. **Mirror:** `sanitizeKey` in `session.ts` (the frontend
applies it while typing). The two must produce identical output.

### placeholder.autoname
Auto-suggested key names when you mark text: email, phone, URL and
`Label: ...` regexes first, text over 300 chars becomes `summary`, then YAKE
keyword extraction, then the first 3 words. Keys are capped at 30 chars.

### rebase.min_similarity
When a file is replaced, how similar (difflib ratio, 0-1) a placeholder's
new text must stay to its old text to be kept as "edited" (0.5). Below it the
placeholder is detached for re-marking instead of silently covering text that
now says something else. Lower keeps more placeholders automatically but risks
attaching one to rewritten content.
- **Verify:** `python scripts/check_placeholder_rebase.py` (and its
  `--sessions OLD NEW` probe on local sessions).

### parsee.autoplace
`AUTOPLACE_MIN_SCORE` and `AUTOPLACE_MIN_FUZZY_CHARS` in
`backend/api/parsee_autoplace.py`: the lowest similarity score a fuzzy match
needs to be placed by **Auto-place mirrors**, and the shortest placeholder
text tried fuzzily (shorter text is placed only by exact or case-insensitive
match). Raise the score for fewer, safer matches. Verify with
`python scripts/check_parsee_session.py`.

### cover_letter.marker
Format of the neutral markers (`[NAME]`) that replace sensitive values in the
resume text sent to the cover-letter LLM, and that freeform letters use for
local substitution. **Untagged mentions:** `_FREEFORM_SYSTEM` describes
markers like `[NAME]`. `backend/sensitive_scan.py` builds the same markers
when it redacts the ACC.

### sensitive_scan.min_len
Before the ACC goes to an LLM (resume tailor, page retry, cover letter, CLI),
`scrub_acc` in `backend/sensitive_scan.py` replaces every sensitive value it
finds in it with that key's `[KEY]` marker and prints which keys it redacted.
Values shorter than this many characters are not scanned for, since they
would match ordinary words. Reserved keys (`date_0`) are skipped.

## Webapp UI

**Verify UI changes:** `npx vue-tsc -b` in `frontend/resumate-webapp`, then
look at the page (`npm run dev` from the repo root).

### ui.quick_label.default
Whether "Quick label" (type a key right after marking a selection) starts on.

### ui.auto_cover_letter.default
Whether the cover letter auto-generates after each successful resume output.
Applies when the session has no saved choice and when **Default settings** is
used. The API mirrors the fallback for older sessions. Also update the stated
default in `docs/UI.md` and `README.md` when this changes.
- **Mirrors:** Parsee sessions start with it off (`DEFAULT_AUTO_GEN_CL_PARSEE`
  in `pipeline.ts`, and `upload.py` when it creates the session).

### ui.session_reset.remember
Number of days the browser remembers each reset confirmation for one Resumate
session when the user opts in. Update the duration in `docs/UI.md` and
`README.md` when this changes.

### ui.how_to_use.open
Whether the How-to-use panel in the empty viewer starts expanded.

### ui.output_panel.size
`MIN_HEIGHT`, `RESERVED_TOP` and the default `height` of the resizable Output
panel, in pixels.

### ui.placeholder_list.size
`LIST_MIN_HEIGHT` and `LIST_MAX_SHARE` in `PlaceholderList.vue`: the
placeholder list's default (and smallest) max height in px, and the share of
the window height the drag bar under it may grow it to. Page state only.
Update `docs/UI.md` if the behavior changes.

### ui.autosave.debounce
Delay after the last keystroke before ACC and Additional Instructions are
saved to the session. Both are also flushed on blur, before any session
switch or Home, and on page hide; each edit is saved to the session it was
typed in (`sessionTextSaver` in `stores/pipeline.ts`).

### ui.toast.durations
Default flash-toast duration in `flash.ts`.
- **Mirrors:** `ERROR_FLASH_MS` in `pipeline.ts` (tailor/retry failures), the
  default of `showToast` in `DocumentViewer.vue`. Individual call sites in
  `DocumentViewer.vue` pass their own durations (4500, 8000).

### ui.api_health
Cold-start polling of `/api/health` before models and sessions load: total
timeout (120 s), first delay (300 ms), backoff cap (2 s).

### ui.highlight.colors
Placeholder highlight colors in `style.css`: tailor blue, sensitive gold,
hazard red, plus the green locate flash and red error flash.
- **Mirror:** `handleColor` in `DocumentViewer.vue` (resize handles).
- **Untagged mentions:** Tailwind classes in `DocumentViewer.vue`,
  `PlaceholderList.vue` and the How-to-use text use matching `blue-` /
  `amber-` utilities.

### branding
Tab icon and title in `index.html` (PNG primary, `.ico` fallback), assets in
`frontend/resumate-webapp/public/`.
- **Mirror:** the logo and "Resumate" title button in `TopBar.vue` (clicking it
  returns to the start view).

## Dev, storage, CLI

### dev.ports
The UI proxies `/api` to the API on 127.0.0.1:8000; Vite serves the UI on its
default 5173.
- **Mirror:** CORS `allow_origins` in `backend/api/main.py`.
- **Untagged (JSON/Markdown, no comments possible):** the `dev` script in the
  root `package.json` (uvicorn port), `.claude/launch.json`, and the URLs in
  `README.md`.

### dev.sandbox
`scripts/sandbox.py`: the sandbox data folder (`sandbox/data`, gitignored),
its API port (8001) and UI port (5190; `$PORT` overrides it when a preview
tool moves it), and `ALLOWED_PROVIDERS`, the only provider the sandbox may
call for real (`deepseek`, by the owner's decision). See `docs/TESTING.md`.
- **Untagged (JSON, no comments possible):** the `sandbox-*` entries in
  `.claude/launch.json`.
- **Also update:** the sandbox origins in CORS `allow_origins`
  (`backend/api/main.py`) and the ports in `docs/TESTING.md`.

### storage.sessions_dir
Where webapp sessions live: one folder per session with `session.json`,
original/template files and `runs/<run_id>/` (each run's template snapshot and
outputs; `outputs/` and `outputs_cl/` hold outputs from before runs existed).
Also served read-only at `/api/static/sessions`. Gitignored. The
`RESUMATE_DATA_DIR` environment variable moves it (and `storage.documents_dir`)
to `<dir>/sessions` and `<dir>/documents`: the sandbox and checks use that so
they never touch real data. Each session folder also holds `traces/` (one
JSONL file per run, `backend/run_trace.py`).

### storage.documents_dir
Where saved cover letters (the library) live: one folder per document with
`document.json`, `cl_original.*`, a preview `cl_template.*` and `revisions/`.
Sessions link to them. Gitignored. Check scripts point it at a temp folder.

### session.name_max
Longest session name accepted (120 characters), on upload and rename. Names
are unique across sessions, compared without case or extra spaces.
- **Mirror:** `SESSION_NAME_MAX` in `frontend/resumate-webapp/src/utils/sessionNames.ts`
  (length limit of the name dialog and the rename box).

### cli.paths
CLI input and output locations: master templates, `fields.json`
(placeholders sent to the LLM), `sensitive_fields.json`, postings folder,
`resources/ACC.txt`, `outputs/`. Commented-out alternatives
(`fields_docx.json`, `fields_txt.json`) sit next to `PLACEHOLDERS_PATH`.
- **Mirror:** `backend/page_metrics.py` keeps its own copy.

### cli.default_posting
Posting file used when `-p` is omitted. Bare filenames are looked up in
`backend/postings_new/`.

### cli.default_format
CLI `-f` default (`doc`). Choices come from `template.cli`.
**Also update:** the CLI flags table in `docs/STATUS.md`.

### test.matrix
Formats `backend/test_all_models.py` runs by default. Models default to the
whole `model.catalog`.
