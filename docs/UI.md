# Webapp UI behavior

The behavior contract for the Vue frontend (`frontend/resumate-webapp/src/`).
Architecture and API: `docs/ARCHITECTURE.md`.

Layout: top = `TopBar`; left sidebar = `SessionPanel`, `CoverLetterPanel`,
`PlaceholderList`, `JobPostingPanel`; center = `DocumentViewer`; bottom =
`OutputPanel` (once a resume output exists); app root = `FlashToast`.

## Start-up

`App.vue` calls `session.bootstrap()` once: poll `/api/health` with
`waitForApi()` (up to 120 s), then load models, sessions and the voice-guide
status. While waiting the sidebar shows "Loading sessions..."; on failure an
error with **Retry**. Never call `/models` or `/sessions` before the health
check succeeds: Vite is up before uvicorn finishes importing.

## Top bar

- **Model** (resume writing) and **Retry model** (page-fit edits, posting
  declutter, key-word repair; "same as model" by default). Entries read
  `key (tier)`.
- Mod Deg, Faux, Quick label, Pages (default 1; empty = no limit).
- Mute button for completion sounds, then **Tailor Resume**, which becomes a
  red **Cancel** (spinner + elapsed time) during a tailor run. The stage label
  shows beside it at `xl` widths, otherwise only in the tooltip.
- The four model pickers (Model, Retry model, CL model, CL retry model) are
  saved per session (`PATCH /sessions/{id}/model-prefs`) and restored when the
  session opens. A session with no saved choice keeps the current picker. An
  explicitly reset resume model uses the server default.
- **Default settings**, beside **Faux**, clears Job Posting, Final Instructions
  and saved Cover Letter Instructions. It restores the four model choices,
  Mod Deg, Faux, Quick label, both page targets and Auto-Generate Cover Letter
  to their defaults.
- **Reset session**, beside **Quick label**, closes the Output pane, clears
  the same three text fields and restores Mod Deg and Faux. Model choices,
  Quick label, page targets and Auto-Generate Cover Letter keep their current
  values. Each button has its own
  confirmation that can be skipped for that session in this browser for 10 days.
  Hover over either button for a summary of what it resets.

## Sessions (`SessionPanel`)

- The upload box and saved-session list start expanded; the chevron collapses
  both into one row. Collapse state is local to the panel.
- A session row's star toggles `starred` without opening it; starred sessions
  list first, each group most recently updated first. A new upload refreshes
  the list. Hovering a row shows its file name and last update.
- **Session names are unique** (case and extra spaces ignored). A new upload
  is named after its file without the extension. If that name is taken, the
  **Name this session** dialog asks for another: it checks as you type,
  **Generate** adds the local date and time (`_YYYY-MM-DD_HHmm`, then `-2`,
  ...), and **Cancel** creates nothing. A 409 from the server (someone took
  the name meanwhile) reopens the dialog with its message.
- **Rename**: the pencil on a row opens an inline box. Enter saves; Esc,
  click-away or blur cancels. Taken names are refused (409).
- Sessions saved before names were unique can share one; they carry an amber
  **duplicate name** tag until one is renamed. The current-session line shows
  the name, with the file name on hover.
- **Replace file…** on the current-session line swaps in an edited copy of
  the resume (same format) and keeps its placeholders where the text still
  matches. Disabled while a run is going. See "Replacing a file" below.
- **Two files (Recruiter + Parsee)**: a checkbox under the upload box makes a
  ParseeResume session (`docs/PARSEE_RESUME.md`). The box then asks for the
  RecruiterResume (step 1) and the ParseeResume (step 2), both `.docx`;
  **change** picks another RecruiterResume. The name dialog works as usual.
  Parsee sessions carry a violet **Parsee** tag on their row and on the
  current-session line. They start with Auto-Generate Cover Letter off.

## Two documents (`activeDoc`)

Resume always; optional cover letter; in a Parsee session also the
ParseeResume. `session.activeDoc` is `'resume' | 'cover_letter' | 'parsee'`
and components bind to the `active*` computeds. Opening a
session lands on the resume. With a session open, a bar sits above the
document (outside its scroll area, so the scrollbar starts below it): the
document tabs (Resume / Cover Letter once a cover letter is uploaded; in a
Parsee session **Recruiter** / **Parsee** / Cover Letter), the file name,
**Replace file…** while the ParseeResume is shown, and
a **Help** button on the right while the How-to-use pane is minimized. On the
empty start view the minimized pane shows a small floating tab instead.
`CoverLetterPanel` also has "View & mark placeholders".

## Highlights (`DocumentViewer`)

