"""Replace a document's file while keeping its placeholders, and undo it.

``POST /sessions/{sid}/replace-file?doc=resume|cover_letter|parsee`` takes an edited
copy of the same document (same format). Placeholders are carried over by
diffing the old and new ``raw_text`` (``placeholder_rebase``); the ones that
can't be carried wait in ``detached_placeholders``. The previous file and
document state are archived under ``revisions/<doc>/r<n>/`` for Undo.

Older resume outputs made before runs existed have no template snapshot and
would fall back to the live session; they are frozen to the pre-replace
template first, so retries and cover letters from them behave as before.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile

from backend.parsers_and_generators.placeholder_rebase import rebase_placeholders

from .. import runs, session_store
from ..models import ReplaceFileResponse
from .tailor import write_template
from .upload import (
    _count_hidden_hazards,
    _process_docx,
    _process_lines,
    find_jinja_hazards,
    hidden_text_parts_for,
)

router = APIRouter()

_SUFFIX = {"docx": ".docx", "txt": ".txt", "tex": ".tex"}

# Sessions with a replace or undo in progress (one at a time per session).
_BUSY: set[str] = set()
_BUSY_LOCK = threading.Lock()


class _Busy:
    def __init__(self, session_id: str):
        self.session_id = session_id

    def __enter__(self):
        with _BUSY_LOCK:
            if self.session_id in _BUSY:
                raise HTTPException(409, "This document's file is already being replaced.")
            _BUSY.add(self.session_id)

    def __exit__(self, *exc):
        with _BUSY_LOCK:
            _BUSY.discard(self.session_id)


def _session(session_id: str) -> dict:
    try:
        return session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")


def _view(session: dict, doc: str) -> dict:
    if doc == "resume":
        return session
    if doc == "cover_letter":
        cl = session.get("cover_letter")
        if not cl or not cl.get("uploaded"):
            raise HTTPException(404, "Session has no uploaded cover letter")
        return cl
    if doc == "parsee":
        parsee = session.get("parsee")
        if not parsee:
            raise HTTPException(404, "Session has no ParseeResume")
        return parsee
    raise HTTPException(400, f"Invalid doc: {doc!r}")


def _root(data: dict, doc: str) -> dict:
    """*doc*'s dict inside a freshly loaded session (for the write)."""
    return data if doc == "resume" else data[doc]


def _reject_if_running(session_id: str) -> None:
    if runs.active_kind(session_id):
        raise HTTPException(
            409,
            "A run is in progress for this session. Cancel it or wait for it to "
            "finish before replacing the file.",
        )


def _process(path: Path, fmt: str) -> tuple[str, list[dict], str]:
    if fmt == "docx":
        return _process_docx(path)
    return _process_lines(path, extra_class="tex-line" if fmt == "tex" else "")


def _tex_pdf_url(session_id: str, original: Path) -> str | None:
    """Resume .tex preview PDF, as upload makes it (None when pdflatex fails)."""
    try:
        from backend.parsers_and_generators.tex_to_pdf import gen_pdf

        pdf = gen_pdf(original, original.parent)
        return f"/api/static/sessions/{session_id}/{pdf.name}"
    except Exception:
        return None


def _freeze_legacy_outputs(session_id: str, session: dict, archive: Path) -> tuple[dict, int]:
    """Give pre-run resume outputs a frozen copy of today's template.

    Returns ``({output_id: {template_path, placeholders_snapshot}}, failed)``.
    """
    legacy = [o for o in session.get("outputs") or []
              if not (o.get("template_path") and o.get("placeholders_snapshot") is not None)]
    if not legacy:
        return {}, 0
    template = archive / session_store.template_file_path(session_id, "resume").name
    try:
        write_template(session, session_store.original_file_path(session_id, "resume"), template)
    except Exception as exc:  # the old state can't be templated: leave them as they were
        print(f"REPLACE FILE [{session_id}]: could not freeze {len(legacy)} older output(s): {exc}")
        return {}, len(legacy)
    snap = {"template_path": str(template), "placeholders_snapshot": session["placeholders"]}
    return {o["output_id"]: snap for o in legacy}, 0


@router.post("/sessions/{session_id}/replace-file", response_model=ReplaceFileResponse)
def replace_file(session_id: str, doc: str = "resume", file: UploadFile = File(...)):
    """Replace *doc*'s file with an edited copy and carry its placeholders over."""
    session = _session(session_id)
    view = _view(session, doc)
    fmt = view["file_format"]
    filename = file.filename or f"document{_SUFFIX[fmt]}"
    suffix = Path(filename).suffix.lower()
    if suffix != _SUFFIX[fmt]:
        raise HTTPException(
            400,
            f"The new file must be the same format as the current one ({_SUFFIX[fmt]}). "
            "To switch formats, upload it as a new session"
            + (" or replace the cover letter and start fresh." if doc == "cover_letter" else "."),
        )
    _reject_if_running(session_id)

    # A saved cover letter is shared: one replace at a time per document.
    with _Busy(view.get("document_id") or session_id):
        staging = session_store.incoming_dir(session_id, doc)
        staging.mkdir(parents=True, exist_ok=True)
        incoming = staging / f"incoming{suffix}"
        incoming.write_bytes(file.file.read())
        try:
            return _replace(session_id, session, view, doc, fmt, filename, incoming)
        finally:
            incoming.unlink(missing_ok=True)


