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
| **What the LLM edits** | Only placeholder values; layout/fonts/structure stay read-only | Whole resume content (often from scratch) |
| **Output formats** | docx, tex --> PDF, txt from one pipeline | Typically PDF-only |
| **Sensitive data** | `sensitive_fields.json` never sent to the LLM | Contact info usually goes through the model/API |
| **Rewrite control** | `MOD_DEG` (5 levels) + `--faux` | Depends tbh |
| **Page limit (docx/tex)** | Post-render check + retries with char budget + widow targeting | Rare; Rescume uses Typst-only auto-fit; HR-Breaker relies on fixed HTML layout |

## How to Run

### Installation

#### Prereqs
Make sure to have:
- Python 3.11+
- Node.js 18+ / npm
- LibreOffice (on PATH) - required page-count checks
- pdflatex - required for .tex -> PDF rendering
- Ollama (optional) - for local LLM inference

- python packages in project-root/requirements.txt (use a project venv; activate it before `npm run dev` — the `dev` script calls whichever `uvicorn` is on PATH)
    > pip install -r requirements.txt

- node deps (root+frontend)
    > npm install

    > npm install --prefix frontend/resumate-webapp

- Configure your LLM API keys by editing `backend/llm_integration/AI_API/.env`.
  Only the providers you use need keys:
  `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`,
  `DEEPSEEK_API_KEY`, `XAI_API_KEY`, `MOONSHOT_API_KEY`.

### Option 1: GUI
From project root: starts FastAPI + Vue dev server together. Run in terminal:
> npm run dev

API:    http://localhost:8000
UI:     http://localhost:5173

The UI comes up before the API on a cold start; it polls `/api/health` and shows "Loading sessions…" until the backend has finished importing, then loads models + saved sessions automatically.

Click the star next to a saved session to pin it above unstarred sessions. A filled star marks a pinned session, and clicking it again removes the star. Stars are saved across reloads. Use the up arrow in the upload box's top-right corner to collapse it and the saved-session list together. The compact **Upload · Saved sessions** row has a down arrow to bring both back. The panel starts expanded every time the app opens.

In a `.docx`, text in headers, footers and text boxes isn't shown in the viewer, so it can't be marked. It is kept in your output exactly as it is and is never sent to the LLM; the viewer shows a short note when the document has any.

Tailoring, page-limit retries and cover-letter generation run in the background, so you can keep editing placeholders while they work. While a run is going, its button turns into a red **Cancel** with the elapsed time. Cancelling frees the UI right away; the request already sent to the LLM still finishes (and is billed), but its result is thrown away. When that late reply arrives, a short popup next to the mute button says it was ignored. A run always uses your placeholders as they were when you clicked, so edits made meanwhile apply to the next run. If you reload the page or switch sessions mid-run, the run keeps going and the app picks it back up when you reopen that session.

The webapp plays the iPhone sound when a resume is ready, including after a manual retry, and the Samsung sound when a cover letter is ready.
Use the speaker button to the left of **Tailor Resume** to mute or unmute both sounds. Muting stops any completion sound already playing and skips loading and playing the MP3s for new completions. The setting lasts until the page is reloaded.

Option to run the above two services separately:
Terminal 1:
> uvicorn backend.api.main:app --reload --reload-dir backend

Terminal 2:
> npm run dev --prefix frontend/resumate-webapp

### Option 2: CLI ONLY
Default (uses all default flags; LLM default is `claude/opus-5`)
> python -m backend.main

Help:
> python -m backend.main -h

#### LLM models
Keys live in `backend/llm_integration/AI_API/api_scripts/api_gateway.py` (`MODELS`).
CLI `-m` / `--model` and the webapp both default to `claude/opus-5` (`DEFAULT_MODEL` in `LLM_CALL.py`).

| Key | Provider | Role |
|---|---|---|
| `claude/opus-5` | Anthropic | flagship (**default**) |
| `claude/sonnet-5` | Anthropic | medium |
| `claude/haiku-4.5` | Anthropic | light |
| `openai/gpt-6-astra` | OpenAI | flagship |
| `openai/gpt-5.6-terra` | OpenAI | medium |
| `openai/gpt-5.6-luna` | OpenAI | light |
| `gemini/gemini-3.1-pro` | Gemini | flagship |
| `gemini/gemini-3.8-flash` | Gemini | light |
| `deepseek/v4-pro` | DeepSeek | flagship |
| `deepseek/flash` | DeepSeek | light |
| `xai/grok-4.6` | xAI | flagship |
| `xai/grok-4.3` | xAI | light |
| `kimi/k2.6` | Moonshot / Kimi | light |

#### Examples:

1. Print usage examples
> python -m backend.main examples

2. Choose model + posting
> python -m backend.main -m claude/sonnet-5 -p posting_4.txt

3. High modification degree + faux skills
> python -m backend.main -m deepseek/flash -p posting_2.txt --moddeg high --faux

4. Render as LaTeX/PDF
> python -m backend.main -m claude/sonnet-5 -p posting_4.txt -f tex

5. Limit to 1 page (retries automatically if exceeded)
> python -m backend.main -m deepseek/flash -p posting_2.txt --pages 1

6. 1-page limit, auto-confirm second retry without prompting
> python -m backend.main -m claude/sonnet-5 -p posting_1.txt -f tex --pages 1 -y

7. Use a local Ollama model
> python -m backend.main -m ollama/qwen2.5:14b -p posting_1.txt

--------------
#### Debugging

1. Output just a raw LLM stream; no file writes
> python -m backend.main -m claude/sonnet-5 -p posting_4.txt -o stream

2. Skip LLM: just render template with original placeholders
> python -m backend.main -n -p posting_3.txt -f doc




