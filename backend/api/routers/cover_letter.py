"""Generate-CoverLetter endpoints: upload/remove the cover-letter document
and run the generation pipeline (template mode or freeform .txt fallback).

Design decisions (see Generate-CoverLetter plan + discussion):
- The cover letter is a sub-document slot on the resume session — shared
  posting/model/faux, one save/load. mod_deg does NOT apply to cover letters.
- Generation always bases itself on a specific resume output; the tailored
  resume is passed to the LLM with sensitive tokens masked as [MARKERS].
- Table actions (add/delete rows, edit cells) are wired for docx cover
  letters only — the flagship use case is a requirement↔skills table.
  Actions are validated against the template's table state (placeholder-cell
  guard included) and applied AFTER docxtpl rendering (order proven in the
  table-actions prototype).
- Page constraints (docx/tex uploads only): up to 2 automatic retries — no
  manual retries for cover letters. txt has no pages.
- Failure isolation: CL runs never touch resume outputs; resume retries never
  delete CL outputs (separate outputs_cl/ directory) — they only mark the CL
  stale.
"""

from __future__ import annotations

import html as html_mod
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from backend.constants import REMOVE_SENTINEL
from backend.llm_integration.COVER_LETTER_CALL import CL_CALL_FREEFORM, CL_CALL_TEMPLATE
from backend.llm_integration.LLM_CALL import DEFAULT_MODEL, MODELS
from backend.pipeline import build_context, build_run_meta, page_info_for
from backend.sensitive_scan import scrub_acc

from ..reserved_placeholders import RESERVED_SENSITIVE_KEYS
from ..models import (
    ChangeLogEntry,
    CoverLetterGenerateRequest,
    CoverLetterInfo,
    CoverLetterResponse,
    CoverLetterUploadResponse,
    RunStartResponse,
    PageInfoResponse,
    TableActionLogEntry,
)
from ..preview import render_preview_html
from .. import runs, session_store, table_actions
from .tailor import (
    _build_stage_diffs,
    _handler_class,
    _handler_for,
    _llm_or_502,
    _normalize_tex_values,
    _session_or_404,
    _split_placeholder_dicts,
    snapshot_template,
    start_snapshot_run,
)
from .upload import (
    _count_hidden_hazards,
    _process_docx,
    _process_lines,
    find_jinja_hazards,
    hidden_text_parts_for,
)

router = APIRouter()

# Total LLM calls per generation run: 1 initial + up to 2 automatic retries.
# KNOB retry.cover_letter.max: automatic page-fit retries per cover-letter run (no manual retries)
_MAX_AUTO_RETRIES = 2


# ── upload / remove ─────────────────────────────────────────────────


def _reject_if_cl_run_active(session_id: str) -> None:
    if runs.active_kind(session_id) == "cover_letter":
        raise HTTPException(
            409,
            "A cover-letter generation run is in progress for this session. "
            "Cancel it or wait for it to finish.",
        )


@router.post("/cover-letter/upload", response_model=CoverLetterUploadResponse)
def upload_cover_letter(session_id: str = Form(...), file: UploadFile = File(...)):
    session = _session_or_404(session_id)
    _reject_if_cl_run_active(session_id)

    # Replace: wipe prior CL files/outputs before writing the new original (handles
    # format changes e.g. docx → tex leaving stale cl_original.docx behind).
    if session.get("cover_letter"):
        session_store.clear_cover_letter_artifacts(session_id)

    filename = file.filename or "cover_letter"
    suffix = Path(filename).suffix.lower()
    # KNOB-MIRROR formats.upload: file types accepted for cover letters
    if suffix not in (".docx", ".txt", ".tex"):
        raise HTTPException(
            400, f"Unsupported file type: {suffix}. Accepted: .docx, .txt, .tex"
        )
    file_format = {".docx": "docx", ".txt": "txt", ".tex": "tex"}[suffix]

    sdir = session_store.SESSIONS_DIR / session_id
    original_path = sdir / f"cl_original{suffix}"
    content = file.file.read()
    with open(original_path, "wb") as f:
        f.write(content)

    tex_pdf_url: str | None = None
    try:
        if file_format == "docx":
            rendered_html, structure, raw_text = _process_docx(original_path)
        elif file_format == "txt":
            rendered_html, structure, raw_text = _process_lines(original_path)
        else:
            rendered_html, structure, raw_text = _process_lines(
                original_path, extra_class="tex-line"
            )
    except Exception as exc:
        original_path.unlink(missing_ok=True)
        raise HTTPException(500, f"Failed to process file: {exc}") from exc

    jinja_hazards = find_jinja_hazards(raw_text, file_format)
    hidden_hazard_count = _count_hidden_hazards(original_path, raw_text, file_format)

    cl_data = {
        "uploaded": True,
        "file_format": file_format,
        "original_filename": filename,
        "rendered_html": rendered_html,
        "raw_text": raw_text,
        "document_structure": structure,
        "placeholders": {},
        "template_generated": False,
        "outputs": [],
        "jinja_hazards": jinja_hazards,
        "hidden_hazard_count": hidden_hazard_count,
        "hidden_text_parts": hidden_text_parts_for(original_path, file_format),
        "tex_pdf_url": tex_pdf_url,
        "stale": False,
        "docx_structure": "v2",
    }
    session_store.set_cover_letter(session_id, cl_data)
    _ = session  # loaded only to 404 early on bad session ids

    return CoverLetterUploadResponse(
        session_id=session_id, cover_letter=CoverLetterInfo(**cl_data)
    )


