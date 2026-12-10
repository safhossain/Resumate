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
import re
import threading
import time
import unicodedata
import uuid
import shutil
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

# RESUMATE_DATA_DIR (sandbox / tests) moves both folders under one directory,
# so a test server never touches the real sessions and saved letters.
_DATA_DIR = os.environ.get("RESUMATE_DATA_DIR", "").strip()
# KNOB storage.sessions_dir: where webapp sessions (JSON + files + outputs) live
SESSIONS_DIR = (Path(_DATA_DIR) / "sessions") if _DATA_DIR else Path(__file__).resolve().parent.parent / "sessions"
# KNOB storage.documents_dir: where saved cover letters (the library) live
DOCUMENTS_DIR = (Path(_DATA_DIR) / "documents") if _DATA_DIR else Path(__file__).resolve().parent.parent / "documents"

_LOCKS: dict[str, threading.RLock] = {}
_DOC_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _base_lock(session_id: str) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(session_id)
        if lock is None:
            lock = _LOCKS[session_id] = threading.RLock()
        return lock


def document_lock(document_id: str) -> threading.RLock:
    """The re-entrant lock that serializes access to one library document."""
    with _LOCKS_GUARD:
        lock = _DOC_LOCKS.get(document_id)
        if lock is None:
            lock = _DOC_LOCKS[document_id] = threading.RLock()
        return lock


def _linked_document_id(session_id: str) -> str | None:
    """The library document a session's cover letter links to (raw read)."""
    try:
        with open(_session_file(session_id), encoding="utf-8") as f:
            cl = json.load(f).get("cover_letter")
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return cl.get("document_id") if isinstance(cl, dict) else None


class _SessionLock:
    """A session's lock plus the lock of the library cover letter it links to.

    Sessions that share a cover letter write its placeholders into the same
    document, so a load-modify-save in one session must not interleave with
    one in another. Lock order: session, then document; nothing takes a
    session lock while holding a document lock.
    """

    def __init__(self, session_id: str):
        self._session_id = session_id
        self._held: list[threading.RLock] = []

    def __enter__(self):
        base = _base_lock(self._session_id)
        base.acquire()
        self._held.append(base)
        document_id = _linked_document_id(self._session_id)
        if document_id:
            lock = document_lock(document_id)
            lock.acquire()
            self._held.append(lock)
        return self

    def __exit__(self, *exc) -> bool:
        while self._held:
            self._held.pop().release()
        return False


def session_lock(session_id: str) -> _SessionLock:
    """Context manager serializing all access to one session's JSON (and to
    the library cover letter it links to). Re-entrant."""
    return _SessionLock(session_id)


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


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    # Windows: os.replace raises PermissionError while something outside this
    # process (an editor, antivirus) briefly holds the file open.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05 * (attempt + 1))


# ── linked cover letters: one view, two files ───────────────────────
#
# A session's cover letter is either embedded (sessions from before the
# library, and freeform-only slots: the whole sub-document lives in
# session.json) or linked: session.json keeps only SESSION_CL_KEYS and the
# document itself (file, placeholders, versions) lives in the library. _load
# merges a linked document in, _save splits it back out, so every caller
# sees one ``cover_letter`` dict either way.

# What stays in the session for a linked cover letter: the link and this
# session's own generated letters.
SESSION_CL_KEYS = ("document_id", "outputs", "stale")
# Shown on the merged view only; never written anywhere.
_DERIVED_CL_KEYS = ("document_name",)
# Library bookkeeping in document.json, kept out of the merged view.
_DOC_META_KEYS = ("document_id", "kind", "name", "created_at", "updated_at")


