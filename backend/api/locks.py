"""Per-session run bookkeeping: resume tailoring and cover-letter generation
must never run concurrently for the same session (two-way blocking).

The frontend greys out the conflicting buttons; this is the server-side
backstop. In-memory only — a single-process dev server is the deployment
model for this personal tool.
"""

from __future__ import annotations

from contextlib import contextmanager

from fastapi import HTTPException

# session_id -> "resume" | "cover_letter"
_ACTIVE: dict[str, str] = {}

_LABEL = {
    "resume": "resume tailoring",
    "cover_letter": "cover-letter generation",
}


@contextmanager
def session_run(session_id: str, kind: str):
    """Mark *session_id* as running *kind*; 409 if anything is already running."""
    current = _ACTIVE.get(session_id)
    if current is not None:
        raise HTTPException(
            409,
            f"A {_LABEL.get(current, current)} run is already in progress for "
            "this session. Wait for it to finish.",
        )
    _ACTIVE[session_id] = kind
    try:
        yield
    finally:
        _ACTIVE.pop(session_id, None)


def locked_endpoint(kind: str):
    """Decorator: hold the session run-lock for the duration of an endpoint.

    Must be applied *below* the FastAPI route decorator, on an async endpoint
    whose first argument is a request model with a ``session_id`` field.
    """
    import functools

    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(req, *args, **kwargs):
            with session_run(req.session_id, kind):
                return await fn(req, *args, **kwargs)

        return wrapper

    return deco


def active_run_kind(session_id: str) -> str | None:
    """Return the in-flight run kind for *session_id*, or ``None``."""
    return _ACTIVE.get(session_id)