def _replace(session_id: str, session: dict, view: dict, doc: str, fmt: str,
             filename: str, incoming: Path) -> ReplaceFileResponse:
    try:
        rendered_html, structure, raw_text = _process(incoming, fmt)
    except Exception as exc:
        raise HTTPException(500, f"Failed to process file: {exc}") from exc

    rebase = rebase_placeholders(view.get("raw_text", ""), raw_text, view["placeholders"])
    revision = int(view.get("revision") or 1)
    archive = session_store.revision_dir(session_id, doc, revision)
    archive.mkdir(parents=True, exist_ok=True)

    frozen, freeze_failed = ({}, 0)
    if doc == "resume":
        frozen, freeze_failed = _freeze_legacy_outputs(session_id, session, archive)

    # Archive the current version before touching anything.
    original = session_store.original_file_path(session_id, doc)
    shutil.copy2(original, archive / original.name)
    state = {k: view.get(k) for k in session_store.DOC_STATE_KEYS}
    state["revision"] = revision
    state["detached_placeholders"] = view.get("detached_placeholders") or []
    (archive / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    hazards = find_jinja_hazards(raw_text, fmt)
    hidden_hazards = _count_hidden_hazards(incoming, raw_text, fmt)
    hidden_parts = hidden_text_parts_for(incoming, fmt)
    os.replace(incoming, original)
    tex_pdf_url = _tex_pdf_url(session_id, original) if (fmt == "tex" and doc == "resume") else None

    report = {
        "doc": doc,
        "revision": revision + 1,
        "original_filename": filename,
        "replaced_at": datetime.now(timezone.utc).isoformat(),
        "counts": rebase.counts,
        "items": [i.as_dict() for i in rebase.items],
        "frozen_outputs": len(frozen),
        "freeze_failed": freeze_failed,
    }
    try:
        with session_store.session_lock(session_id):
            data = session_store.get_session(session_id)
            root = _root(data, doc)
            root.update({
                "original_filename": filename,
                "rendered_html": rendered_html,
                "raw_text": raw_text,
                "document_structure": structure,
                "placeholders": rebase.placeholders,
                "detached_placeholders": rebase.detached,
                "jinja_hazards": hazards,
                "hidden_hazard_count": hidden_hazards,
                "hidden_text_parts": hidden_parts,
                "tex_pdf_url": tex_pdf_url,
                "docx_structure": "v2",
                "template_generated": False,
                "revision": revision + 1,
                "last_replace": report,
            })
            root.setdefault("revision_history", []).append({
                k: report[k] for k in ("revision", "original_filename", "replaced_at", "counts")
            })
            for out in data.get("outputs") or []:
                if out.get("output_id") in frozen:
                    out.update(frozen[out["output_id"]])
            session_store._save(session_id, data)
    except BaseException:
        shutil.copy2(archive / original.name, original)  # keep file and state in step
        raise
    return ReplaceFileResponse(**report)


@router.post("/sessions/{session_id}/replace-file/undo")
def undo_replace_file(session_id: str, doc: str = "resume"):
    """Restore the version before the last replace (its file, text and placeholders)."""
    session = _session(session_id)
    view = _view(session, doc)
    revision = int(view.get("revision") or 1)
    archive = session_store.revision_dir(session_id, doc, revision - 1)
    state_file = archive / "state.json"
    if revision <= 1 or not state_file.exists():
        raise HTTPException(400, "There is no earlier version of this file to restore.")
    _reject_if_running(session_id)

    with _Busy(view.get("document_id") or session_id):
        state = json.loads(state_file.read_text(encoding="utf-8"))
        original = session_store.original_file_path(session_id, doc)
        archived = archive / original.name
        if not archived.exists():
            raise HTTPException(400, "The earlier version's file is missing; it can't be restored.")
        shutil.copy2(archived, original)
        if state.get("file_format") == "tex" and doc == "resume":
            state["tex_pdf_url"] = _tex_pdf_url(session_id, original)
        with session_store.session_lock(session_id):
            data = session_store.get_session(session_id)
            root = _root(data, doc)
            root.update({k: state.get(k) for k in session_store.DOC_STATE_KEYS})
            root["detached_placeholders"] = state.get("detached_placeholders") or []
            root["revision"] = revision - 1
            root["template_generated"] = False
            root["last_replace"] = None
            history = root.get("revision_history") or []
            root["revision_history"] = history[:-1]
            session_store._save(session_id, data)
    return {"ok": True, "revision": revision - 1}


@router.delete("/sessions/{session_id}/replace-file/report")
def dismiss_replace_report(session_id: str, doc: str = "resume"):
    """Hide the last replace's summary (and its "review" marks)."""
    session = _session(session_id)
    _view(session, doc)
    with session_store.session_lock(session_id):
        data = session_store.get_session(session_id)
        root = _root(data, doc)
        root["last_replace"] = None
        session_store._save(session_id, data)
    return {"ok": True}