def _hydrate(data: dict) -> dict:
    cl = data.get("cover_letter")
    if not (isinstance(cl, dict) and cl.get("document_id")):
        return data
    link = {k: cl[k] for k in SESSION_CL_KEYS if k in cl}
    doc = _load_document(cl["document_id"])
    if doc is None:
        # The document was deleted outside the app: keep this session's
        # letters, drop the link (the next save makes that permanent).
        data["cover_letter"] = {
            "uploaded": False, "file_format": "txt", "placeholders": {},
            "outputs": link.get("outputs") or [], "stale": bool(link.get("stale")),
        }
        return data
    fields = {k: v for k, v in doc.items() if k not in _DOC_META_KEYS}
    data["cover_letter"] = {**fields, **link, "document_name": doc.get("name")}
    return data


def _dehydrate(data: dict) -> dict:
    cl = data.get("cover_letter")
    if not (isinstance(cl, dict) and cl.get("document_id")):
        return data
    fields = {k: v for k, v in cl.items() if k not in SESSION_CL_KEYS and k not in _DERIVED_CL_KEYS}
    if fields:
        _update_document_fields(cl["document_id"], fields)
    return {**data, "cover_letter": {k: cl[k] for k in SESSION_CL_KEYS if k in cl}}


def _load(session_id: str) -> dict:
    path = _session_file(session_id)
    if not path.exists():
        raise FileNotFoundError(f"Session {session_id} not found")
    with open(path, encoding="utf-8") as f:
        return _hydrate(json.load(f))


@_locked
def _save(session_id: str, data: dict, *, touch_updated_at: bool = True) -> None:
    if touch_updated_at:
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
    _atomic_write_json(_session_file(session_id), _dehydrate(data))


def run_dir(session_id: str, run_id: str) -> Path:
    """Private working folder of one run: its template snapshot + outputs.

    Committed runs keep it (outputs point into it); cancelled or failed runs
    delete it when their thread exits.
    """
    return _session_dir(session_id) / "runs" / run_id


# ── public helpers ──────────────────────────────────────────────────

# Documents a session can hold. "resume" state lives at the session root
# (original layout, unchanged for backwards compat); "cover_letter" is an
# optional sub-document slot with its own structure/placeholders/hazards;
# "parsee" is the ParseeResume of a Parsee session (docs/PARSEE_RESUME.md).
DOC_KINDS = ("resume", "cover_letter", "parsee")

# Session types. "parsee" sessions hold a RecruiterResume (the root resume)
# and a ParseeResume sub-document; every session saved before this is
# "standard" (no session_type key).
SESSION_TYPES = ("standard", "parsee")

# File-name prefixes of each document's original and generated template.
_DOC_FILE_PREFIX = {
    "resume": ("original", "template"),
    "cover_letter": ("cl_original", "cl_template"),
    "parsee": ("parsee_original", "parsee_template"),
}

# KNOB-MIRROR formats.upload: format -> stored file suffix
_FMT_SUFFIX = {"docx": ".docx", "txt": ".txt", "tex": ".tex"}


def session_type(data: dict) -> str:
    """``"parsee"`` for a Parsee session, ``"standard"`` otherwise."""
    return "parsee" if data.get("session_type") == "parsee" else "standard"


def _doc_root(data: dict, doc: str) -> dict:
    """The dict that holds a document's placeholders/raw_text/etc."""
    if doc == "resume":
        return data
    if doc == "cover_letter":
        cl = data.get("cover_letter")
        if not cl:
            raise KeyError("Session has no cover letter document")
        return cl
    if doc == "parsee":
        parsee = data.get("parsee")
        if not parsee:
            raise KeyError("Session has no ParseeResume document")
        return parsee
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


def _doc_home(session_id: str, root: dict) -> Path:
    """Folder holding a document's files: the library folder for a linked
    cover letter, the session folder otherwise."""
    document_id = root.get("document_id")
    return document_dir(document_id) if document_id else _session_dir(session_id)


@_locked
def original_file_path(session_id: str, doc: str = "resume") -> Path:
    data = _load(session_id)
    root = _doc_root(data, doc)
    suffix = _FMT_SUFFIX.get(root["file_format"], "")
    prefix = _DOC_FILE_PREFIX[doc][0]
    return _doc_home(session_id, root) / f"{prefix}{suffix}"


