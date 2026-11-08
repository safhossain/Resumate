# LLM pipeline rework validation

## Conservative page-fit continuation: Codex + GPT-6

This later continuation changes resume page fitting and structural removal
safety. Local verification is complete. The earlier live-provider and browser
results below describe the earlier implementation, not these changes.

The continuation prioritizes one- or two-word tails in bullets and
paragraphs, uses per-element n-to-n-1 character estimates, and treats all
line estimates as hints rather than deletion quotas. First retries cannot
delete. Later retries allow at most one template-authorized whole-bullet
deletion only with a measured over-target page count, while retaining entry
content. The webapp tries restoring newly deleted bullets after a fitting
candidate; a restoration must also fit after rendering.

Review fixes additionally exclude already-removed keys from retry and
keyword-repair edits; remeasure missing prior page counts without inventing
overflow; exclude partial-token bullets from fixed-survivor counts; and
forbid deletion inside nested DOCX tables unsupported by sentinel cleanup.

Final local checks, after the review fixes:

- `python scripts/check_visual_line_targets.py`: 4 cases passed.
- `python scripts/check_resume_entries.py`: 18 cases passed.
- `python scripts/check_page_fit_policy.py`: 7 cases passed.
- These three scripts passed all 29 focused regression cases.
- `python scripts/pipeline_smoke.py`: the full synthetic offline check passed
  after all review fixes.
  The check needed approved execution outside the Windows sandbox because
  asyncio's localhost socket-pair creation was blocked inside it.
- `python -m py_compile` on all changed/new Python files: passed.
- `python scripts/knobs.py --check`: passed, 69 knobs and 31 mirrors.
- `git diff --check`: passed.

User acceptance on 2026-11-08: the user confirmed that the revised resume
output is much better and that cover-letter writing is also much better.
The user explicitly said no further browser checks are needed for this
continuation.

This is user-reported output-quality validation. No additional agent-run
live LLM or browser check was performed for this continuation; the local
checks do not establish a provider or document-format matrix.

## Earlier pipeline-rework verification (2026-11-08)

Continued by Codex + GPT-6 on 2026-11-08, on
`feature/llm-pipeline-rework`. These results describe the working tree, not a
commit. No changes were committed during this verification.

### Backend checks

- Project-venv `python -m compileall -q backend`: passed.
- Import of `backend.api.main`, HTTPX, and FastAPI TestClient: passed.
- `python scripts/knobs.py --check`: passed, 69 knobs and 31 mirrors.
- `python scripts/pipeline_smoke.py`: passed. This reusable synthetic check
  defaults to a fake provider, real DOCX rendering, and controlled page-count
  responses so the retry branches are deterministic.

The smoke check covers upload and placeholder creation through the API;
model-preference and cover-letter-instruction persistence; sensitive-value
persistence and local rendering; tailoring, automatic and manual page-fit
edits; keyword repair accepted when fitting and rejected when overflowing;
overlong keyword edits rejected locally; locked role edits ignored; and
declutter reuse on the same raw posting.

It also verifies cover-letter generation with a requirement table growing
from two data rows to three, then shrinking to two and one across two page-fit
edits. DOCX files from all three stages are inspected. A flagged headcount
triggers the strip-list repair. Provider-boundary assertions check that
sensitive canaries and hidden DOCX header text are absent, ACC/posting
canaries are absent from retries, and resume-only instructions do not reach
cover-letter calls. The offline voice guide includes an invented sensitive
canary to exercise its redaction.

### Real provider and rendering

The initial default-provider attempt reached Anthropic. Both
`claude/haiku-4.5` decluttering and `claude/opus-5` tailoring were rejected
because the configured account had insufficient credit. Decluttering fell
back to the raw posting, and the tailoring run correctly failed with a 502
and the provider's message. No credit purchase or account change was made.
Successful live behavior of the default Claude model remains unverified.

A bounded alternate-provider run then passed with four successful calls,
all using the existing `openai/gpt-5.6-luna` registry entry:

1. Posting declutter.
2. Initial resume tailoring.
3. Manual resume page-fit edit.
4. Cover-letter template generation, including three requirement-table data rows.

Command:

```powershell
python scripts/pipeline_smoke.py --live --model openai/gpt-5.6-luna --retry-model openai/gpt-5.6-luna --cl-model openai/gpt-5.6-luna
```

The resume rendered as DOCX and measured one page with LibreOffice/PyMuPDF.
The cover letter rendered as DOCX. Its first LibreOffice page check exited
with code 1, leaving the run's `page_info` null. Rechecking that exact file
with the application's page-count helper succeeded at one page; a separate
conversion also succeeded and produced a PDF. The transient conversion
failure was not reproduced, and its cause was not established.

