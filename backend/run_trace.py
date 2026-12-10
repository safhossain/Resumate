"""Per-run trace: one JSON line per LLM call and pipeline event.

``backend/api/runs.py`` opens a trace for every background run at
``<sessions>/<session_id>/traces/<run_id>.jsonl`` (outside the run folder, so
a failed or cancelled run keeps its trace). The LLM gateway records each call
(stage, model, the prompt exactly as sent, the reply, timing, errors) and the
pipelines record their own decisions with ``event(...)`` (page-fit plans,
page counts, undo results).

Privacy: prompts are recorded as sent, so a trace holds nothing a provider
did not already receive (sensitive values are already ``[KEY]`` markers or
tokens). Traces live inside the gitignored sessions folder.

Read traces with ``python scripts/trace.py``. Replay one with
``RESUMATE_LLM_MODE=replay:<path>`` (see ``backend/llm_integration/sandbox_llm.py``).
"""

from __future__ import annotations

import json
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Optional

_SINK: ContextVar[Optional["Trace"]] = ContextVar("resumate_run_trace", default=None)


def _jsonable(value: Any) -> Any:
    """Best-effort conversion (enums, paths, dataclasses) for json.dumps."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "__dataclass_fields__"):
        return {k: _jsonable(getattr(value, k)) for k in value.__dataclass_fields__}
    return str(value)


class Trace:
    """Appends JSON lines to one file; safe across the run's helper threads."""

    def __init__(self, path: Path, context: Callable[[], dict] | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._context = context
        self._lock = threading.Lock()
        self._t0 = time.time()

    def write(self, record: dict) -> None:
        line = {"t": round(time.time() - self._t0, 3), **(self._context() if self._context else {}),
                **record}
        text = json.dumps(line, ensure_ascii=False, default=_jsonable)
        try:
            with self._lock, open(self.path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as exc:  # tracing must never fail a run
            print(f"TRACE WRITE FAILED [{self.path}]: {exc}")


def start(trace: Trace):
    """Make *trace* current for this thread; returns a token for ``stop``."""
    return _SINK.set(trace)


def stop(token) -> None:
    _SINK.reset(token)


def current() -> Optional[Trace]:
    return _SINK.get()


def event(kind: str, **data: Any) -> None:
    """Record a pipeline event in the current run's trace (no-op outside a run)."""
    trace = _SINK.get()
    if trace is not None:
        trace.write({"event": kind, **data})
