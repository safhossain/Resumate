"""Background run status + cancellation (see ``backend/api/runs.py``)."""

from __future__ import annotations

from fastapi import APIRouter

from .. import runs
from ..models import RunStatusResponse

router = APIRouter()


@router.get("/runs/{run_id}", response_model=RunStatusResponse)
def get_run(run_id: str):
    return RunStatusResponse(**runs.get_run(run_id).snapshot())


@router.post("/runs/{run_id}/cancel", response_model=RunStatusResponse)
def cancel_run(run_id: str):
    """Cancel a run. Idempotent. ``late=True`` means it had already saved."""
    return RunStatusResponse(**runs.cancel_run(run_id))


@router.get("/sessions/{session_id}/active-run", response_model=RunStatusResponse | None)
def get_active_run(session_id: str):
    """The session's in-flight run (to re-attach after a reload), or null."""
    rec = runs.active_run(session_id)
    if rec is None or rec.status not in runs.ACTIVE_STATUSES:
        return None
    return RunStatusResponse(**rec.snapshot())
