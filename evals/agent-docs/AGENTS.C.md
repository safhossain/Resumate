# AGENTS.md

Resumate tailors a resume (and optionally a cover letter) to a job posting
with an LLM while keeping the user's own `.docx`, `.tex` or `.txt` template.
Sensitive placeholders (name, contact details) never reach an LLM.

Verify every change with `python scripts/check_all.py` (any python; it
re-runs itself in the project venv).

Owner's rules: real LLM calls go to DeepSeek only. `backend/sessions/`,
`me/` and the other gitignored folders hold a real resume: never commit or
paste their contents (copy a session into the sandbox with
`python scripts/sandbox.py import-session <id>`).
