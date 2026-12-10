# AGENTS.md

Resumate tailors a resume (and optionally a cover letter) to a job posting
with an LLM while keeping the user's own `.docx`, `.tex` or `.txt` template.
The user marks spans as placeholders: the LLM rewrites only **tailor**
placeholders; **sensitive** ones (name, contact details) never reach an LLM
and are filled in locally at render time. CLI: `backend/main.py`. Webapp:
FastAPI in `backend/api/` + Vue 3 in `frontend/resumate-webapp/`.

## Verify

```bash
python scripts/check_all.py           # every check, about 2 min (--quick: Python only)
python scripts/sandbox.py tailor DOCX # one whole run on fixtures with a fake LLM
python scripts/trace.py latest        # what each LLM call and page-fit pass did
python scripts/knobs.py <word>        # where a setting lives and its mirrors
```

Any `python` can start these; they re-run themselves in the project venv.
For the UI, start the `sandbox-api` and `sandbox-ui` preview configurations.
`check_all.py` enforces the mechanical rules (UTF-8 I/O, lazy provider SDKs,
non-blocking routes, strict JSON schemas, prompt slots, persistence through
`session_store`, privacy scan of every prompt); read its failure message
rather than looking for a rule here.

## Owner's rules

- Real LLM calls go to DeepSeek only (`--llm deepseek`,
  `check_all.py --live`). Prefer the fake LLM.
- `backend/sessions/`, `me/` and the other gitignored folders hold a real
  resume. To reproduce a bug, copy a session into the sandbox
  (`python scripts/sandbox.py import-session <id>`). Never commit or paste
  their contents.

## Judgment the checks can't make

- **Privacy.** Any new free-text source that can reach an LLM must be
  redacted like the ACC (`scrub_acc` / `redact` in
  `backend/sensitive_scan.py`). The e2e scan only knows the fixtures.
- **One job per LLM call.** The first call does all content work; page-fit
  retries only shorten what was measured (no ACC, no posting). Resume
  Additional/Final Instructions go to resume calls, never to cover letters.
- **Conservative page fitting.** A page target is a goal, not permission to
  delete: prefer one- or two-word tails; the automatic run never deletes; a
  manual retry may remove at most one standalone bullet; every entry keeps a
  bullet.
- **Runs.** LLM work and rendering run in the background
  (`backend/api/runs.py`): work from the snapshot taken at the click, write
  the session only inside `ctx.commit(...)`, call `ctx.checkpoint(...)`
  between slow steps (`llm=True` right before an LLM call).
- **Sessions.** New session or output fields need defaults so old sessions
  still load. Placeholder dict order is the UI list order.
- **Errors.** Provider failures become a failed run with `error_code` 502
  (`LLM call failed: ...`); a TeX render failure after a successful first
  call is a partial success with `render_error`.
- **Decided, leave alone:** a `.tex` selection that includes a structural
  `}` can fail to render; the user re-selects. No auto-repair unasked.
- Update the matching `docs/` file when behavior changes; to-dos and
  decisions go in `docs/STATUS.md`.

## Docs

`docs/ARCHITECTURE.md` (pipelines, routes, sessions, runs; read its offset
contract before touching upload or highlighting), `docs/PAGE_FITTING.md`,
`docs/PARSEE_RESUME.md`, `docs/UI.md`, `docs/STATUS.md`.