@_locked
def template_file_path(session_id: str, doc: str = "resume") -> Path:
    data = _load(session_id)
    root = _doc_root(data, doc)
    fmt = root["file_format"]
    prefix = _DOC_FILE_PREFIX[doc][1]
    home = _doc_home(session_id, root)
    if fmt == "docx":
        return home / f"{prefix}.docx"
    if fmt == "txt":
        return home / f"{prefix}.txt.j2"
    if fmt == "tex":
        return home / f"{prefix}.tex.j2"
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
def replace_all_placeholders(session_id: str, placeholders: dict, doc: str = "resume") -> None:
    """Swap *doc*'s whole placeholder set for *placeholders* (auto-place):
    detached placeholders and the last replace summary go too, since their
    keys and review marks describe the old set."""
    data = _load(session_id)
    root = _doc_root(data, doc)
    root["placeholders"] = dict(placeholders)
    root["detached_placeholders"] = []
    root["last_replace"] = None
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
def set_output_parsee(session_id: str, output_id: str, parsee_info: dict) -> None:
    """Replace the ``parsee`` entry of resume output *output_id* (Regenerate
    ParseeResume). KeyError when the output is gone."""
    data = _load(session_id)
    for out in data["outputs"]:
        if out["output_id"] == output_id:
            out["parsee"] = parsee_info
            _save(session_id, data)
            return
    raise KeyError(output_id)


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


# ── document revisions (replace file, keep placeholders) ────────────
#
# Replacing a document's file archives the previous version under
# revisions/<doc>/r<n>/ (its original file + state.json with DOC_STATE_KEYS)
# so Undo can restore it. Placeholders that could not be carried over wait in
# ``detached_placeholders`` until re-attached or discarded.

# The document-level fields a revision replaces (and Undo restores). Session
# fields such as acc, outputs or model_prefs are never part of it.
DOC_STATE_KEYS = (
    "file_format", "original_filename", "rendered_html", "raw_text",
    "document_structure", "placeholders", "detached_placeholders",
    "jinja_hazards", "hidden_hazard_count", "hidden_text_parts", "tex_pdf_url",
    "docx_structure", "template_generated", "revision",
)


@_locked
def incoming_dir(session_id: str, doc: str) -> Path:
    """Where a document's archived versions live: in the library folder for a
    linked cover letter (shared by every session using it)."""
    root = _doc_root(_load(session_id), doc)
    if doc == "cover_letter" and root.get("document_id"):
        return document_dir(root["document_id"]) / "revisions"
    return _session_dir(session_id) / "revisions" / doc


def revision_dir(session_id: str, doc: str, revision: int) -> Path:
    return incoming_dir(session_id, doc) / f"r{revision}"


def _detached_to_placeholder(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in ("position", "after")}


@_locked
def reattach_placeholder(
    session_id: str,
    key: str,
    start_offset: int,
    end_offset: int,
    selected_text: str,
    doc: str = "resume",
) -> dict:
    """Give a detached placeholder a new span and put it back in the list,
    right after the placeholder it used to follow (``after``)."""
    data = _load(session_id)
    root = _doc_root(data, doc)
    detached = root.get("detached_placeholders") or []
    entry = next((d for d in detached if d.get("key") == key), None)
    if entry is None:
        raise KeyError(key)
    ph = _detached_to_placeholder(entry)
    # An unedited copy of the old captured text follows the new text.
    if ph.get("value") is not None and ph["value"] == ph.get("selected_text"):
        ph["value"] = selected_text
    ph.update(start_offset=start_offset, end_offset=end_offset, selected_text=selected_text)

    order = list(root["placeholders"])
    after = entry.get("after")
    index = order.index(after) + 1 if after in order else (0 if after is None else len(order))
    items = list(root["placeholders"].items())
    items.insert(index, (key, ph))
    root["placeholders"] = dict(items)
    root["detached_placeholders"] = [d for d in detached if d.get("key") != key]
    root["template_generated"] = False
    _save(session_id, data)
    return ph


