"""Saved documents (the cover-letter library): list, rename, delete.

A saved cover letter is uploaded and linked through the cover-letter routes
(``POST /cover-letter/upload``, ``POST /sessions/{sid}/cover-letter/link``);
its placeholders are edited through the usual placeholder routes from any
session that uses it. See ``session_store`` ("cover-letter library").
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import session_store
from ..models import DocumentRenameRequest, SavedDocumentSummary

router = APIRouter()


@router.get("/documents", response_model=list[SavedDocumentSummary])
def list_documents(kind: str = "cover_letter"):
    if kind not in session_store.DOCUMENT_KINDS:
        raise HTTPException(400, f"Unknown document kind: {kind!r}")
    return [SavedDocumentSummary(**d) for d in session_store.list_documents(kind)]


@router.patch("/documents/{document_id}/name")
def rename_document(document_id: str, body: DocumentRenameRequest):
    """409 when another saved cover letter uses the name (case and extra
    spaces ignored), 400 when empty or too long."""
    try:
        name = session_store.rename_document(document_id, body.name)
    except FileNotFoundError:
        raise HTTPException(404, "Saved cover letter not found")
    except session_store.DocumentNameTaken as exc:
        raise HTTPException(409, f"{exc}. Choose a different name.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "name": name}


@router.delete("/documents/{document_id}")
def delete_document(document_id: str):
    """Delete a saved cover letter. 409 while a session still uses it."""
    try:
        session_store.delete_document(document_id)
    except FileNotFoundError:
        raise HTTPException(404, "Saved cover letter not found")
    except session_store.DocumentInUse as exc:
        raise HTTPException(409, f"{exc}. Remove it from those sessions first.") from exc
    return {"ok": True}
