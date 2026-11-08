"""Thin persistence layer: read/write backend/sessions/{id}/session.json.

Concurrency: tailor / cover-letter runs execute on background threads
(``backend/api/runs.py``) while the user keeps editing, so every public
function here holds a per-session re-entrant lock around its whole
load -> modify -> save, and ``_save`` writes atomically (temp file +
``os.replace``). Reads take the lock too: on Windows ``os.replace`` fails
while another handle has the file open.
"""

from __future__ import annotations

import functools
import json
import os
import threading
import time
import uuid
import shutil
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

# KNOB storage.sessions_dir: where webapp sessions (JSON + files + outputs) live
SESSIONS_DIR = Path(__file__).resolve().parent.parent / "sessions"

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def session_lock(session_id: str) -> threading.RLock:
    """The re-entrant lock that serializes all access to one session's JSON."""
    with _LOCKS_GUARD:
        lock = _LOCKS.get(session_id)
        if lock is None:
            lock = _LOCKS[session_id] = threading.RLock()
        return lock


def _locked(fn):
    """Hold the session's lock (first positional arg) for the whole call."""

    @functools.wraps(fn)
    def wrapper(session_id: str, *args, **kwargs):
        with session_lock(session_id):
            return fn(session_id, *args, **kwargs)

    return wrapper


def _session_dir(session_id: str) -> Path:
    return SESSIONS_DIR / session_id


def _session_file(session_id: str) -> Path:
    return _session_dir(session_id) / "session.json"


def _load(session_id: str) -> dict:
    path = _session_file(session_id)
    if not path.exists():
        raise FileNotFoundError(f"Session {session_id} not found")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@_locked