@_locked
def discard_detached(session_id: str, key: str, doc: str = "resume") -> None:
    data = _load(session_id)
    root = _doc_root(data, doc)
    detached = root.get("detached_placeholders") or []
    if not any(d.get("key") == key for d in detached):
        raise KeyError(key)
    root["detached_placeholders"] = [d for d in detached if d.get("key") != key]
    _save(session_id, data)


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
    """Take the cover letter off this session and delete the letters made
    from it. An embedded letter's files go too; a linked one stays in the
    library."""
    clear_cover_letter_artifacts(session_id)  # needs the outputs list, so first
    data = _load(session_id)
    data.pop("cover_letter", None)
    _save(session_id, data)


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


# ── cover-letter library ────────────────────────────────────────────
#
# A saved cover letter lives in DOCUMENTS_DIR/<document_id>/: document.json
# (_DOC_META_KEYS + the same fields as an embedded cover letter), its
# cl_original.* file, a preview cl_template.* and revisions/. Sessions link to
# it (``cover_letter.document_id``); placeholder edits and file replaces made
# from any of them change the one document. Generated letters stay per
# session. Names are unique among saved cover letters (same rules as session
# names).

DOCUMENT_KINDS = ("cover_letter",)

# Guards "is this document name free?" + the write that claims it. Lock
# order: this, then a document lock; never while holding a session lock.
_DOC_NAMES_LOCK = threading.RLock()


class DocumentNameTaken(ValueError):
    """Another saved document of the same kind already uses this name."""


class DocumentInUse(ValueError):
    """The document is still linked from one or more sessions."""

    def __init__(self, sessions: list[dict]):
        self.sessions = sessions
        names = ", ".join(s["name"] for s in sessions)
        super().__init__(f"Still used by {len(sessions)} session(s): {names}")


def document_dir(document_id: str) -> Path:
    return DOCUMENTS_DIR / document_id


def _document_file(document_id: str) -> Path:
    return document_dir(document_id) / "document.json"


