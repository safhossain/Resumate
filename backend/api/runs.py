"""Background runs: resume tailoring, manual retries and cover-letter
generation execute as cancellable jobs instead of long HTTP requests.

Lifecycle (one ``RunRecord`` per run)::

    running --checkpoint--> ... --commit--> committing --> succeeded
       |                                                \\-> failed
       \\--cancel--> cancelled   (thread keeps going until its next
                                  checkpoint, then exits; writes nothing)

Rules:
- One active run per session (replaces the old ``locks.py``). Cancelling
  frees the slot at once, even while the old thread is still finishing.
- Cancellation is cooperative: a run calls ``ctx.checkpoint()`` between
  stages; threads are never killed. An LLM reply that arrives after a
  cancel is dropped at the next checkpoint.
- ``ctx.commit(fn)`` is the only place a run may write to the session. It
  checks for cancellation under the registry lock, so a cancel can never
  slip in between "is it cancelled?" and the write.
- A cancelled or failed run's private folder (``ctx.workdir``) is deleted
  when its thread exits.

In-memory only: assumes the single-process dev server (as the old locks
did). A server restart (``uvicorn --reload``) forgets every run; the
frontend then reports the run as lost.
"""

from __future__ import annotations

import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import HTTPException

# KNOB runs.max_live: max run threads alive at once (active + cancelled ones still finishing)
MAX_LIVE_RUNS = 6

# How long a finished run's record (and result) stays queryable.
_FINISHED_TTL_S = 30 * 60

_KIND_LABEL = {
    "tailor": "resume tailoring",
    "retry": "resume retry",
    "cover_letter": "cover-letter generation",
    "parsee": "ParseeResume regeneration",
}

ACTIVE_STATUSES = ("running", "committing")


class RunCancelled(BaseException):
    """Raised inside a run's thread once the run has been cancelled.

    A ``BaseException`` so the pipelines' broad ``except Exception`` blocks
    (which turn provider errors into 502s) can never swallow it.
    """


@dataclass
class RunRecord:
    run_id: str
    session_id: str
    kind: str
    workdir: Optional[Path] = None
    status: str = "running"
    stage: str = "Starting"
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    result: Optional[dict] = None
    error: Optional[str] = None
    error_code: Optional[int] = None
    thread_alive: bool = True
    cancel_event: threading.Event = field(default_factory=threading.Event)
    # True between a checkpoint(llm=True) and the next checkpoint: the thread
    # is waiting on a provider reply.
    awaiting_llm: bool = False
    # LLM replies this run received (counted at the checkpoint after the call).
    # For a cancelled run, these are the replies that were thrown away.
    llm_replies: int = 0

    def snapshot(self) -> dict:
        end = self.finished_at or time.time()
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "kind": self.kind,
            "status": self.status,
            "stage": self.stage,
            "elapsed_s": round(end - self.created_at, 1),
            "result": self.result,
            "error": self.error,
            "error_code": self.error_code,
            "settled": not self.thread_alive,
            "ignored_replies": self.llm_replies if self.status == "cancelled" else 0,
        }


_RUNS: dict[str, RunRecord] = {}
_ACTIVE: dict[str, str] = {}  # session_id -> run_id of its active run
_LOCK = threading.Lock()


class RunContext:
    """Handed to a run's pipeline function."""

    def __init__(self, rec: RunRecord):
        self._rec = rec

    @property
    def run_id(self) -> str:
        return self._rec.run_id

    @property
    def workdir(self) -> Path:
        assert self._rec.workdir is not None, "run started without a workdir"
        self._rec.workdir.mkdir(parents=True, exist_ok=True)
        return self._rec.workdir

    @property
    def cancelled(self) -> bool:
        return self._rec.cancel_event.is_set()

    def checkpoint(self, stage: str | None = None, *, llm: bool = False) -> None:
        """Stop here if the run was cancelled; otherwise record *stage*.

        Pass ``llm=True`` when the next step is an LLM call, so the checkpoint
        after it can count the reply (and report it as ignored on cancel).
        """
        rec = self._rec
        if rec.awaiting_llm:
            # Reaching any checkpoint after an LLM step means its reply arrived.
            rec.llm_replies += 1
            rec.awaiting_llm = False
        if rec.cancel_event.is_set():
            raise RunCancelled()
        rec.awaiting_llm = llm
        if stage:
            rec.stage = stage

    def commit(self, persist: Callable[[], Any]) -> Any:
        """Run *persist* (the session writes) unless the run was cancelled.

        After this flips the run to ``committing`` a cancel is too late: it
        is answered with the run's current status instead.
        """
        with _LOCK:
            if self._rec.cancel_event.is_set():
                raise RunCancelled()
            self._rec.status = "committing"
            self._rec.stage = "Saving"
        return persist()


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def _gc_locked() -> None:
    now = time.time()
    for rid in [
        rid for rid, r in _RUNS.items()
        if r.finished_at and not r.thread_alive and now - r.finished_at > _FINISHED_TTL_S
    ]:
        del _RUNS[rid]


def _busy_message(rec: RunRecord) -> str:
    return (
        f"A {_KIND_LABEL.get(rec.kind, rec.kind)} run is already in progress for "
        "this session. Cancel it or wait for it to finish."
    )


def ensure_idle(session_id: str) -> None:
    """409 when *session_id* already has an active run (cheap pre-check)."""
    with _LOCK:
        rid = _ACTIVE.get(session_id)
        if rid and _RUNS[rid].status in ACTIVE_STATUSES:
            raise HTTPException(409, _busy_message(_RUNS[rid]))