@router.delete("/cover-letter/{session_id}")
def remove_cover_letter(session_id: str):
    _session_or_404(session_id)
    _reject_if_cl_run_active(session_id)
    session_store.remove_cover_letter(session_id)
    return {"ok": True}


# ── generation helpers ──────────────────────────────────────────────


# KNOB cover_letter.marker: [KEY] markers that stand in for sensitive values sent to the cover-letter LLM
def _marker_for(key: str) -> str:
    return f"[{key.upper()}]"


def _masked_resume_text(session_id: str, session: dict, resume_output: dict) -> str:
    """The tailored resume as text, with sensitive tokens masked.

    Reads the resume *template* (tokens visible), substitutes each tailor
    token with its tailored value from the resume output, and each sensitive
    token with a neutral ``[MARKER]`` — so the LLM sees the real tailored
    content but never a sensitive value.
    """
    fmt = session["file_format"]
    # Outputs made by runs carry the template + placeholders they were built
    # from; older outputs fall back to the session's (possibly newer) ones.
    snap_template = resume_output.get("template_path")
    if snap_template and Path(snap_template).exists():
        template_path = Path(snap_template)
    else:
        template_path = session_store.template_file_path(session_id)
    placeholders = resume_output.get("placeholders_snapshot") or session["placeholders"]
    handler = _handler_for(fmt, template_path, session_store.output_dir(session_id))
    text = handler.get_resume_str()

    mod_fields = resume_output.get("mod_fields") or {}
    for key, ph in placeholders.items():
        if ph["type"] == "tailor":
            value = mod_fields.get(key, ph["selected_text"])
            if value == REMOVE_SENTINEL:
                value = ""
        else:
            value = _marker_for(key)
        if fmt == "tex":
            # KNOB-MIRROR delimiters: masked-resume token regexes (tex here, {{ }} on the next branch)
            pattern = r"\(\(\(\s*" + re.escape(key) + r"\s*\)\)\)"
        else:
            pattern = r"\{\{\s*" + re.escape(key) + r"\s*\}\}"
        text = re.sub(pattern, value.replace("\\", "\\\\"), text)
    return text


def _resume_output_or_400(session_id: str, output_id: str) -> dict:
    out = session_store.get_output(session_id, output_id)
    if out is None:
        raise HTTPException(404, "Resume output not found")
    if out.get("render_error"):
        raise HTTPException(
            400, "The selected resume output failed to render — retry the resume first."
        )
    return out


def _reject_cl_hazards(cl: dict) -> None:
    visible = len(cl.get("jinja_hazards") or [])
    hidden = cl.get("hidden_hazard_count") or 0
    if visible or hidden:
        raise HTTPException(
            400,
            "The uploaded cover letter contains pre-existing template markers "
            f"({visible} visible, {hidden} hidden). They conflict with the "
            "internal template engine — remove them and re-upload.",
        )


def _txt_preview(text: str) -> str:
    return f'<pre style="white-space:pre-wrap;">{html_mod.escape(text)}</pre>'


# ── generate ────────────────────────────────────────────────────────