- **Create**: select unmarked text, choose Sensitive or Tailor in the popover
  (optional quick label). Overlaps are refused.
- **Hover**: hand cursor, tooltip (type + key), resize handles at both ends.
- **Left-click** a highlight: scroll its row to the top of the list.
  **Right-click**: delete. Double-click does nothing.
- **Resize**: drag an end; at least 1 char; overlap allowed mid-drag but
  rejected on drop (409) with a revert and a red flash. An unedited sensitive
  value follows the new text.
- Jinja hazards (existing delimiter text in the upload): sticky red banner and
  inline marks. Resume: Tailor disabled. Cover letter: Generate disabled.

## Placeholder list (`PlaceholderList`)

- The bar under the list drags it taller (never shorter than its default;
  up to most of the window height). Double-click resets it. The size is page
  state only: a reload resets it.
- Row click scrolls the highlight into view with a green locate pulse (clicks
  on controls are ignored).
- Rename: Enter commits; Esc, click-away or blur cancels; position kept.
  Reorder: drag the grip.
- Sensitive rows have an editable real value. Edits are saved to the session
  shortly after typing, in order, and are awaited before a run starts, before
  navigation and before a rename/type/resize/delete of that placeholder.
- Reserved keys (e.g. `date_0`) are forced sensitive with a toast and are
  filled with today's date (browser timezone) at generation.
- After a file replace, placeholders whose text changed or moved carry a small
  amber dot until the replace summary is dismissed, and placeholders that lost
  their place sit in a red **Needs re-marking** tray above the list (key, old
  text, discard button). Their keys stay reserved while they wait.
- ParseeResume rows (Parsee session, Parsee tab): a teal **mirrors** badge
  (same key as a RecruiterResume placeholder: takes its first-pass value, so
  a bullet that page fitting later trimmed in the RecruiterResume reads
  longer in the ParseeResume), a
  violet **Parsee-only** badge (written by the follow-up call when tailor), or
  a red **type mismatch** badge and ring (same key, other type: Tailor is
  disabled with the reason). An amber **text differs** tag means the mirror's
  marked text differs from the RecruiterResume's. A mirrored sensitive row
  shows a note instead of a value field: it gets the RecruiterResume's value.
- **Auto-place mirrors** (ParseeResume tab, next to the Placeholders title;
  the section shows even with no placeholders): after a confirmation that
  always appears, it deletes every ParseeResume placeholder (Parsee-only and
  needs-re-marking ones too) and places a mirror of each RecruiterResume
  placeholder, sensitive included, where similar text is found. A toast
  lists the keys it could not place. Placement is approximate; the rest is
  manual. It cannot be undone.

## Job posting panel (`JobPostingPanel`)

- Job Posting, ACC, **Additional Instructions** (saved; every resume call,
  retries included) and **Final Instructions** (this run only, appended last,
  wins on conflict, cleared on session switch). Neither instruction box is
  sent to cover letters.
- ACC and instruction boxes autosave after a pause and flush on blur, before
  runs and before navigation.
- ACC and Additional Instructions show a subtle three-dot wave beside their
  labels while edits are queued or saving. The dots disappear after the save
  is acknowledged; a failed save shows a small `!` with a retry hint on hover.
  Reduced-motion preferences use still dots.

## Cover letter panel (`CoverLetterPanel`)