def start_run(
    session_id: str,
    kind: str,
    fn: Callable[[RunContext], Any],
    *,
    run_id: str,
    workdir: Path | None,
) -> RunRecord:
    """Register a run and start its thread. *fn* returns the run's result
    (a Pydantic model or dict) and must persist only via ``ctx.commit``."""
    with _LOCK:
        _gc_locked()
        rid = _ACTIVE.get(session_id)
        if rid and _RUNS[rid].status in ACTIVE_STATUSES:
            raise HTTPException(409, _busy_message(_RUNS[rid]))
        live = sum(1 for r in _RUNS.values() if r.thread_alive)
        if live >= MAX_LIVE_RUNS:
            raise HTTPException(
                429,
                f"{live} runs are still finishing in the background (cancelled "
                "runs wait for their current LLM call). Try again in a moment.",
            )
        rec = RunRecord(run_id=run_id, session_id=session_id, kind=kind, workdir=workdir)
        _RUNS[run_id] = rec
        _ACTIVE[session_id] = run_id

    thread = threading.Thread(
        target=_worker, args=(rec, fn), name=f"run-{kind}-{run_id}", daemon=True,
    )
    thread.start()
    return rec


def _finish_locked(rec: RunRecord, status: str) -> None:
    rec.status = status
    rec.finished_at = rec.finished_at or time.time()
    if _ACTIVE.get(rec.session_id) == rec.run_id:
        del _ACTIVE[rec.session_id]


def _open_trace(rec: RunRecord):
    """Start this run's trace (``<sessions>/<sid>/traces/<run_id>.jsonl``).
    Each line carries the run's current stage label."""
    from backend import run_trace

    from . import session_store

    path = session_store.SESSIONS_DIR / rec.session_id / "traces" / f"{rec.run_id}.jsonl"
    trace = run_trace.Trace(path, context=lambda: {"run_stage": rec.stage})
    trace.write({"event": "run_start", "kind": rec.kind, "run_id": rec.run_id,
                 "session_id": rec.session_id,
                 "started_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(rec.created_at))})
    return trace, run_trace.start(trace)


def _worker(rec: RunRecord, fn: Callable[[RunContext], Any]) -> None:
    ctx = RunContext(rec)
    trace, trace_token = _open_trace(rec)
    try:
        result = fn(ctx)
        if hasattr(result, "model_dump"):
            result = result.model_dump()
        with _LOCK:
            if rec.status == "committing":
                rec.result = result
                _finish_locked(rec, "succeeded")
            elif rec.status == "running":
                # The pipeline returned without committing: treat as a bug.
                rec.error = "Run finished without saving its result."
                rec.error_code = 500
                _finish_locked(rec, "failed")
    except RunCancelled:
        print(
            f"RUN CANCELLED [{rec.session_id}/{rec.run_id}] {rec.kind} stopped at: "
            f"{rec.stage}; ignored LLM replies: {rec.llm_replies}"
        )
    except Exception as exc:  # noqa: BLE001 - every failure becomes run state
        if isinstance(exc, HTTPException):
            message, code = str(exc.detail), exc.status_code
        else:
            message, code = f"{type(exc).__name__}: {exc}", 500
            traceback.print_exc()
        with _LOCK:
            if rec.status != "cancelled":
                rec.error = message
                rec.error_code = code
                _finish_locked(rec, "failed")
        if rec.status == "failed":
            print(f"RUN FAILED [{rec.session_id}/{rec.run_id}] {rec.kind}: {message}")
    finally:
        trace.write({"event": "run_end", "status": rec.status, "error": rec.error,
                     "error_code": rec.error_code, "llm_replies": rec.llm_replies})
        from backend import run_trace
        run_trace.stop(trace_token)
        with _LOCK:
            rec.thread_alive = False
            discard = rec.status in ("cancelled", "failed")
        if discard and rec.workdir is not None:
            shutil.rmtree(rec.workdir, ignore_errors=True)


def get_run(run_id: str) -> RunRecord:
    with _LOCK:
        rec = _RUNS.get(run_id)
    if rec is None:
        raise HTTPException(
            404, "Run not found (the server may have restarted, which drops runs).",
        )
    return rec


def cancel_run(run_id: str) -> dict:
    """Cancel *run_id*. Idempotent. Returns the run's snapshot plus ``late``
    (True when the run had already started saving or finished)."""
    rec = get_run(run_id)
    with _LOCK:
        late = False
        if rec.status == "running":
            rec.cancel_event.set()
            _finish_locked(rec, "cancelled")
        elif rec.status in ("committing", "succeeded"):
            late = True
        snap = rec.snapshot()
    snap["late"] = late
    if not late and snap["status"] == "cancelled":
        print(f"RUN CANCEL [{rec.session_id}/{rec.run_id}] {rec.kind}")
    return snap


def active_run(session_id: str) -> RunRecord | None:
    with _LOCK:
        rid = _ACTIVE.get(session_id)
        return _RUNS.get(rid) if rid else None


def active_kind(session_id: str) -> str | None:
    rec = active_run(session_id)
    return rec.kind if rec and rec.status in ACTIVE_STATUSES else None


def cancel_session_runs(session_id: str) -> None:
    """Cancel every running run of *session_id* (e.g. before deleting it)."""
    with _LOCK:
        ids = [r.run_id for r in _RUNS.values()
               if r.session_id == session_id and r.status == "running"]
    for rid in ids:
        cancel_run(rid)


def wait_for_session_threads(session_id: str, timeout_s: float = 0.0) -> bool:
    """True when no thread of *session_id* is alive (polls up to *timeout_s*)."""
    deadline = time.time() + timeout_s
    while True:
        with _LOCK:
            alive = any(r.thread_alive for r in _RUNS.values() if r.session_id == session_id)
        if not alive or time.time() >= deadline:
            return not alive
        time.sleep(0.1)
