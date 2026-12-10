from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictBool

from backend.llm_integration.AI_API.api_scripts.api_gateway import MODELS, canonical_model_key

from ..models import (
    DEFAULT_AUTO_GENERATE_COVER_LETTER,
    DocumentElement,
    JinjaHazard,
    ParseeDocInfo,
    SessionDetail,
    SessionRenameRequest,
    SessionStarUpdateRequest,
    SessionSummary,
)
from .. import runs, session_store
from .cover_letter import cover_letter_info

router = APIRouter()


@router.get("/sessions", response_model=list[SessionSummary])
def list_sessions():
    return [SessionSummary(**s) for s in session_store.list_sessions()]


@router.get("/sessions/{session_id}", response_model=SessionDetail)
def get_session(session_id: str):
    try:
        data = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    # Backfill hazard detection on sessions created before it existed.
    from .upload import ensure_hazard_fields, ensure_hidden_text_fields

    data = ensure_hazard_fields(session_id, data)
    data = ensure_hidden_text_fields(session_id, data)

    return SessionDetail(
        session_id=data["session_id"],
        name=session_store.effective_name(data),
        file_format=data["file_format"],
        original_filename=data["original_filename"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        starred=data.get("starred", False),
        rendered_html=data["rendered_html"],
        raw_text=data.get("raw_text", ""),
        document_structure=[DocumentElement(**e) for e in data["document_structure"]],
        placeholders=data["placeholders"],
        template_generated=data["template_generated"],
        outputs=data["outputs"],
        tex_pdf_url=data.get("tex_pdf_url"),
        acc=data.get("acc", ""),
        additional_instructions=data.get("additional_instructions", ""),
        cl_instructions=data.get("cl_instructions", ""),
        auto_generate_cover_letter=data.get(
            "auto_generate_cover_letter", DEFAULT_AUTO_GENERATE_COVER_LETTER,
        ),
        model_prefs={
            key: canonical_model_key(value)
            for key, value in (data.get("model_prefs") or {}).items()
            if isinstance(value, str)
        },
        jinja_hazards=[JinjaHazard(**h) for h in data.get("jinja_hazards", [])],
        hidden_hazard_count=data.get("hidden_hazard_count", 0),
        hidden_text_parts=data.get("hidden_text_parts", []),
        cover_letter=cover_letter_info(session_id),
        revision=data.get("revision") or 1,
        detached_placeholders=data.get("detached_placeholders") or [],
        last_replace=data.get("last_replace"),
        session_type=session_store.session_type(data),
        parsee=ParseeDocInfo(**data["parsee"]) if data.get("parsee") else None,
    )


@router.patch("/sessions/{session_id}/name")
def rename_session(session_id: str, body: SessionRenameRequest):
    """Rename a session. 409 when another session already uses the name
    (compared without case or extra spaces), 400 when empty or too long."""
    try:
        name = session_store.set_name(session_id, body.name)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    except session_store.SessionNameTaken as exc:
        raise HTTPException(409, f"{exc}. Choose a different name.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "name": name}


@router.patch("/sessions/{session_id}/starred")
def update_session_starred(session_id: str, body: SessionStarUpdateRequest):
    try:
        session_store.set_starred(session_id, body.starred)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}


class AccUpdateRequest(BaseModel):
    acc: str


@router.patch("/sessions/{session_id}/acc")
def update_session_acc(session_id: str, body: AccUpdateRequest):
    try:
        session_store.update_session(session_id, {"acc": body.acc})
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}


class AdditionalInstructionsUpdateRequest(BaseModel):
    additional_instructions: str


@router.patch("/sessions/{session_id}/additional-instructions")
def update_session_additional_instructions(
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
def delete_all_sessions():
    for s in session_store.list_sessions():
        _delete(s["session_id"])
    return {"ok": True}


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str):
    try:
        session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    _delete(session_id)
    return {"ok": True}


def _delete(session_id: str) -> None:
    # Stop its runs first; give a cancelled run a moment to release files
    # (Windows can't delete a file another thread still has open).
    runs.cancel_session_runs(session_id)
    runs.wait_for_session_threads(session_id, timeout_s=2.0)
    session_store.delete_session(session_id)


class ClInstructionsUpdateRequest(BaseModel):
    cl_instructions: str


@router.patch("/sessions/{session_id}/cl-instructions")
def update_session_cl_instructions(session_id: str, body: ClInstructionsUpdateRequest):
    try:
        session_store.update_session(session_id, {"cl_instructions": body.cl_instructions})
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}


class AutoGenerateCoverLetterUpdateRequest(BaseModel):
    auto_generate_cover_letter: StrictBool


@router.patch("/sessions/{session_id}/auto-generate-cover-letter")
def update_session_auto_generate_cover_letter(
    session_id: str, body: AutoGenerateCoverLetterUpdateRequest,
):
    try:
        session_store.update_session(
            session_id, {"auto_generate_cover_letter": body.auto_generate_cover_letter},
        )
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}


# Model pickers remembered per session. "" means: resume = default model,
# the others = same as their init model.
MODEL_PREF_KEYS = ("resume", "resume_retry", "cl", "cl_retry")


class ModelPrefsUpdateRequest(BaseModel):
    model_prefs: dict[str, str]


@router.patch("/sessions/{session_id}/model-prefs")
def update_session_model_prefs(session_id: str, body: ModelPrefsUpdateRequest):
    prefs = {}
    for key, value in body.model_prefs.items():
        if key not in MODEL_PREF_KEYS:
            raise HTTPException(400, f"Unknown model preference: {key}")
        value = canonical_model_key(value)
        if value and value not in MODELS:
            raise HTTPException(400, f"Unknown model: {value}")
        prefs[key] = value or ""
    try:
        with session_store.session_lock(session_id):
            current = session_store.get_session(session_id).get("model_prefs") or {}
            session_store.update_session(session_id, {"model_prefs": {**current, **prefs}})
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    return {"ok": True}