def _save(session_id: str, data: dict, *, touch_updated_at: bool = True) -> None:
    if touch_updated_at:
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
    path = _session_file(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    # Windows: os.replace raises PermissionError while something outside this
    # process (an editor, antivirus) briefly holds session.json open.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05 * (attempt + 1))


def run_dir(session_id: str, run_id: str) -> Path:
    """Private working folder of one run: its template snapshot + outputs.

    Committed runs keep it (outputs point into it); cancelled or failed runs
    delete it when their thread exits.
    """
    return _session_dir(session_id) / "runs" / run_id


# ── public helpers ──────────────────────────────────────────────────

# Documents a session can hold. "resume" state lives at the session root
# (original layout, unchanged for backwards compat); "cover_letter" is an
# optional sub-document slot with its own structure/placeholders/hazards.
DOC_KINDS = ("resume", "cover_letter")

# KNOB-MIRROR formats.upload: format -> stored file suffix
_FMT_SUFFIX = {"docx": ".docx", "txt": ".txt", "tex": ".tex"}


def _doc_root(data: dict, doc: str) -> dict:
    """The dict that holds a document's placeholders/raw_text/etc."""
    if doc == "resume":
        return data
    if doc == "cover_letter":
        cl = data.get("cover_letter")
        if not cl:
            raise KeyError("Session has no cover letter document")
        return cl
    raise ValueError(f"Unknown doc kind: {doc!r}")


@_locked
def get_session(session_id: str) -> dict:
    return _load(session_id)


@_locked
def update_session(session_id: str, updates: dict) -> dict:
    data = _load(session_id)
    data.update(updates)
    _save(session_id, data)
    return data


@_locked
def set_starred(session_id: str, starred: bool) -> None:
    data = _load(session_id)
    data["starred"] = starred
    _save(session_id, data, touch_updated_at=False)


@_locked
def original_file_path(session_id: str, doc: str = "resume") -> Path:
    data = _load(session_id)
    root = _doc_root(data, doc)
    suffix = _FMT_SUFFIX.get(root["file_format"], "")
    prefix = "original" if doc == "resume" else "cl_original"
    return _session_dir(session_id) / f"{prefix}{suffix}"


@_locked
def template_file_path(session_id: str, doc: str = "resume") -> Path:
    data = _load(session_id)
    root = _doc_root(data, doc)
    fmt = root["file_format"]
    prefix = "template" if doc == "resume" else "cl_template"
    if fmt == "docx":
        return _session_dir(session_id) / f"{prefix}.docx"
    if fmt == "txt":
        return _session_dir(session_id) / f"{prefix}.txt.j2"
    if fmt == "tex":
        return _session_dir(session_id) / f"{prefix}.tex.j2"
    raise ValueError(f"Unknown format: {fmt}")


def output_dir(session_id: str) -> Path:
    return _session_dir(session_id) / "outputs"


def cl_output_dir(session_id: str) -> Path:
    """Cover-letter outputs live apart from resume outputs so a failed resume
    retry can never clobber generated cover letters (and vice versa)."""
    return _session_dir(session_id) / "outputs_cl"


@_locked
def add_placeholder(
    session_id: str,
    key: str,
    ptype: str,
    selected_text: str,
    start_offset: int,
    end_offset: int,
    value: Optional[str] = None,
    doc: str = "resume",
) -> dict:
    data = _load(session_id)
    root = _doc_root(data, doc)
    placeholder = {
        "key": key,
        "type": ptype,
        "selected_text": selected_text,
        "start_offset": start_offset,
        "end_offset": end_offset,
        "value": value,
    }
    root["placeholders"][key] = placeholder
    root["template_generated"] = False
    _save(session_id, data)
    return placeholder


@_locked
def rename_placeholder(session_id: str, old_key: str, new_key: str, doc: str = "resume") -> dict:
    data = _load(session_id)
    root = _doc_root(data, doc)
    phs = root["placeholders"]
    if old_key not in phs:
        raise KeyError(old_key)
    if new_key in phs:
        raise ValueError(f"Key '{new_key}' already exists")
    # Rebuild preserving insertion order so a rename keeps its position
    # (a naive pop + reassign would move the entry to the end).
    new_phs: dict = {}
    renamed: dict = {}
    for k, v in phs.items():
        if k == old_key:
            v["key"] = new_key
            new_phs[new_key] = v
            renamed = v
        else:
            new_phs[k] = v
    root["placeholders"] = new_phs
    root["template_generated"] = False
    _save(session_id, data)
    return renamed


@_locked
def resize_placeholder(
    session_id: str,
    key: str,
    start_offset: int,
    end_offset: int,
    selected_text: str,
    value: Optional[str] = None,
    doc: str = "resume",
) -> dict:
    """Update an existing placeholder's offsets + captured text in place.

    ``value`` is written only when not ``None`` so callers can choose to
    leave a custom sensitive value untouched.
    """
    data = _load(session_id)
    root = _doc_root(data, doc)
    phs = root["placeholders"]
    if key not in phs:
        raise KeyError(key)
    ph = phs[key]
    ph["start_offset"] = start_offset
    ph["end_offset"] = end_offset
    ph["selected_text"] = selected_text
    if value is not None:
        ph["value"] = value
    root["template_generated"] = False
    _save(session_id, data)
    return ph


@_locked
def update_placeholder_type(session_id: str, key: str, new_type: str, doc: str = "resume") -> dict:
    data = _load(session_id)
    root = _doc_root(data, doc)
    ph = root["placeholders"].get(key)
    if ph is None:
        raise KeyError(key)
    ph["type"] = new_type
    root["template_generated"] = False
    _save(session_id, data)
    return ph


@_locked
def update_placeholder_value(session_id: str, key: str, value: str, doc: str = "resume") -> dict:
    """Set a placeholder's ``value`` (the real text a sensitive token renders as).

    Tokens in the template don't change, so the template stays valid.
    """
    data = _load(session_id)
    root = _doc_root(data, doc)
    ph = root["placeholders"].get(key)
    if ph is None:
        raise KeyError(key)
    ph["value"] = value
    _save(session_id, data)
    return ph


@_locked
def remove_placeholder(session_id: str, key: str, doc: str = "resume") -> None:
    data = _load(session_id)
    root = _doc_root(data, doc)
    root["placeholders"].pop(key, None)
    root["template_generated"] = False
    _save(session_id, data)


@_locked
def reorder_placeholders(session_id: str, ordered_keys: list[str], doc: str = "resume") -> dict:
    """Rebuild the placeholders dict in *ordered_keys* order.

    Reordering is purely organizational — it does not alter the template
    (token generation sorts by offset), so ``template_generated`` is left
    untouched. Any existing key not present in ``ordered_keys`` is appended
    at the end in its current order as a safety net.
    """
    data = _load(session_id)
    root = _doc_root(data, doc)
    phs = root["placeholders"]
    new_phs: dict = {}
    for k in ordered_keys:
        if k in phs:
            new_phs[k] = phs[k]
    for k, v in phs.items():
        if k not in new_phs:
            new_phs[k] = v
    root["placeholders"] = new_phs
    _save(session_id, data)
    return new_phs


@_locked
def add_output(session_id: str, output_info: dict) -> None:
    data = _load(session_id)
    data["outputs"].append(output_info)
    _save(session_id, data)


@_locked
def get_output(session_id: str, output_id: str) -> Optional[dict]:
    """Find an output by id — searches resume outputs, then cover-letter outputs."""
    data = _load(session_id)
    for out in data["outputs"]:
        if out["output_id"] == output_id:
            return out
    cl = data.get("cover_letter") or {}
    for out in cl.get("outputs", []):
        if out["output_id"] == output_id:
            return out
    return None


# ── cover-letter sub-document ───────────────────────────────────────


@_locked
def set_cover_letter(session_id: str, cl_data: dict) -> dict:
    """Attach (or replace) the cover-letter sub-document on a session."""
    data = _load(session_id)
    data["cover_letter"] = cl_data
    _save(session_id, data)
    return data


@_locked
def clear_cover_letter_artifacts(session_id: str) -> None:
    """Delete on-disk cover-letter source, template, and output files.

    Used before replacing an uploaded cover letter and by ``remove_cover_letter``.
    Does not modify ``session.json``.
    """
    sdir = _session_dir(session_id)
    for f in sdir.glob("cl_original.*"):
        f.unlink(missing_ok=True)
    for f in sdir.glob("cl_template.*"):
        f.unlink(missing_ok=True)
    cl_out = cl_output_dir(session_id)
    if cl_out.exists():
        shutil.rmtree(cl_out, ignore_errors=True)
    # Cover-letter outputs made by runs live in their own run folders.
    try:
        cl = _load(session_id).get("cover_letter") or {}
    except FileNotFoundError:
        cl = {}
    for out in cl.get("outputs", []):
        if out.get("run_dir"):
            shutil.rmtree(out["run_dir"], ignore_errors=True)


@_locked
def remove_cover_letter(session_id: str) -> None:
    """Detach the cover-letter document and delete its files."""
    data = _load(session_id)
    data.pop("cover_letter", None)
    _save(session_id, data)
    clear_cover_letter_artifacts(session_id)


@_locked
def update_cover_letter(session_id: str, updates: dict) -> dict:
    data = _load(session_id)
    cl = data.get("cover_letter")
    if not cl:
        raise KeyError("Session has no cover letter document")
    cl.update(updates)
    _save(session_id, data)
    return data


@_locked
def add_cl_output(session_id: str, output_info: dict) -> None:
    data = _load(session_id)
    cl = data.get("cover_letter")
    if not cl:
        raise KeyError("Session has no cover letter document")
    cl.setdefault("outputs", []).append(output_info)
    # A fresh CL output is by definition not stale.
    cl["stale"] = False
    _save(session_id, data)


@_locked
def mark_cover_letter_stale(session_id: str) -> None:
    """Called after a resume manual retry: any existing CL output no longer
    reflects the latest resume. No-op when there's no CL or no CL output."""
    data = _load(session_id)
    cl = data.get("cover_letter")
    if not cl or not cl.get("outputs"):
        return
    cl["stale"] = True
    _save(session_id, data)


def list_sessions() -> list[dict]:
    if not SESSIONS_DIR.exists():
        return []
    sessions: list[dict] = []
    for sdir in sorted(SESSIONS_DIR.iterdir()):
        sf = sdir / "session.json"
        if not sf.exists():
            continue
        with session_lock(sdir.name):
            with open(sf, encoding="utf-8") as f:
                data = json.load(f)
        sessions.append(
            {
                "session_id": data["session_id"],
                "name": data.get("name"),
                "file_format": data["file_format"],
                "original_filename": data["original_filename"],
                "placeholder_count": len(data.get("placeholders", {})),
                "created_at": data["created_at"],
                "updated_at": data["updated_at"],
                "starred": data.get("starred", False),
            }
        )
    sessions.sort(key=lambda session: not session["starred"])
    return sessions


@_locked
def delete_session(session_id: str) -> None:
    sdir = _session_dir(session_id)
    if not sdir.exists():
        return
    # session.json first: the session is gone even if a file still held open
    # by a finishing run thread blocks the rest of the folder on Windows.
    _session_file(session_id).unlink(missing_ok=True)
    shutil.rmtree(sdir, ignore_errors=True)
