# 🚧 UNDER CONSTRUCTION 🚧
# STATUS: Mostly Complete

## Issue to solve
Tweaking resumes and cover letters take too long for each new posting.

## Proposed solution
An AI-powered service that dynamically updates resumes with relevant skills and phrasing based on given job descriptions and candidate skills.

## Comparison between similar projects
Many AI resume tools exist (open source and commercial). Typical pattern: extract your info, discard your formatting, and generate the document in their pre-made templates. Resumate is built around a different idea: **keeping your template**. So you rewrite only designated placeholders. And also, for privacy, you can *choose* what **NOT** to send to remote LLM call and inject sensitive fields locally afterwards.

| | **Resumate** | Typical OSS / SaaS resume AI |
|---|---|---|
| **Template** | You bring your own `.docx`, `.tex`, or `.txt` | Tool-owned HTML, Typst, or form UI |
| **What the LLM edits** | Resume placeholder values; the user's template is retained. Cover letters also support DOCX table rows | Whole resume content (often from scratch) |
| **Output formats** | docx, tex --> PDF, txt from one pipeline | Typically PDF-only |
| **Sensitive data** | `sensitive_fields.json` never sent to the LLM | Contact info usually goes through the model/API |
| **Rewrite control** | `MOD_DEG` (5 levels) + `--faux` | Depends tbh |
| **Page limit (docx/tex)** | Post-render checks + focused page-fit edits using measured layout | Rare; Rescume uses Typst-only auto-fit; HR-Breaker relies on fixed HTML layout |

## How to Run

### Installation

#### Prereqs
Make sure to have:
- Python 3.11+
- Node.js 18+ / npm
- LibreOffice (on PATH) - required page-count checks
- pdflatex - required for .tex -> PDF rendering
- Ollama (optional) - for local LLM inference

- python packages in project-root/requirements.txt (use a project venv; `scripts/app.py`, `npm start`, `npm run dev` and `scripts/check_all.py` auto-resolve `.venv` / `.resumate-python` via `scripts/_venv.py`, so manual activation is only needed for direct CLI calls)
    > pip install -r requirements.txt

- node deps (root+frontend)
    > npm install

    > npm install --prefix frontend/resumate-webapp

- Configure your LLM API keys by editing `backend/llm_integration/AI_API/.env`.
  Only the providers you use need keys:
  `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`,
  `DEEPSEEK_API_KEY`, `XAI_API_KEY`, `MOONSHOT_API_KEY`.

### Option 1: GUI
From project root, **serve mode** (recommended for day-to-day use — single FastAPI process serving the pre-built UI and `/api`, auto-rebuilds `frontend/resumate-webapp/dist/` only when frontend files change, auto-resolves the project venv):
> python scripts/app.py

(or `npm start`; pass `--open` to open the browser when ready, `--build` to force a frontend rebuild, or `--port <n>` / `RESUMATE_PORT` to override the port.)

App:    http://127.0.0.1:18420

For **dev mode** with backend auto-reload and Vite HMR (waits for `/api/health` before starting Vite):
> python scripts/app.py --dev

(or `npm run dev`)

API:    http://127.0.0.1:8000
UI:     http://localhost:5173

Each session gets a unique name, taken from the uploaded file name. If another session already has that name, you are asked for a new one (or click **Generate** to add the date and time). Use the pencil next to a saved session to rename it; older sessions that share a name are tagged **duplicate name** until you rename one. Click the star next to a saved session to pin it above unstarred sessions. A filled star marks a pinned session, and clicking it again removes the star. Stars are saved across reloads. Use the up arrow in the upload box's top-right corner to collapse it and the saved-session list together. The compact **Upload · Saved sessions** row has a down arrow to bring both back. The panel starts expanded every time the app opens.

Need a small fix in your resume or cover letter after marking it up? Edit the file in Word (or your editor), then use **Replace file…** (next to the session name for the resume; in the Cover Letter panel, choose **Keep placeholders**). Placeholders carry over wherever the text still matches, including edits inside a placeholder; a summary says what changed and offers **Undo replace**. Any placeholder whose text changed too much waits in a **Needs re-marking** list: select its new text and pick it under **Attach to…**. Tailoring stays disabled while a sensitive one is waiting.

In a `.docx`, text in headers, footers and text boxes isn't shown in the viewer, so it can't be marked. It is kept in your output exactly as it is and is never sent to the LLM; the viewer shows a short note when the document has any.

#### Tailoring and page-fit edits

The first resume call does the content work: it uses your resume, Additional Candidate Context (ACC), the job posting, and the rewrite controls. A page limit is a soft target at this stage. The webapp does not pre-render the original resume or impose character budgets before this call.