- No upload: Generate later writes a freeform `.txt` letter.
- Uploaded: format badge, the saved letter's name (file name on hover),
  hazard note, view/mark, Replace, remove, CL Pages (docx/tex only). When
  other sessions use the same saved letter, a teal note says how many and that
  placeholder edits and file replaces apply there too. **✕** removes the letter
  from this session (and the letters generated here); a saved letter stays in
  the library. **Replace file…** opens a dialog: **Keep placeholders**
  (recommended: an edited copy of the same letter and format, see "Replacing a
  file"; sessions sharing it get the new file too) or **Start fresh** (upload a
  different letter: saved as a new letter and used here, the current one stays
  saved, this session's generated letters are cleared).
- **Saved cover letters (n)**: a collapsible list (collapsed by default,
  shown once any letter is saved) styled like Saved sessions. Every uploaded
  letter is saved here. Click a row to use that letter in this session (a
  confirm appears when that would remove this session's current letter or its
  generated letters); the one in use is highlighted with an **in use** tag.
  Hover shows the file and which sessions use it. The pencil renames inline
  (unique names; Enter saves, Esc/blur cancels); **✕** deletes, only when no
  session uses it.
- **CL model** ("resume's model" by default) and **CL retry model** ("same as
  CL model"; disabled for unpaged letters).
- **Cover letter instructions**: saved with the session, sent only to letter
  calls.
- **Auto-Generate Cover Letter**: start a letter after each successful resume
  output; skipped when the resume output has a `render_error`. Checked by
  default, saved per session and restored when that session reopens.
  **Default settings** checks it again and saves the reset.

## Replacing a file

- Placeholders are carried over by comparing the old and new text: unchanged
  ones keep their text; ones whose text was edited inside (still similar)
  take the new text; ones whose text moved elsewhere are re-attached there;
  the rest need re-marking. A sensitive value you never edited follows its new
  text; a value you typed is kept.
- A blue summary above the document says how many of each, with **Show what
  changed** (old and new text), **Undo replace** (back to the previous file
  and placeholders; later placeholder changes are lost) and dismiss.
- To re-mark: select the new text and pick the placeholder in **Attach to…**
  at the end of the selection popover. It returns to its old place in the
  list with its key, type and value.
- While a **sensitive** placeholder is waiting, **Tailor Resume** (resume) or
  **Generate Cover Letter** (either document) is disabled with the reason in
  its tooltip: its text may have changed, so it could otherwise reach the LLM
  unmarked. Attach or discard it first.
- Earlier outputs keep working: retries and cover letters from outputs made
  before the replace use the file they were made from.

## Runs

- Only one run per session. While a tailor runs, Tailor is Cancel; while a
  manual retry runs, the Output panel's retry button becomes **Cancel retry
  (stage... m:ss)**; while a letter runs, the letter button becomes **Cancel
  cover letter (...)**. Other run buttons are disabled meanwhile.
  If the Output pane is closed, the top bar shows Cancel for the active run.
- Cancel frees the UI at once and keeps the previous output. If the run had
  already saved (`late`), an amber toast says the result is in the session
  history but not shown.
- Editing (highlights, values, boxes) stays allowed during a run; the run
  uses the state captured at the click.
- After a cancel the store watches the run (every 2 s, up to 15 min). If its
  LLM reply arrives and is thrown away, an amber pill appears just left of the
  mute button for 8 s (click dismisses).
- Session switch or Home detaches without cancelling; reopening the session
  (or reloading) re-attaches. A lost run (API restarted, 404, or 10 failed
  polls) shows "Lost track of the run".

## Output panel (`OutputPanel`)

- Resume tabs: **Output**, **Changes Made**, **Diff**, and **Cover Letter**.
  The panel is resizable by dragging its top edge.
- **Changes Made**: the identified key words (blue = in the final resume,
  amber = missing), a toggle showing the job posting as the LLM saw it with
  its declutter status, then one entry per stage with its summary (legacy
  per-key text only for older outputs).
- **Diff**: stage selector and vs Original / vs Previous toggle.
- Page badge, retry number, and **Retry (page limit)** when still over target.
- `render_error`: short red badge plus a red "PDF render failed" banner in
  the Output body with the full message and Likely brace culprits; Changes and
  Diff still work.
- LLM failures: error toast `502: LLM call failed: ...`; no partial output.
- **Cover Letter tab**: always available once a resume output exists.
  Generate / Regenerate sits inside the pane to the left of the Output /
  Changes / Diff subtabs (marked stale when a newer resume output exists);
  the panel header no longer holds that button. Without a personal voice
  guide, a collapsible note recommends one and explains how to make it and
  where to save it (`backend/resources/cover_letter_voice.md`); it also shows
  before any letter exists. With a letter: models used, which voice guide,
  local check notes (e.g. a voice-rule repair), table actions, and those
  subtabs.
- **ParseeResume tab** (Parsee sessions, when the output has a ParseeResume):
  **Regenerate ParseeResume** (Cancel while it runs; highlighted after a
  failure), **Download .docx**, the follow-up call's summary, mirrored vs
  written keys, the bullets it **removed for this posting** (if any), a diff
  of written and removed keys (removed ones tagged **removed**) and a
  preview. A failed
  ParseeResume shows a red **failed** tag on the tab and its error in the
  pane; the RecruiterResume output is unaffected. Manual retries keep the
  ParseeResume as is, including a bullet the retry removed from the
  RecruiterResume.
- Completion sounds: iPhone sound for a resume output, Samsung sound for a
  letter. The mute choice is page state (unmuted on reload).

## Styles (`src/style.css`)

`.placeholder-tailor-inline` (blue), `.placeholder-sensitive-inline` (gold),
`.jinja-hazard-inline` (red), `.ph-resize-handle`, `.ph-flash-error` (red),
`.ph-flash-locate` (green, distinct from both placeholder colors).