def _load_document(document_id: str) -> dict | None:
    with document_lock(document_id):
        try:
            with open(_document_file(document_id), encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None


def _save_document(document_id: str, data: dict) -> None:
    with document_lock(document_id):
        _atomic_write_json(_document_file(document_id), data)


def _update_document_fields(document_id: str, fields: dict) -> None:
    """Write changed cover-letter fields into the library document."""
    with document_lock(document_id):
        doc = _load_document(document_id)
        if doc is None:
            return  # deleted meanwhile; the session drops the link on its next load
        if all(doc.get(k) == v for k, v in fields.items()):
            return
        doc.update(fields)
        doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_document(document_id, doc)


def get_document(document_id: str) -> dict:
    doc = _load_document(document_id)
    if doc is None:
        raise FileNotFoundError(f"Document {document_id} not found")
    return doc


def _iter_documents(kind: str | None = None):
    if not DOCUMENTS_DIR.exists():
        return
    for d in DOCUMENTS_DIR.iterdir():
        doc = _load_document(d.name) if (d / "document.json").exists() else None
        if doc and (kind is None or doc.get("kind") == kind):
            yield doc


def _sessions_linking(document_id: str) -> list[dict]:
    """[{session_id, name}] of sessions whose cover letter links *document_id*."""
    found = []
    if not SESSIONS_DIR.exists():
        return found
    for sdir in SESSIONS_DIR.iterdir():
        sf = sdir / "session.json"
        data = _read_session_file(sf) if sf.exists() else None
        cl = (data or {}).get("cover_letter")
        if isinstance(cl, dict) and cl.get("document_id") == document_id:
            found.append({"session_id": data["session_id"], "name": effective_name(data)})
    return found


def document_name_owner(name: str, kind: str, exclude: str | None = None) -> str | None:
    key = session_name_key(name)
    for doc in _iter_documents(kind):
        if doc["document_id"] != exclude and session_name_key(doc.get("name", "")) == key:
            return doc["document_id"]
    return None


def _free_document_name(base: str, kind: str) -> str:
    """*base*, or *base* (2), (3), ... : the first name no saved document uses."""
    if not document_name_owner(base, kind):
        return base
    n = 2
    while True:
        tail = f" ({n})"
        candidate = base[: SESSION_NAME_MAX - len(tail)].rstrip() + tail
        if not document_name_owner(candidate, kind):
            return candidate
        n += 1


def new_document_id() -> str:
    return uuid.uuid4().hex[:12]


def create_document(
    document_id: str,
    kind: str,
    fields: dict,
    *,
    name: str | None = None,
    fallback_name: str = "Untitled",
) -> dict:
    """Save a new library document whose file is already in its folder.

    *name* is the user's choice (DocumentNameTaken when used); without one
    the document takes *fallback_name*, numbered if needed.
    """
    if kind not in DOCUMENT_KINDS:
        raise ValueError(f"Unknown document kind: {kind!r}")
    now = datetime.now(timezone.utc).isoformat()
    with _DOC_NAMES_LOCK:
        if name is not None:
            final = clean_session_name(name, label="Cover letter name")
            if document_name_owner(final, kind):
                raise DocumentNameTaken(f"A saved cover letter named '{final}' already exists")
        else:
            final = _free_document_name(clean_session_name(fallback_name or "Untitled"), kind)
        doc = {"document_id": document_id, "kind": kind, "name": final,
               "created_at": now, "updated_at": now, **fields}
        _save_document(document_id, doc)
    return doc


def list_documents(kind: str = "cover_letter") -> list[dict]:
    """Library summaries, most recently updated first."""
    out = []
    for doc in _iter_documents(kind):
        out.append({
            "document_id": doc["document_id"],
            "kind": doc["kind"],
            "name": doc.get("name", ""),
            "file_format": doc.get("file_format", ""),
            "original_filename": doc.get("original_filename"),
            "placeholder_count": len(doc.get("placeholders") or {}),
            "created_at": doc.get("created_at", ""),
            "updated_at": doc.get("updated_at", ""),
            "sessions": _sessions_linking(doc["document_id"]),
        })
    out.sort(key=lambda d: d["updated_at"], reverse=True)
    return out


def rename_document(document_id: str, raw_name: str) -> str:
    """Rename a saved document; DocumentNameTaken / ValueError / FileNotFoundError."""
    name = clean_session_name(raw_name, label="Cover letter name")
    with _DOC_NAMES_LOCK:
        doc = get_document(document_id)
        if document_name_owner(name, doc["kind"], exclude=document_id):
            raise DocumentNameTaken(f"A saved cover letter named '{name}' already exists")
        with document_lock(document_id):
            doc = get_document(document_id)
            doc["name"] = name
            _save_document(document_id, doc)
    return name


def delete_document(document_id: str) -> None:
    """Delete a saved document; DocumentInUse while any session links it."""
    get_document(document_id)
    linked = _sessions_linking(document_id)
    if linked:
        raise DocumentInUse(linked)
    with document_lock(document_id):
        shutil.rmtree(document_dir(document_id), ignore_errors=True)


def linked_session_count(document_id: str) -> int:
    return len(_sessions_linking(document_id))


@_locked
def link_cover_letter(session_id: str, document_id: str) -> None:
    """Use a saved cover letter in this session. The session's previous
    letter (and the letters generated from it) are removed from the session;
    a previously linked document stays in the library."""
    doc = get_document(document_id)
    if doc.get("kind") != "cover_letter":
        raise ValueError("That document is not a cover letter")
    clear_cover_letter_artifacts(session_id)
    data = _load(session_id)
    data["cover_letter"] = {"document_id": document_id, "outputs": [], "stale": False}
    _save(session_id, data)


# ── session names ───────────────────────────────────────────────────
#
# A session's name is display-only: folders, paths, runs and URLs all use
# ``session_id``. Names are unique across sessions, compared without case
# and without surrounding or repeated whitespace. Sessions saved before
# names existed have ``name: null``; their effective name is the uploaded
# file name without its extension (``effective_name``), so duplicates among
# them show up without a migration.

# KNOB session.name_max: longest session name accepted (upload + rename)
SESSION_NAME_MAX = 120

# Guards "is this name free?" + the write that claims it, across sessions.
# Lock order: always take this BEFORE any per-session lock, never while
# holding one (``name_owner`` takes per-session locks while holding it).
_NAMES_LOCK = threading.RLock()

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


def names_lock() -> threading.RLock:
    """The lock to hold around a name check and the save that claims it."""
    return _NAMES_LOCK


def clean_session_name(raw: str, *, label: str = "Session name") -> str:
    """Normalize a user-typed name; ValueError when empty or too long."""
    name = unicodedata.normalize("NFC", raw or "")
    name = _SPACES.sub(" ", _CONTROL_CHARS.sub(" ", name)).strip()
    if not name:
        raise ValueError(f"{label} cannot be empty")
    if len(name) > SESSION_NAME_MAX:
        raise ValueError(f"{label} is longer than {SESSION_NAME_MAX} characters")
    return name


def session_name_key(name: str) -> str:
    """Comparison key: names equal under this key count as duplicates."""
    name = unicodedata.normalize("NFC", name or "")
    return _SPACES.sub(" ", name).strip().casefold()


def default_session_name(filename: str) -> str:
    """Auto-name from an uploaded file name: the name without its extension."""
    stem = Path(filename or "").stem.strip()
    return stem[:SESSION_NAME_MAX] or "Untitled"


def effective_name(data: dict) -> str:
    """The saved name, or the auto-name for sessions saved before names."""
    return data.get("name") or default_session_name(data.get("original_filename") or "")


def _read_session_file(sf: Path) -> dict | None:
    with session_lock(sf.parent.name):
        try:
            with open(sf, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None


def name_owner(name: str, exclude: str | None = None) -> str | None:
    """session_id of a session (other than *exclude*) already using *name*."""
    key = session_name_key(name)
    if not SESSIONS_DIR.exists():
        return None
    for sdir in SESSIONS_DIR.iterdir():
        sf = sdir / "session.json"
        if sdir.name == exclude or not sf.exists():
            continue
        data = _read_session_file(sf)
        if data and session_name_key(effective_name(data)) == key:
            return data.get("session_id", sdir.name)
    return None


class SessionNameTaken(ValueError):
    """Another session already uses this name."""


def set_name(session_id: str, raw_name: str) -> str:
    """Rename a session; returns the stored name.

    Raises ``FileNotFoundError`` (no session), ``SessionNameTaken`` (another
    session uses it) or ``ValueError`` (empty / too long). Does not touch
    ``updated_at``: renaming is not an edit that should reorder the list.
    """
    name = clean_session_name(raw_name)
    with _NAMES_LOCK:
        if name_owner(name, exclude=session_id):
            raise SessionNameTaken(f"A session named '{name}' already exists")
        with session_lock(session_id):
            data = _load(session_id)
            data["name"] = name
            _save(session_id, data, touch_updated_at=False)
    return name


def list_sessions() -> list[dict]:
    """Session summaries: starred first, then most recently updated."""
    if not SESSIONS_DIR.exists():
        return []
    sessions: list[dict] = []
    for sdir in SESSIONS_DIR.iterdir():
        sf = sdir / "session.json"
        if not sf.exists():
            continue
        data = _read_session_file(sf)
        if data is None:
            continue
        sessions.append(
            {
                "session_id": data["session_id"],
                "name": effective_name(data),
                "file_format": data["file_format"],
                "original_filename": data["original_filename"],
                "placeholder_count": len(data.get("placeholders", {})),
                "created_at": data["created_at"],
                "updated_at": data["updated_at"],
                "starred": data.get("starred", False),
                "session_type": session_type(data),
            }
        )
    sessions.sort(key=lambda session: session["updated_at"], reverse=True)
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
