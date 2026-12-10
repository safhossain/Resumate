# Status: known issues, decisions and to-dos

Keep this file current when an issue is found or fixed, or a to-do lands or
is decided against.

## Known issues (open)

### 1. TeX brace imbalance from selections that contain structural braces

When a `.tex` placeholder's selected text includes a structural `}` (for
example `Landmine Detection Rover} \faGithub`, where the `}` closes the
template's `\textbf{`), models that keep the value verbatim render fine and
models that "fix" it by dropping the `}` leave a group unclosed, so pdflatex
fails. The outcome depends on the model's behavior, not on random brace
invention.

- `_tex_brace_warning` (placeholders router) warns on unbalanced selections
  but does not block.
- `_normalize_tex_values` (tailor) only repairs the opposite case: an extra
  trailing `}` added by the model.
- The webapp shows `render_error` with "Likely" culprit sites and placeholder
  brace-depth drift.

**Decision (2026-09):** leave it to the user, who re-selects to exclude the
structural brace. Blocking or auto-splitting at mark time, or restoring
dropped braces after the LLM call, are deliberately not implemented.

### 2. Saved sessions don't restore their outputs

`session.json` keeps `outputs[]` and `cover_letter.outputs[]` (files in
`runs/<run_id>/`, older ones in `outputs/` / `outputs_cl/`), but opening a
session does not load them into the Output panel. A run that finished while
you were in another session is only in that session's history.

### 3. Run state is in memory

Restarting the API, including `--reload` on a backend save, forgets in-flight
runs; the UI reports the run as lost.

## Decisions

- **Testing sandbox (2026-12-10).** Agents verify work end to end with
  `scripts/check_all.py`, the sandbox (`scripts/sandbox.py`: the real app on
  `sandbox/data` with fixtures from `fixtures/`), fake / replay LLM modes and
  per-run traces. Owner's rules: real provider calls from agents go to
  DeepSeek only (enforced in the sandbox by `RESUMATE_ALLOWED_PROVIDERS`);
  real sessions may be opened, preferably copied into the sandbox. See
  `docs/TESTING.md`.

- **ParseeResume sessions (2026-12-09).** For ATSs that parse only the first
  upload (Workday autofill), a session type chosen at upload holds two DOCX
  templates: a RecruiterResume (tailored and page-fitted as usual) and a
  ParseeResume (no page limit, may hold extra sections). Mirroring is by key
  name only, from the first-pass values; Parsee-only tailor keys get one
  follow-up call with the rest read-only. Rejected: wording rules per mirror
  and global Workday normalization (the user writes parser wording into the
  template or uses another key name), one call for both files, converting
  existing sessions. See `docs/PARSEE_RESUME.md`.
- **Mirrors keep the first-pass text (2026-12-10).** The first real run
  showed 5 of 22 mirrored bullets longer in the ParseeResume than in the
  RecruiterResume: page fitting trimmed them afterwards. Kept as designed
  rather than mirroring the final text: page fitting only shortens, so the
  files differ in length but never contradict, and the parser copy keeps the
  fuller detail. A manual-retry removal also stays in the ParseeResume. See
  `docs/PARSEE_RESUME.md`, "Why mirrors copy the first pass".
- **The ParseeResume follow-up call may remove its own bullets (2026-12-09).**
  Parsee-only bullets can be irrelevant to a posting, and rewriting them
  toward it can stretch the truth. Only standalone Parsee-only bullet lines
  are removable (the RecruiterResume's removal policy, run on the ParseeResume
  template); every entry keeps a bullet; no count cap; mirrors are never
  removed by this call. No local duplicate or contradiction checks and no
  extra LLM or classifier calls: the prompts are trusted for that.
- **Cover-letter library (2026-11-17).** Uploaded cover letters are saved
  documents that sessions link to, so one mapped letter serves many sessions;
  generated letters stay per session. Scoped to cover letters: a session is
  still a resume workspace. Implemented as a merge/split inside
  `session_store`, so routes and runs are unchanged. Older sessions keep their
  embedded letter until `scripts/migrate_cover_letters.py --apply` is run.