Long postings first pass through a declutter call that removes pay, benefits and application/legal boilerplate while keeping the role and company text. This runs on the resume retry model. Earlier outputs in the same session cache the result for the exact same posting; short postings skip the call, and a failed or suspiciously short result falls back to the raw posting.

After rendering, a resume that exceeds its page target gets an automatic page-fit run of up to three shortening passes. You can request another run from the output panel. These calls get the current values, resume skeleton, measured layout, target role/company, tailoring summary and key words to preserve. They do not receive the ACC or job posting. Keys containing `_role` or `_url` are locked during these edits. TXT has no page-limit processing.

Each pass measures how much content sits past the target page and plans the fewest, cheapest edits expected to recover it: usually bullets and paragraphs with only one or two words on their last line, each shortened by about the characters needed to lose one rendered line. The retry model may edit only those planned values. The app re-renders, checks which edits really lost a line, and plans again if it still overflows. Once it fits, it undoes edits one at a time (biggest cuts first) and keeps each undo whose render still fits, so only the edits the page needs survive. The automatic run only shortens. A manual retry may remove at most one known standalone bullet, while leaving at least one substantive bullet in each entry. Unknown layouts, partial bullet selections and bullets inside nested DOCX tables cannot authorize deletion. If a missing page count cannot be measured, deletion stays disabled. The initial tailoring call also guards against blank values, unsafe removals and empty entries.

If an edit loses a key word that was present before, an optional repair tries to restore it without lengthening values or deleting content; that repair also has to pass the page check. The app does not force a minimum number of deletions or cut an extra line as a margin.

Four model choices are remembered per session:

- **Resume model** and **retry model** in the top bar. The retry model handles posting declutter, resume page-fit edits and keyword repair; its default is the resume model.
- **CL model** and **CL retry model** in the Cover Letter panel. The CL model defaults to the model that produced the selected resume output, and CL retries default to that CL model.

**Additional Instructions** are saved with the session and apply to resume generation and page-fit edits. **Final Instructions** apply to those resume calls too, take precedence when they conflict, and are cleared when you switch sessions. The cover letter has its own saved **Cover letter instructions** box. Sensitive placeholder values you edit are also saved with the session and filled in locally. Known sensitive values in the ACC are replaced with `[KEY]` markers before an LLM call.

**Default settings** beside **Faux** clears Job Posting, Final Instructions, and saved Cover Letter Instructions and restores the model choices and tailoring controls to their defaults. **Reset session** beside **Quick label** closes the Output pane, clears those same fields, and restores just Mod Deg and Faux. Each action can remember its confirmation for that session in this browser for 10 days.

**Auto-Generate Cover Letter** starts checked and remembers your choice per session. **Default settings** checks it again.

ACC and Additional Instructions show a small three-dot wave beside their labels while changes are queued or saving. It disappears once saving finishes; a small `!` with a hover hint indicates a failed save.

The Changes tab shows a short summary for each stage, the identified key words (including ones missing from the final placeholder values), and the posting used for tailoring. The Diff tab still compares actual field values against the original or previous stage. The LLM no longer produces a separate per-key `changes_made` list.

#### Cover letters

Generate a cover letter from a tailored resume, either with your own uploaded template or as freeform TXT. Every uploaded cover letter is saved under **Saved cover letters** in the Cover Letter panel, with its placeholders, so other sessions can use it with one click instead of uploading and marking it again. Sessions using the same saved letter share its placeholders (edits apply to all) but keep their own generated letters. Older sessions keep their own copy until you run `python scripts/migrate_cover_letters.py --apply` (run it without `--apply` first to see the plan). The initial call uses the masked tailored resume, the posting used for that resume, its ACC and key words, plus the cover letter's own instructions. Resume Additional/Final Instructions are not sent to cover letters. Uploaded DOCX/TEX letters can receive up to two automatic page-fit edits using the current letter and measured layout, without the ACC or posting.

For voice and style, the app reads `backend/resources/cover_letter_voice.md` on each generation. This personal file is gitignored. If it is missing, unreadable or empty, the app uses `backend/llm_integration/cover_letter_voice_default.md` and recommends adding your own guide. Like the ACC, the guide is scanned for known sensitive values from both documents and those values are replaced with markers before it is sent. The output shows which guide was used. A local phrase check can request one focused repair of flagged wording; em/en dashes and emojis are also cleaned up locally.