The live tailored values were additionally rendered through the actual
TeX/Jinja handler and pdflatex using a minimal synthetic template. The
resulting PDF measured one page. This checks TeX rendering, not a live
TeX-specific LLM prompt.

No provider matrix was run. Live inputs happened to fit, so automatic
overflow retries, keyword repair, and strip-list repair were exercised by
the deterministic offline check rather than paid live calls. The existing
per-call effort values were passed to the gateway; OpenAI does not currently
consume this override (adaptive Claude models do).

### Isolation and artifacts

All resumes, letters, postings, names, and email addresses were invented.
Each check patches the session root to a new temporary directory before
importing the API app. Personal sessions/templates were not used. The live
voice loader was replaced with the committed generic guide; the personal
guide was not read. Configured credentials were loaded through the normal
gateway and were not printed.

Windows asyncio's localhost socket-pair creation stalled inside the sandbox.
The TestClient checks ran successfully after approved execution outside the
sandbox. This is an execution-environment limitation, not a product fix.

Temporary artifacts retained for this validation:

- Final offline check: `C:\Users\<user>\AppData\Local\Temp\resumate-pipeline-check-htz77nrj`
- Successful live check and synthetic TeX PDF: `C:\Users\<user>\AppData\Local\Temp\resumate-pipeline-check-qeb5g9qi`
- Reconverted live cover-letter PDF: `C:\Users\<user>\AppData\Local\Temp\resumate-letter-pdf-0mzz_7xn`

Each successful smoke run writes a sanitized `summary.json` in its temporary
root, listing call stages, model keys, and page results. Temporary artifacts
are not part of the repository. These checks provide focused regression
coverage for the rework, not a comprehensive security or document-format
test suite.

### Frontend and browser verification

Continued by Codex + GPT-6. `node --test
scripts/check_frontend_persistence.cjs` passed all seven cases, using the
actual Vue/Pinia stores with controlled HTTP responses. The cases cover
immediate edit-to-Tailor, click-time snapshot isolation from later edits,
navigation with pending/in-flight saves, cancellation before run start,
save failure and retry, pagehide keepalive dispatch, ordered model choices,
and immediate edit-to-rename. The regression runner needs Node 22+.

`npm run build --prefix frontend/resumate-webapp` passed both `vue-tsc -b`
and the production Vite build. Vite reports that the pipeline store is both
statically and dynamically imported, so the dynamic import does not create
a separate bundle chunk; this does not fail the build.

Browser checks used the real API and Vite UI on loopback with an isolated
synthetic session directory and a fake provider transport. Real-provider
verification is the separate run documented above. Confirmed in the UI:

- All four model choices and CL instructions restore after reload and
  reopening the session.
- Editing a sensitive value and immediately clicking Tailor renders the
  new value. The API saves it before accepting the run snapshot.
- Initial tailoring and automatic CL generation complete; keyword badges,
  cleaned-posting preview, and the cached-posting status appear.
- The CL tab shows generic-guide guidance, repair notes, a three-data-row
  requirement table, and per-cell diffs including the added row.
- Cancel frees the controls immediately; the late reply is ignored and the
  notice appears. Existing output remains available.
- The toolbar fits both the normal narrow preview (722 px) and a 1440 px
  desktop viewport without document-wide horizontal overflow. The temporary
  desktop viewport override was reset. No browser console errors/warnings
  were captured during the final checks.

Browser verification found and fixed a sensitive-save timing race, ordering
of model-preference saves, toolbar overflow after adding the retry picker,
and outdated instructions/table help text. Sensitive saves are now ordered
and awaited before a run, navigation, or placeholder rename/type/resize/delete.
Normal navigation and run starts wait for acknowledgement. Forced browser
closure with an earlier request still in flight remains best effort, even
with keepalive.

The isolated browser API and Vite processes were stopped after verification;
no fake provider service was left running on the app's normal ports.
Synthetic browser artifacts remain under the gitignored
`backend/sessions/_codex_ui/`. Screenshot:
`C:/Users/<user>/.codex/visualizations/2026/11/08/01a1ba41-ef97-7171-b279-1969086df30d/resumate-rework-desktop.jpg`.

### Completion boundary

README, RECIPES, and AGENTS now describe the rework and focused verification
commands. The gitignored handoff records this continuation. Rule files under
`.cursor/rules/` were deliberately left unchanged as requested in the handoff.
Prompt caching, learning from user edits, and broader CLI parity remain
deferred. The work is ready for review and remains uncommitted.
