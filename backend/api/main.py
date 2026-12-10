"""FastAPI application — launch with:  uvicorn backend.api.main:app --reload"""

from dotenv import load_dotenv
from pathlib import Path

# Load the .env that lives alongside the AI API scripts — works regardless of
# where uvicorn is launched from.
# KNOB env.file: where API keys are loaded from: backend/llm_integration/AI_API/.env
_env_file = Path(__file__).resolve().parent.parent / "llm_integration" / "AI_API" / ".env"
load_dotenv(_env_file)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend import loading_spinner
from .routers import (
    upload, placeholders, tailor, sessions, output, cover_letter, runs, replace_file, documents,
    parsee,
)
from . import session_store

# Runs execute on parallel background threads; console spinners would
# garble each other (they stay on for the CLI).
loading_spinner.ENABLED = False

app = FastAPI(title="Resumate API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    # KNOB-MIRROR dev.ports: UI origins allowed by CORS
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://localhost:5190",  # sandbox UI (scripts/sandbox.py ui)
        "http://127.0.0.1:5190",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(upload.router, prefix="/api", tags=["upload"])
app.include_router(placeholders.router, prefix="/api", tags=["placeholders"])
app.include_router(tailor.router, prefix="/api", tags=["tailor"])
app.include_router(sessions.router, prefix="/api", tags=["sessions"])
app.include_router(output.router, prefix="/api", tags=["output"])
app.include_router(cover_letter.router, prefix="/api", tags=["cover-letter"])
app.include_router(runs.router, prefix="/api", tags=["runs"])
app.include_router(replace_file.router, prefix="/api", tags=["replace-file"])
app.include_router(documents.router, prefix="/api", tags=["documents"])
app.include_router(parsee.router, prefix="/api", tags=["parsee"])

# Serve session artefacts (PDF previews, etc.) as static files
_sessions_dir = session_store.SESSIONS_DIR
_sessions_dir.mkdir(parents=True, exist_ok=True)
app.mount(
    "/api/static/sessions",
    StaticFiles(directory=str(_sessions_dir)),
    name="session_static",
)


@app.get("/api/health")
async def health():
    return {"status": "ok"}