In a DOCX cover-letter requirement table, a contiguous block of rows with one tailor placeholder per cell becomes a variable-length row list. The model can write as many or as few rows as needed, preserving the template's row formatting. Other tables retain the existing guarded add/delete/edit actions. The letter's Changes and Diff views show its summaries, table changes and check notes.

#### Two files for ATS autofill (ParseeResume sessions)

Some ATSs, such as Workday's "Autofill with Resume", parse only the first file you upload. Tick **Two files (Recruiter + Parsee)** under the upload box and give two `.docx` files: the **RecruiterResume** people read, and the **ParseeResume** the parser reads (no page limit; it can hold extra sections, parser-friendly wording and more bullets). Each tailor run then makes both files. A ParseeResume placeholder with the same key name as a RecruiterResume one **mirrors** it: it takes the RecruiterResume's first tailored value (before page fitting), and a bullet the first pass removed is removed there too. Page fitting only trims words for space, so a bullet it shortened in the RecruiterResume keeps its fuller wording in the ParseeResume (same facts, more detail for the parser); a bullet a manual retry removes also stays there. Marking the same text in the ParseeResume suggests the matching key, and **Auto-place mirrors** (in the ParseeResume's Placeholders section) replaces all its placeholders with mirrors of the RecruiterResume's, placed approximately where similar text is found, for you to adjust. Tailor-type placeholders that exist only in the ParseeResume are written by one follow-up call that sees the rest of the ParseeResume as read-only, so the two files tell the same story. It may remove one of those bullets when it doesn't fit the posting (only a standalone bullet line, typed "* " bullets included, and never the last bullet of a job or project); the ParseeResume tab lists what it removed. Sensitive values are filled in locally and never sent. A mirror that is tailor in one file and sensitive in the other blocks Tailor. Manual retries change the RecruiterResume only. The Output panel's **ParseeResume** tab has its download, summary, diff and **Regenerate ParseeResume** (for example after the follow-up call failed). Cover letters use the RecruiterResume; Auto-Generate Cover Letter starts off in these sessions. Existing sessions cannot be converted.

Tailoring, page-limit retries and cover-letter generation run in the background, so you can keep editing placeholders while they work. While a run is going, its button turns into a red **Cancel** with the elapsed time. Cancelling frees the UI right away; the request already sent to the LLM still finishes (and is billed), but its result is thrown away. When that late reply arrives, a short popup next to the mute button says it was ignored. A run always uses your placeholders as they were when you clicked, so edits made meanwhile apply to the next run. If you reload the page or switch sessions mid-run, the run keeps going and the app picks it back up when you reopen that session.

The webapp plays the iPhone sound when a resume is ready, including after a manual retry, and the Samsung sound when a cover letter is ready.
Use the speaker button to the left of **Tailor Resume** to mute or unmute both sounds. Muting stops any completion sound already playing and skips loading and playing the MP3s for new completions. The setting lasts until the page is reloaded.

Option to run the above two services separately:
Terminal 1:
> uvicorn backend.api.main:app --reload --reload-dir backend

Terminal 2:
> npm run dev --prefix frontend/resumate-webapp

### Option 2: CLI ONLY

The CLI shares the first-call and page-fit prompts and structural removal guards, but its orchestration has not yet adopted the full webapp rework. It still uses one `--model` for generation and retries and retains an informational pre-render for DOCX/TEX page limits; those baseline metrics are not sent to the first LLM call. The CLI's page-fit edits use the same edit plan, but the verify loop and undoing unneeded edits are webapp-only. Posting declutter, a separate retry-model flag, and keyword preservation/repair in the CLI retry loop remain deferred.

Default (uses all default flags, including `claude/opus-5.6`)
> python -m backend.main

Help:
> python -m backend.main -h

#### LLM models
Keys live in `backend/llm_integration/AI_API/api_scripts/api_gateway.py` (`MODELS`).
CLI `-m` / `--model` and the webapp both default to `claude/opus-5.6` (`DEFAULT_MODEL` in `LLM_CALL.py`).

For adaptive-thinking Claude models, call-specific effort is medium for resume tailoring, high for cover-letter writing, and low for page-fit edits, declutter and repairs. Kimi K3 always thinks; it gets reasoning effort low for those low calls and high otherwise (`KIMI_EFFORT` in `api_gateway.py`), with a 16k output cap retried once at 32k if cut off. Other providers currently ignore this effort override. The settings live in `EFFORT` in `LLM_CALL.py`.

| Key | Provider | Role |
|---|---|---|
| `claude/opus-5.6` | Anthropic | flagship (**default**) |
| `claude/sonnet-5.6` | Anthropic | medium |
| `claude/haiku-5.5` | Anthropic | light |
| `openai/gpt-6.3-astra` | OpenAI | flagship |
| `openai/gpt-6.1-terra` | OpenAI | medium |
| `openai/gpt-6-luna` | OpenAI | light |
| `gemini/gemini-4-carbon` | Gemini | flagship |
| `gemini/gemini-4-argon` | Gemini | efficient reasoning |
| `gemini/gemini-4-neon` | Gemini | medium (paid API tier) |
| `gemini/gemini-helium` | Gemini | light |
| `deepseek/v4-pro` | DeepSeek | flagship |
| `deepseek/v4.1-flash` | DeepSeek | light (V4.1 Flash 1017 via `deepseek-flash`) |
| `xai/grok-4.6` | xAI | flagship |
| `xai/grok-4.3` | xAI | light |
| `kimi/k3.1-pro` | Moonshot / Kimi | flagship |

Saved Opus 5 / 5.5 and Sonnet 5 / 5.5 choices open as their 5.6 counterparts,
and Haiku 4.5 opens as Haiku 5.5.
Saved Astra, Terra and Luna choices open as the versions listed above.
Saved Gemini 3.1 Pro choices open as Gemini 4 Carbon, saved Gemini 3.8 Flash
and Gemini 4 Hydrogen choices open as Gemini Helium, and saved Kimi K2.6
choices open as Kimi K3.1 Pro (K2 retires at the end of December 2026).
Previous CLI keys still work as aliases, including `deepseek/flash` for
`deepseek/v4.1-flash`.

#### Examples:

1. Print usage examples
> python -m backend.main examples

2. Choose model + posting
> python -m backend.main -m claude/sonnet-5.6 -p posting_4.txt

3. High modification degree + faux skills
> python -m backend.main -m deepseek/v4.1-flash -p posting_2.txt --moddeg high --faux

4. Render as LaTeX/PDF
> python -m backend.main -m claude/sonnet-5.6 -p posting_4.txt -f tex

5. Limit to 1 page (retries automatically if exceeded)
> python -m backend.main -m deepseek/v4.1-flash -p posting_2.txt --pages 1

6. 1-page limit, auto-confirm second retry without prompting
> python -m backend.main -m claude/sonnet-5.6 -p posting_1.txt -f tex --pages 1 -y

7. Use a local Ollama model
> python -m backend.main -m ollama/qwen2.5:14b -p posting_1.txt

--------------
#### Debugging

1. Output just a raw LLM stream; no file writes
> python -m backend.main -m claude/sonnet-5.6 -p posting_4.txt -o stream

2. Skip LLM: just render template with original placeholders
> python -m backend.main -n -p posting_3.txt -f doc

### Verification

Focused regression checks are available; there is no comprehensive test suite.
One command runs them all, plus an end-to-end sandbox run (any python works;
it re-runs itself with the project venv, whose path goes in `.resumate-python`):

```bash
python scripts/check_all.py
```

The sandbox (`python scripts/sandbox.py seed`, then `api` + `ui`, or
`tailor <session>`) runs the real app on made-up documents from `fixtures/` in
`sandbox/data`, with a fake LLM or DeepSeek. Every run writes a trace of its
LLM calls and page-fit passes (`python scripts/trace.py latest`).

The individual checks, with the project venv active and frontend dependencies
installed:

```bash
python scripts/pipeline_smoke.py
python scripts/check_visual_line_targets.py
python scripts/check_resume_entries.py
python scripts/check_page_fit_policy.py
python scripts/check_parsee_session.py
node --test scripts/check_frontend_persistence.cjs
python scripts/knobs.py --check
```

The pipeline smoke check uses synthetic documents and a fake LLM by default.
The ParseeResume check does too, in a temporary folder.
The three page-fit checks exercise observed line targets, template-derived
removal safety, edit planning, the verify loop and undo policy with synthetic
inputs; the line-target check also renders a synthetic DOCX through LibreOffice
when it is on PATH.
Add `--live` for a bounded run of at most eight real provider calls; this needs
API keys. The frontend persistence check requires Node 22+ for its test runner
(the app still requires Node 18+). Run `npx vue-tsc -b` inside
`frontend/resumate-webapp` for frontend type checking.

## Documentation

- [AGENTS.md](AGENTS.md): the short brief for AI coding agents.
- `python scripts/knobs.py <word>`: where a setting lives and every copy to keep in sync.
- `python scripts/check_all.py`: every check; its failure messages name the rule that broke.
- [evals/agent-docs/](evals/agent-docs/): why the longer design docs were removed (an ablation eval).
