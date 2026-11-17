# Resumate backend

Python core shared by the CLI and the webapp API. Start with the root
[`README.md`](../README.md) (running it) and [`AGENTS.md`](../AGENTS.md)
(repo map, invariants, traps).

## Layout

- `main.py`: CLI entry point (`python -m backend.main -h`).
- `pipeline.py`: helpers shared by the CLI and the API (context building,
  page info, retry selection).
- `llm_integration/`: prompts, JSON schemas and LLM calls (`LLM_CALL.py`,
  `COVER_LETTER_CALL.py`); `AI_API/api_scripts/api_gateway.py` holds the
  `MODELS` registry and the provider handlers.
- `parsers_and_generators/`: per-format handlers for `.docx`, `.tex.j2` and
  `.txt.j2` (escaping, Jinja render, pdflatex, page counting, layout analysis).
- `api/`: FastAPI webapp backend. Tailoring, page-limit retries and
  cover-letter generation run as cancellable background runs
  (`api/runs.py`); session state is read and written only through
  `api/session_store.py`.

`GET /api/sessions` lists starred sessions first, then the most recently
updated. `PATCH /api/sessions/{session_id}/starred` saves the boolean
`starred` flag without changing `updated_at`. Older sessions default to
unstarred. Session names are unique: `POST /api/upload` (optional `name`
form field) and `PATCH /api/sessions/{session_id}/name` answer 409 for a
name another session already uses. Renaming does not change `updated_at`.

## Pipeline

```
{full resume, placeholders, mod_deg, faux, job posting, ACC}
  -> LLM -> {placeholders, changes_made, changes_summary}
  -> format handler (escape, render, REMOVE_BULLETPOINT cleanup)
  -> output file (docx, tex -> PDF, txt)
  -> optional page-limit check and retries (docx, tex)
```

Sensitive placeholders never reach the LLM; they are filled in locally at
render time.

Settings are indexed as knobs: `python scripts/knobs.py <word>` from the repo
root. Multi-file changes are in [`docs/RECIPES.md`](../docs/RECIPES.md).