- **Replace a file, keep its placeholders (2026-11-17).** Resume and cover
  letter can take an edited copy of their file; placeholders carry over by
  diffing `raw_text`, the rest wait in a "needs re-marking" tray, and Undo
  restores the previous file. Detached sensitive placeholders block runs.
  Apply-then-undo was chosen over a preview step: the viewer shows the real
  result and the previous version is archived. See `docs/ARCHITECTURE.md`.
- **Unique session names (2026-11-17).** Names are display-only (everything
  else keys on `session_id`), so making them unique needed no data
  migration: sessions saved before this keep `name: null` and show the file
  name without its extension, tagged "duplicate name" when they collide.
  New uploads ask for another name when theirs is taken; rows can be renamed.
- **Planned, verified page fitting (2026-11-16).** Each page-fit run plans
  the fewest, cheapest one-line edits from the measured overflow, lets the
  retry model edit only those keys, re-renders and verifies, and repeats up
  to 3 shorten-only passes; once it fits, edits the page does not need are
  undone. This replaces "one automatic edit, the rest manual" (2026-11-08)
  for shortening. Deletion stays manual: at most one bullet per manual retry,
  never in the automatic run. See `docs/PAGE_FITTING.md`.
- **DOCX layout analysis fixed (2026-11-16).** It did not recognize Word's
  Symbol-font bullets (U+F0B7 after LibreOffice) and split 1.5-spaced wrapped
  lines with a fixed 18 pt gap, so DOCX retries were given wrong or no
  targets. Markers are now recognized by glyph class and the gap is relative
  to the document's line pitch.
- **Raw ACC in the first call.** The ACC is sent in full rather than
  summarized or selected, to give the writing call the most material.
- **Declutter does no qualitative work.** It removes boilerplate only; key
  words come from the first tailoring call.

## To do (short term)

1. **Broader CLI parity**: separate retry model, posting declutter, key-word
   orchestration and bullet restoration after fitting edits. The CLI's
   informational pre-render could then be removed.
2. **Restore outputs on session load** (known issue 2).
3. **PDF input**: `file_type_pdf.py` is a stub.
4. **Table actions for the resume**: the protocol exists but is wired only for
   cover letters.
5. **ParseeResume follow-ups** (optional): Workday lint warnings (ALL CAPS,
   education list items, section order); TeX/TXT ParseeResumes; CLI support.
6. **Resume library** (optional): the same saved-document model for resumes,
   if one mapped resume should serve several sessions.

## To do (later)

- **Prompt caching** for repeated calls (stable system prompts, the ACC).
- **Learn from the user's edits**: diff generated letters and resumes against
  what was actually sent and feed that back (for example into the voice
  guide).
- **Webapp placeholder reuse**: one key driving several spans (today each
  occurrence needs its own key).
- **LLM-derived output names**: company, role or requisition id in filenames.
- **Placeholder quote adapter**: store LaTeX-style opening quotes
  (two backticks) in values and convert them to a curly opening quote
  (U+201C) for docx and txt output only (TeX already renders them). Touches
  `pipeline.build_context` / `context_helpers.py` and the docx/txt handlers.
- **Runs**: true provider-side abort on cancel (streaming), back-off for the
  cancelled-run watcher, a persisted run registry so `--reload` keeps runs.
- Optional: a sentinel escape for a literal `REMOVE_BULLETPOINT`; deeper
  brace tooling; a venv launcher for `npm run dev`.

## CLI flags (`backend/main.py`)

| Flag | Default | Notes |
|---|---|---|
| `-c` / `-n` | call | call the LLM, or render the original values only |
| `-f` / `--format` | `doc` | `doc`, `tex`, `txt`, `pdf` (stub) |
| `-m` / `--model` | `claude/opus-5.5` | any key in `MODELS`; also `ollama/<name>` |
| `-o` / `--output` | `json` | `json` = full pipeline; `stream` = raw LLM text, no files |
| `-p` / `--posting` | `posting_1.txt` | posting path; a bare name looks in `backend/postings_new/` |
| `--moddeg` | `low` | `low`, `medium-low`, `medium`, `medium-high`, `high` |
| `--faux` | off | allow plausible additions |
| `--pages N` | off | docx/tex page target with page-fit edits; ignored for txt |
| `-y` / `--yes` | off | run the second page-fit edit without asking (needs `--pages`) |

`-n` cannot be combined with `--model`, `--output`, `--moddeg`, `--faux`,
`--pages` or `-y`.