@router.post("/cover-letter/generate", response_model=RunStartResponse, status_code=202)
def generate_cover_letter(req: CoverLetterGenerateRequest):
    """Start a cover-letter run. Poll ``GET /runs/{run_id}`` for the
    ``CoverLetterResponse``; cancel with ``POST /runs/{run_id}/cancel``."""
    session = _session_or_404(req.session_id)

    resume_output = _resume_output_or_400(req.session_id, req.output_id)

    model = resume_output.get("model") or DEFAULT_MODEL
    if model not in MODELS:
        model = DEFAULT_MODEL
    faux = bool(resume_output.get("faux"))
    job_posting = resume_output.get("job_posting") or ""
    acc = resume_output.get("acc") or ""

    masked_resume = _masked_resume_text(req.session_id, session, resume_output)

    cl = session.get("cover_letter")

    # Backstop: redact the resume's and the cover letter's sensitive values
    # from the ACC before either generation mode sends it to the LLM.
    _, resume_sensitive = _split_placeholder_dicts(session["placeholders"], timezone=req.timezone)
    scan_values = list(resume_sensitive.items())
    if cl and cl.get("placeholders"):
        _, cl_sensitive = _split_placeholder_dicts(cl["placeholders"], timezone=req.timezone)
        scan_values += list(cl_sensitive.items())
    acc = scrub_acc(acc, scan_values, where=req.session_id, skip=RESERVED_SENSITIVE_KEYS)

    def prepare(workdir: Path):
        if cl and cl.get("uploaded"):
            _reject_cl_hazards(cl)
            template_path = snapshot_template(req.session_id, cl, "cover_letter", workdir)
            return lambda ctx: _generate_template_mode(
                ctx, req, cl, template_path, model=model, faux=faux,
                job_posting=job_posting, acc=acc, masked_resume=masked_resume,
            )
        resume_phs = resume_output.get("placeholders_snapshot") or session["placeholders"]
        return lambda ctx: _generate_freeform_mode(
            ctx, req, resume_phs, model=model, faux=faux,
            job_posting=job_posting, acc=acc, masked_resume=masked_resume,
        )

    return start_snapshot_run(req.session_id, "cover_letter", prepare)


def _commit_cl_output(session_id: str, output_info: dict, *, freeform: bool) -> None:
    with session_store.session_lock(session_id):
        live = session_store.get_session(session_id)
        if not live.get("cover_letter"):
            if not freeform:
                raise HTTPException(
                    409, "The cover letter was removed during generation; result discarded.",
                )
            # Freeform: create a slot to hold outputs (no source document).
            session_store.set_cover_letter(session_id, {
                "uploaded": False,
                "file_format": "txt",
                "original_filename": None,
                "rendered_html": "",
                "raw_text": "",
                "document_structure": [],
                "placeholders": {},
                "template_generated": False,
                "outputs": [],
                "jinja_hazards": [],
                "hidden_hazard_count": 0,
                "tex_pdf_url": None,
                "stale": False,
            })
        session_store.add_cl_output(session_id, output_info)


