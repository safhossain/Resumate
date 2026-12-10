# ParseeResume sessions

Status: **implemented** (webapp, DOCX only). This is the feature's design
note; the summaries live in `docs/ARCHITECTURE.md` ("ParseeResume
sessions") and `docs/UI.md`. Code: `backend/api/parsee.py`,
`backend/api/routers/parsee.py`, `backend/llm_integration/PARSEE_CALL.py`.
Check: `python scripts/check_parsee_session.py`.

## Goal

Some ATSs (Workday) parse only the first resume upload ("Autofill with
Resume"); a later upload inside the application is not re-parsed. A
**ParseeResume session** therefore produces two DOCX files per tailoring run:

- **RecruiterResume**: the file a person reads (usually one page). Tailored
  exactly as today, page fitting included.
- **ParseeResume**: the file the parser reads. No page limit, may hold extra
  sections (another job, more bullets), uses parser-friendly wording that the
  user writes into the template itself.

The two must tell the same story: the same facts, not the same text or length.

## Decisions

| Topic | Decision |
|---|---|
| Templates | Two separate DOCX files, both uploaded when the session is created. No converting existing sessions. |
| Main call | The normal pipeline on RecruiterResume only. It never sees ParseeResume. |
| MirrorPlaceholders | A Parsee key with the same name as a Recruiter key gets the Recruiter value. Matching is by key name only; nothing is stored. |
| Mirror source | The Recruiter's **first-pass** values (after the first call, before page fitting). A bullet the first pass removed is removed in Parsee too. Confirmed after a real run (2026-12-10); see "Why mirrors copy the first pass" below. |
| ParseePlaceholders | Parsee keys with no Recruiter match. Tailor-type ones are written by one follow-up call; everything else in the document is read-only for it. |
| Removing Parsee-only bullets (2026-12-09) | The follow-up call may remove a Parsee-only tailor placeholder that is a standalone bullet line (only for no honest relevance to the posting, or pure repetition of a read-only bullet; rewriting is preferred). Every job or project keeps at least one bullet; mirrored and fixed bullets count. No count cap. Mirrors and non-bullet lines are never removed by it. |
| Sensitive values | Filled locally at render (mirrored ones from the Recruiter's values, Parsee-only ones from their own). Never in any prompt. |
| Rules / rewrites | None. Different wording means different text in the template, or a different key name. |
| Type mismatch | A mirror that is tailor in one file and sensitive in the other blocks Tailor. |
| Manual retries | Change RecruiterResume only. ParseeResume is built once per tailor run. A bullet a manual retry removes from the RecruiterResume stays in the ParseeResume. |
| Follow-up failure | The Recruiter result is kept; ParseeResume is marked failed with a Regenerate button. |
| Cover letter | Allowed, generated from RecruiterResume as today. Auto-generate is off by default in this session type. |

### Why mirrors copy the first pass

Everything the first tailoring call decides reaches the ParseeResume: which
achievements lead, the posting's terms, reframing, and any bullet it removes.
What does not reach it is the RecruiterResume's later page fitting, so a
mirrored bullet that page fitting trimmed reads longer in the ParseeResume
than in the RecruiterResume. In the first real run, 5 of 22 mirrored tailor
bullets differed this way (for example "…and VPS servers for IP rotation."
in the ParseeResume against "…and VPS servers." in the RecruiterResume); the
other 17 were identical.

This is kept on purpose (decided 2026-12-10, instead of mirroring the final
RecruiterResume text):

- Page fitting only shortens. Automatic passes may only cut words to lose a
  line, never add claims or remove bullets, and key-word repair only restores
  terms a trim lost. So the RecruiterResume's final text is always a trimmed
  version of the first pass: the two files can differ in length, never
  contradict each other.
- The trims serve the RecruiterResume's page limit, not relevance. The
  ParseeResume has no page limit, so it keeps the fuller wording and its
  details and key words for the parser.
- A reader who sees both (Workday's autofilled fields next to the attached
  PDF) sees the same bullet once short and once long.
- Mirroring the final text would mean re-rendering the ParseeResume on every
  manual retry only to drop detail.

Consequences to expect: a page-fit-trimmed bullet is longer in the
ParseeResume, and a bullet removed by a **manual** retry (at most one per
retry, for space) stays in the ParseeResume. Only first-pass removals carry
over.

## Data model (`session.json`)

- `session_type`: `"standard"` (default; every existing session) or `"parsee"`.
- RecruiterResume stays the session root (doc kind `"resume"`), so every
  existing route, run and check works unchanged.
- ParseeResume is a new embedded sub-document `parsee` (doc kind `"parsee"`)
  with the same fields as an embedded cover letter: `file_format` (always
  `docx`), `original_filename`, `raw_text`, `rendered_html`,
  `document_structure`, `placeholders`, `jinja_hazards`,
  `hidden_hazard_count`, `hidden_text_parts`, `docx_structure: "v2"`,
  `revision`, `detached_placeholders`, `last_replace`, `revision_history`.
  Files: `parsee_original.docx`, `parsee_template.docx` in the session folder.
- Resume output records in a Parsee session add `parsee`:
  `{status: "ok" | "failed", file_path, template_path,
  placeholders_snapshot, mirrored_keys, written_keys, removed_keys, fields,
  original_fields, summary, model, error}`. A removed key's `fields` value
  is the removal sentinel. `fields` holds the full value map
  the Parsee file was rendered from and `original_fields` the template text
  of the written keys, so diffs need nothing else. Regenerate rebuilds from
  the output's first-pass values (`stages[0].fields`).
- Old sessions load unchanged (`session_type` missing = standard, no
  `parsee` key).

## Backend

### Storage and upload
1. `session_store`: add `"parsee"` to `DOC_KINDS` / `_doc_root`; file
   prefixes `parsee_original` / `parsee_template`; revisions under
   `revisions/parsee/`. New `set_output_parsee(session_id, output_id, info)`
   for Regenerate.
2. `POST /upload` takes an optional `parsee_file`. With it: both files must be
   `.docx` (400 otherwise), both are processed before anything is saved,
   `session_type` is `"parsee"` and `auto_generate_cover_letter` starts
   `false`. The session name still defaults to the Recruiter file name.
3. `GET /sessions/{sid}` and the session list return `session_type` and the
   `parsee` document.

### Placeholders and replace
4. `_doc_view` accepts `doc=parsee` (404 outside a Parsee session). Every
   placeholder route already takes `?doc=`.
5. Key suggestion for `doc=parsee`: when the selected text equals the original
   text of an unused Recruiter placeholder, suggest that key, so marking the
   same bullet in both files makes a mirror by default.
6. Replace file works for `doc=parsee` (the code is already doc-generic).
6a. **Auto-place mirrors** (`POST /parsee/auto-place`,
    `api/parsee_autoplace.py`): a one-off, approximate start. It deletes
    every ParseeResume placeholder and places each RecruiterResume
    placeholder (same key and type) where its text is found: verbatim
    (longest first), then ignoring case and whitespace, then the best fuzzy
    span within as many consecutive lines (`difflib`, trimmed to the matched
    part and widened to whole words, kept at `parsee.autoplace` or above).
    Spans never overlap; unplaced keys are reported. The UI always asks for
    confirmation first.

### Validation before `/tailor` in a Parsee session
7. `check_parsee(session)` answers 400 for: a mirror whose type differs
   between the files; Jinja hazards in ParseeResume; a detached sensitive
   placeholder in ParseeResume. The privacy check that runs on every template
   (`_verify_no_sensitive_leak`) runs on the Parsee template too.

### Tailor run
8. `prepare`: snapshot both templates into the run folder.
9. After the first `CALL` (first-pass values known):
   - Build the Parsee value map: mirrored tailor keys take the first-pass
     value (the removal sentinel included, so the DOCX renderer drops the
     paragraph); mirrored sensitive keys take the Recruiter's sensitive value;
     Parsee-only sensitive keys keep their own; reserved keys (`date_0`) are
     injected as usual.
   - If there are tailor-type ParseePlaceholders, start `PARSEE_FILL` on a
     helper thread so it runs while page fitting does. The helper never touches
     the session or `ctx`; before building the preview the run thread calls
     `ctx.checkpoint("ParseeResume: waiting for <model>", llm=True)` and then
     waits for it.
10. Render ParseeResume with the DOCX handler into the run folder (suffix
    `_parsee`). No page check.
11. A `PARSEE_FILL` or Parsee render failure sets `parsee.status = "failed"`
    with the message; the Recruiter output is committed anyway. A Recruiter
    failure fails the run as today.
12. `/retry` copies the previous output's `parsee` entry unchanged.
13. New run `POST /parsee/regenerate {session_id, output_id}` (202, run kind
    `parsee`): rebuilds the value map from the output's stored first-pass
    values (`stages[0].fields`) and snapshots, calls `PARSEE_FILL` again,
    renders, and commits through `set_output_parsee`.

### The follow-up call (`PARSEE_FILL`, new `llm_integration/PARSEE_CALL.py`)
- **Read-only input**:
  - `parser_resume`: the ParseeResume text with mirrored values filled in,
    sensitive spans as `[KEY]` markers and ParseePlaceholders as tokens.
  - `recruiter_only`: Recruiter values not mirrored in Parsee (often empty),
    as further facts.
  - `content_brief`: the first call's `changes_summary`.
  - `keywords`: the first call's key words.
- **Also sent**: the decluttered posting, the ACC (scrubbed with both
  documents' sensitive values), `mod_deg`, `faux`, Additional and Final
  Instructions.
- **Editable**: only tailor-type ParseePlaceholders, with their original text.
- **Removable** (`removable` in the payload): the editable keys that are
  standalone bullets in the ParseeResume template, by the same
  `resume_entries.build_removal_policy` the RecruiterResume uses (Word list
  bullets and typed `*`, `-` or `•` bullet lines; a line holding only the
  token). A `Skills: {{ skills }}` line, a heading or a title line is never
  removable.
- **Rules**: read-only text is final and must not be contradicted (employers,
  titles, dates, numbers, tools); do not repeat evidence a read-only bullet
  already gives; draw Parsee-only sections from the ACC; use key words where
  they are true; never blank a value; remove (exactly `REMOVE_BULLETPOINT`)
  only a removable key with no honest relevance to the posting or that would
  only repeat read-only evidence, prefer rewriting, never empty a job or
  project; same truth, faux, mod_deg, token and typography rules as the
  first call.
- **Output** (strict schema): every editable key plus `changes_summary`.
- **Local guards**: `fix_typography`; a blank value, or a removal of a key
  that is not removable, keeps the original text; `guard_removals` restores
  every removal in an entry that would be left without a bullet (mirrored
  first-pass bullets and fixed bullets count as survivors; a mirror the
  first pass removed does not). Restored keys are named in the summary.
- Model: the resume model (no new picker). Effort: new `EFFORT["parsee"]`
  (`medium`). New knobs: `prompt.parsee.system`, the `llm.effort` entry.

### Output routes and response
14. `GET /output/{sid}/{oid}/parsee/preview` and `/parsee/download`.
15. `TailorResponse.parsee`: `{status, preview_html, download_url, summary,
    error, mirrored_keys, written_keys, removed_keys, diffs}` where `diffs`
    compares original and generated values of the ParseePlaceholders
    (`change_type: "removed"` with an empty new value for a removed one).

## Frontend

1. `client.ts`: `DocKind` adds `'parsee'`; `SessionDetail.session_type` /
   `parsee`; `upload(file, name, parseeFile?)`; `TailorResponse.parsee`;
   `regenerateParsee()`.
2. `SessionPanel`: the upload box gets a "Two files (Recruiter + Parsee)"
   option with two DOCX pickers; the name dialog is unchanged. Rows of Parsee
   sessions carry a small tag.
3. `session.ts`: Parsee document state (like the cover letter's), `active*`
   computeds for `activeDoc === 'parsee'`, `isParseeSession`, and computed
   link info: mirrored keys, type mismatches (errors), differing original
   text (warnings).
4. `DocumentViewer` bar: **Recruiter · Parsee · Cover Letter** tabs in a
   Parsee session; Replace file for the Parsee document.
5. `PlaceholderList` (Parsee document): a **mirrors** or **Parsee-only** badge
   per row; red row for a type mismatch; amber note when a mirror's original
   text differs from the Recruiter's.
6. `TopBar`: Tailor disabled with the reason while a Parsee check fails.
7. `OutputPanel`: a **ParseeResume** tab (Parsee sessions only): status,
   preview, download, summary, mirrored vs written vs removed keys, the diff
   of written and removed keys, and **Regenerate ParseeResume** (always available; highlighted after
   a failure).
8. Auto-Generate Cover Letter defaults to off in Parsee sessions, and
   **Default settings** resets it to the session type's default.

## Docs and checks
- Update `docs/ARCHITECTURE.md`, `docs/UI.md`, `docs/STATUS.md` (decision),
  `docs/KNOBS.md`, `README.md`, `AGENTS.md` (repo map; an invariant that the
  first call never sees ParseeResume and sensitive values never reach
  `PARSEE_FILL`).
- New `scripts/check_parsee_session.py` (temporary folder, fake LLM):
  - mirrors take first-pass values, not page-fit ones;
  - a first-pass removal is removed in Parsee;
  - a type mismatch blocks Tailor;
  - no sensitive value appears in the `PARSEE_FILL` prompt;
  - retries keep the `parsee` entry;
  - a failed follow-up keeps the Recruiter output, and Regenerate fixes it;
  - old sessions load unchanged.
- `python -m py_compile`, `npx vue-tsc -b`, `python scripts/knobs.py --check`,
  and the existing checks (`pipeline_smoke`, `check_replace_file`,
  `check_session_names`, `check_cover_letter_library`).

## Not in this feature
- A shared library for ParseeResume templates.
- Converting existing sessions.
- Workday lint warnings (ALL CAPS, education list items, section order).
- TeX or TXT ParseeResume, and CLI support.
