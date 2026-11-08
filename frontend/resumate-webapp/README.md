# Resumate webapp (frontend)

Vue 3 + TypeScript + Pinia + Tailwind 4, built with Vite. It talks to the
FastAPI backend in `backend/api/` through the Vite proxy (`/api` ->
`http://127.0.0.1:8000`).

Run both together from the repo root with `npm run dev` (activate the project
venv first); see the root [`README.md`](../../README.md). Type-check with
`npx vue-tsc -b` in this folder.

## Where things live

- `src/api/client.ts`: typed fetch client (sessions, placeholders, runs).
- `src/stores/session.ts`: the open session, its placeholders and the active
  document (resume or cover letter). It also loads saved sessions and saves
  star changes through the API.
- `src/stores/pipeline.ts`: model and run settings, plus the one run this tab
  follows (`activeRun`): start, poll, cancel, re-attach, and the "cancelled
  reply ignored" popup.
- `src/components/`: `TopBar` (settings, Tailor / Cancel, mute),
  `DocumentViewer` (highlighting), `PlaceholderList`,
  `SessionPanel` (collapsible upload and saved sessions, star controls),
  `CoverLetterPanel`, `JobPostingPanel`, `OutputPanel`, `FlashToast`.

Design notes for agents: [`AGENTS.md`](../../AGENTS.md) and
`.cursor/rules/webapp-*.mdc`.