def _generate_template_mode(
    ctx: runs.RunContext,
    req: CoverLetterGenerateRequest,
    cl: dict,
    template_path: Path,
    *,
    model: str,
    faux: bool,
    job_posting: str,
    acc: str,
    masked_resume: str,
) -> CoverLetterResponse:
    fmt = cl["file_format"]
    out_dir = ctx.workdir

    fields, sensitive_fields = _split_placeholder_dicts(
        cl["placeholders"], timezone=req.timezone,
    )
    handler = _handler_for(fmt, template_path, out_dir)
    cl_full_text = handler.get_resume_str()

    # Table actions: docx only, and only when the document actually has tables.
    pre_state: list[dict] | None = None
    if fmt == "docx":
        state = table_actions.extract_state(template_path)
        pre_state = state if state else None

    # Page constraints only exist for paged formats.
    pages = req.pages if fmt in ("docx", "tex") else None

    payload = {
        "cover_letter": cl_full_text,
        "placeholders": fields,
        "tailored_resume": masked_resume,
        "job_posting": job_posting,
        "acc": acc,
        "faux": faux,
    }

    run_ts = int(time.time())
    output_id = uuid.uuid4().hex[:8]
    run_meta = build_run_meta(
        model=model, posting="web-cl", mod_deg_value="na", faux=faux, timestamp=run_ts,
    )

    changes_log: list[ChangeLogEntry] = []
    action_log: list[TableActionLogEntry] = []
    base_fields = dict(fields)
    stages: list[dict] = []

    output_path: Path | None = None
    page_info_resp: PageInfoResponse | None = None
    mod_fields: dict = {}
    retry_count = 0

    attempt = 0
    retry_info: dict | None = None
    while True:
        ctx.checkpoint(
            f"Calling {model}" if attempt == 0
            else f"Page-fit retry #{attempt}: calling {model}",
            llm=True,
        )
        # Same contract as /tailor: provider failures are a 502 with the
        # real message (and logged in full), not an opaque ASGI 500.
        resp = _llm_or_502(
            f"CL {req.session_id} model={model} attempt={attempt}", CL_CALL_TEMPLATE,
            payload, model=model, page_hint=pages,
            table_state=pre_state, retry_info=retry_info,
            additional_instructions=req.additional_instructions,
            final_instructions=req.final_instructions,
        )
        ctx.checkpoint("Rendering")
        mod_fields = resp.get("placeholders") or {}
        # Guard: only accept known keys, fill any the LLM dropped.
        mod_fields = {k: mod_fields.get(k, v) for k, v in fields.items()}
        if fmt == "tex":
            mod_fields = _normalize_tex_values(mod_fields, fields)

        proposed_actions = resp.get("actions") or []
        valid_actions: list[dict] = []
        action_log = []
        if pre_state is not None and proposed_actions:
            vr = table_actions.validate_actions(proposed_actions, pre_state)
            valid_actions = vr.valid
            for a in vr.valid:
                action_log.append(TableActionLogEntry(
                    description=table_actions.describe_action(a), status="applied",
                ))
            for a, reason in vr.rejected:
                action_log.append(TableActionLogEntry(
                    description=table_actions.describe_action(a),
                    status="rejected",
                    reason=reason,
                ))

        stage = "initial" if attempt == 0 else "auto_retry"
        label = (
            "Cover letter — initial generation" if attempt == 0
            else f"Cover letter — page-fit retry #{attempt}"
        )
        changes_log.append(ChangeLogEntry(
            stage=stage, label=label,
            text=resp.get("changes_made", ""),
            summary=resp.get("changes_summary", ""),
        ))
        stages.append({"stage": stage, "label": label, "fields": dict(mod_fields)})

        clean_ctx = build_context(mod_fields, sensitive_fields)
        attempt_handler = _handler_for(fmt, template_path, out_dir)
        suffix = "" if attempt == 0 else f"_retry{attempt}"
        try:
            output_path = attempt_handler.post_llm_process(
                clean_ctx, metadata={**run_meta, "suffix": suffix},
            )
        except RuntimeError as exc:
            raise HTTPException(500, f"Cover letter render failed: {exc}")

        # Table actions are applied AFTER rendering (template tokens must be
        # resolved first — proven order from the prototype).
        if valid_actions:
            table_actions.apply_actions_to_file(output_path, valid_actions)

        if not pages:
            break
        ctx.checkpoint("Checking page count")
        pi = page_info_for(_handler_class(fmt), output_path)
        if pi is None:
            break
        within = pi["page_count"] <= pages
        page_info_resp = PageInfoResponse(
            page_count=pi["page_count"],
            last_page_fill_pct=pi["last_page_fill_pct"],
            target_pages=pages,
            within_target=within,
        )
        changes_log[-1].page_count = pi["page_count"]
        changes_log[-1].target_pages = pages
        if within or attempt >= _MAX_AUTO_RETRIES:
            break

        attempt += 1
        retry_count = attempt
        retry_info = {
            "attempt": attempt,
            "max_attempts": _MAX_AUTO_RETRIES,
            "actual_pages": pi["page_count"],
            "target_pages": pages,
            "last_page_fill_pct": pi["last_page_fill_pct"],
        }
        # Feed the LLM its own previous values so it trims from there.
        payload = {**payload, "placeholders": mod_fields}

    ctx.checkpoint("Building preview")
    preview_html = render_preview_html(output_path, fmt)

    output_info = {
        "output_id": output_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kind": "cover_letter",
        "mode": "template",
        "run_id": ctx.run_id,
        "run_dir": str(out_dir),
        "file_format": fmt,
        "file_path": str(output_path),
        "based_on_output_id": req.output_id,
        "mod_fields": mod_fields,
        "model": model,
        "faux": faux,
        "pages": pages,
        "retry_count": retry_count,
        "page_info": page_info_resp.model_dump() if page_info_resp else None,
        "changes_log": [e.model_dump() for e in changes_log],
        "table_actions": [a.model_dump() for a in action_log],
        "base_fields": base_fields,
        "stages": stages,
    }
    ctx.commit(lambda: _commit_cl_output(req.session_id, output_info, freeform=False))

    return CoverLetterResponse(
        output_id=output_id,
        mode="template",
        file_format=fmt,
        preview_html=preview_html,
        download_url=f"/api/output/{req.session_id}/{output_id}/download",
        page_info=page_info_resp,
        retry_count=retry_count,
        changes_made=changes_log[-1].text if changes_log else None,
        changes_summary=(changes_log[-1].summary or None) if changes_log else None,
        changes_log=changes_log,
        stage_diffs=_build_stage_diffs(base_fields, stages),
        table_actions=action_log,
        based_on_output_id=req.output_id,
        stale=False,
    )


