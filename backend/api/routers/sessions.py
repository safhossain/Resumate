from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..models import (
    CoverLetterInfo,
    DocumentElement,
    JinjaHazard,
    SessionDetail,
    SessionSaveRequest,
    SessionSummary,
)
from .. import session_store

router = APIRouter()


@router.get("/sessions", response_model=list[SessionSummary])
async def list_sessions():
    return [SessionSummary(**s) for s in session_store.list_sessions()]


@router.get("/sessions/{session_id}", response_model=SessionDetail)
async def get_session(session_id: str):
    try:
        data = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    # Backfill hazard detection on sessions created before it existed.
    from .upload import ensure_hazard_fields

    data = ensure_hazard_fields(session_id, data)

    return SessionDetail(
        session_id=data["session_id"],
        name=data.get("name"),
        file_format=data["file_format"],
        original_filename=data["original_filename"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        rendered_html=data["rendered_html"],
        raw_text=data.get("raw_text", ""),
        document_structure=[DocumentElement(**e) for e in data["document_structure"]],
        placeholders=data["placeholders"],
        template_generated=data["template_generated"],
        outputs=data["outputs"],
        tex_pdf_url=data.get("tex_pdf_url"),
        acc=data.get("acc", ""),
        additional_instructions=data.get("additional_instructions", ""),
        jinja_hazards=[JinjaHazard(**h) for h in data.get("jinja_hazards", [])],
        hidden_hazard_count=data.get("hidden_hazard_count", 0),
        cover_letter=(
            CoverLetterInfo(**data["cover_letter"]) if data.get("cover_letter") else None
        ),
    )


@router.post("/sessions/{session_id}/save")
async def save_session(session_id: str, body: SessionSaveRequest):
    try:
        session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    updates: dict = {}
    if body.name is not None:
        updates["name"] = body.name
    session_store.update_session(session_id, updates)
    return {"ok": True}


class AccUpdateRequest(BaseModel):
    acc: str


@router.patch("/sessions/{session_id}/acc")
async def update_session_acc(session_id: str, body: AccUpdateRequest):
    try:
        session_store.update_session(session_id, {"acc": body.acc})
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}


class AdditionalInstructionsUpdateRequest(BaseModel):
    additional_instructions: str


@router.patch("/sessions/{session_id}/additional-instructions")
async def update_session_additional_instructions(
    session_id: str, body: AdditionalInstructionsUpdateRequest,
):
    try:
        session_store.update_session(
            session_id, {"additional_instructions": body.additional_instructions},
        )
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}


@router.delete("/sessions/all")
async def delete_all_sessions():
    for s in session_store.list_sessions():
        session_store.delete_session(s["session_id"])
    return {"ok": True}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    try:
        session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    session_store.delete_session(session_id)
    return {"ok": True}