def _generate_freeform_mode(
    ctx: runs.RunContext,
    req: CoverLetterGenerateRequest,
    resume_placeholders: dict,
    *,
    model: str,
    faux: bool,
    job_posting: str,
    acc: str,
    masked_resume: str,
) -> CoverLetterResponse:
    """No uploaded cover letter → LLM writes a fresh plain-text letter.

    The LLM never sees personal details: it writes neutral markers (one per
    sensitive resume placeholder) that are substituted locally afterwards.
    """
    session_id = req.session_id

    sensitive_phs = {
        k: ph for k, ph in resume_placeholders.items() if ph["type"] == "sensitive"
    }
    markers = [_marker_for(k) for k in sensitive_phs]

    payload = {
        "tailored_resume": masked_resume,
        "job_posting": job_posting,
        "acc": acc,
        "faux": faux,
    }
    ctx.checkpoint(f"Calling {model}", llm=True)
    resp = _llm_or_502(
        f"CL {session_id} model={model} mode=freeform", CL_CALL_FREEFORM,
        payload, markers, model=model,
        additional_instructions=req.additional_instructions,
        final_instructions=req.final_instructions,
    )
    ctx.checkpoint("Writing the letter")
    letter = resp.get("cover_letter_text") or ""
    if not letter.strip():
        raise HTTPException(502, "LLM returned an empty cover letter")

    # Local substitution of neutral markers with the real sensitive values.
    for key, ph in sensitive_phs.items():
        value = ph.get("value") or ph["selected_text"]
        letter = letter.replace(_marker_for(key), value)

    out_dir = ctx.workdir
    run_ts = int(time.time())
    output_id = uuid.uuid4().hex[:8]
    model_tag = model.replace("/", "-")
    output_path = out_dir / f"cover_letter_{model_tag}_{run_ts}.txt"
    output_path.write_text(letter, encoding="utf-8")

    changes_log = [
        ChangeLogEntry(
            stage="initial",
            label="Cover letter — generated from scratch (.txt)",
            text=resp.get("changes_made", ""),
            summary=resp.get("changes_summary", ""),
        )
    ]

    output_info = {
        "output_id": output_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kind": "cover_letter",
        "mode": "freeform",
        "run_id": ctx.run_id,
        "run_dir": str(out_dir),
        "file_format": "txt",
        "file_path": str(output_path),
        "based_on_output_id": req.output_id,
        "mod_fields": {},
        "model": model,
        "faux": faux,
        "pages": None,
        "retry_count": 0,
        "page_info": None,
        "changes_log": [e.model_dump() for e in changes_log],
        "table_actions": [],
        "base_fields": {},
        "stages": [],
    }
    ctx.commit(lambda: _commit_cl_output(session_id, output_info, freeform=True))

    return CoverLetterResponse(
        output_id=output_id,
        mode="freeform",
        file_format="txt",
        preview_html=_txt_preview(letter),
        download_url=f"/api/output/{session_id}/{output_id}/download",
        page_info=None,
        retry_count=0,
        changes_made=resp.get("changes_made") or None,
        changes_summary=resp.get("changes_summary") or None,
        changes_log=changes_log,
        stage_diffs=[],
        table_actions=[],
        based_on_output_id=req.output_id,
        stale=False,
    )
