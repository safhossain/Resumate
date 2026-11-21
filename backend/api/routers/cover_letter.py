"""Generate-CoverLetter endpoints: upload / link / remove the cover-letter
document and run the generation pipeline (template mode or freeform .txt
fallback).

Design decisions (see Generate-CoverLetter plan + discussion):
- The cover letter is a sub-document slot on the resume session — shared
  posting/model/faux, one save/load. mod_deg does NOT apply to cover letters.
- An uploaded letter is saved in the library (``session_store`` "cover-letter
  library") and linked from the session, so other sessions can use the same
  mapped letter. Generated letters stay per session. Sessions from before the
  library keep their embedded letter until migrated.
- Generation always bases itself on a specific resume output; the tailored
  resume is passed to the LLM with sensitive tokens masked as [MARKERS].
- Table actions (add/delete rows, edit cells) are wired for docx cover
  letters only — the flagship use case is a requirement↔skills table.
  Actions are validated against the template's table state (placeholder-cell
  guard included) and applied AFTER docxtpl rendering (order proven in the
  table-actions prototype).
- Models: the letter has its own model and retry model (request fields;
  default = the resume output's model). The resume's Additional / Final
  Instructions are not sent; the letter has its own instructions box.
- Voice: a voice guide (personal file, or the generic default) is part of
  every letter call's system prompt, redacted like the ACC.
- Requirement tables: a docx table whose data rows are all placeholders is
  written as a free-length row list (``table_actions.find_list_tables``).
- Local checks: typography is fixed locally; a strip-list hit (dollar
  amounts, headcounts, rankings, "exactly", ...) triggers one repair call.
- Page constraints (docx/tex uploads only): up to 2 automatic page-fit edits
  with the retry model, no manual retries for cover letters. txt has no pages.
- Failure isolation: CL runs never touch resume outputs; resume retries never
  delete CL outputs (separate outputs_cl/ directory) — they only mark the CL
  stale.
"""

from __future__ import annotations

import html as html_mod
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from backend.constants import REMOVE_SENTINEL
from backend.llm_integration.COVER_LETTER_CALL import (
    CL_CALL_FREEFORM,
    CL_CALL_TEMPLATE,
    CL_REPAIR,
    CL_RETRY,
    cell_key,
    load_voice_guide,
    voice_guide_status,
)
from backend.llm_integration.AI_API.api_scripts.api_gateway import canonical_model_key
from backend.llm_integration.LLM_CALL import DEFAULT_MODEL, MODELS
from backend.llm_integration.output_checks import strip_list_hits
from backend.pipeline import analyze_for, build_context, build_run_meta, page_info_for
from backend.sensitive_scan import redact, scrub_acc

from ..reserved_placeholders import RESERVED_SENSITIVE_KEYS
from ..models import (
    ChangeLogEntry,
    CoverLetterGenerateRequest,
    CoverLetterInfo,
    CoverLetterResponse,
    CoverLetterUploadResponse,
    LinkCoverLetterRequest,
    RunStartResponse,
    PageInfoResponse,
    TableActionLogEntry,
    VoiceGuideStatus,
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
    reject_if_detached_sensitive,
    resolve_model_or_400,
    snapshot_template,
    start_snapshot_run,
    target_line,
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


def cover_letter_info(session_id: str) -> CoverLetterInfo | None:
    """The session's cover letter for the API, with library details."""
    cl = session_store.get_session(session_id).get("cover_letter")
    if not cl:
        return None
    shared = 0
    if cl.get("document_id"):
        shared = max(0, session_store.linked_session_count(cl["document_id"]) - 1)
    return CoverLetterInfo(**{**cl, "shared_session_count": shared})


@router.post("/cover-letter/upload", response_model=CoverLetterUploadResponse)
def upload_cover_letter(
    session_id: str = Form(...),
    file: UploadFile = File(...),
    name: str | None = Form(None),
):
    """Save an uploaded cover letter in the library and use it in this
    session. Named after the file (numbered if taken) unless *name* is given.
    The session's previous letter stays in the library; letters generated
    from it are removed from this session."""
    _session_or_404(session_id)
    _reject_if_cl_run_active(session_id)

    filename = file.filename or "cover_letter"
    suffix = Path(filename).suffix.lower()
    # KNOB-MIRROR formats.upload: file types accepted for cover letters
    if suffix not in (".docx", ".txt", ".tex"):
        raise HTTPException(
            400, f"Unsupported file type: {suffix}. Accepted: .docx, .txt, .tex"
        )
    file_format = {".docx": "docx", ".txt": "txt", ".tex": "tex"}[suffix]

    document_id = session_store.new_document_id()
    ddir = session_store.document_dir(document_id)
    ddir.mkdir(parents=True, exist_ok=True)
    original_path = ddir / f"cl_original{suffix}"
    original_path.write_bytes(file.file.read())

    try:
        if file_format == "docx":
            rendered_html, structure, raw_text = _process_docx(original_path)
        else:
            rendered_html, structure, raw_text = _process_lines(
                original_path, extra_class="tex-line" if file_format == "tex" else "",
            )
    except Exception as exc:
        shutil.rmtree(ddir, ignore_errors=True)
        raise HTTPException(500, f"Failed to process file: {exc}") from exc

    fields = {
        "uploaded": True,
        "file_format": file_format,
        "original_filename": filename,
        "rendered_html": rendered_html,
        "raw_text": raw_text,
        "document_structure": structure,
        "placeholders": {},
        "template_generated": False,
        "jinja_hazards": find_jinja_hazards(raw_text, file_format),
        "hidden_hazard_count": _count_hidden_hazards(original_path, raw_text, file_format),
        "hidden_text_parts": hidden_text_parts_for(original_path, file_format),
        "tex_pdf_url": None,
        "docx_structure": "v2",
    }
    try:
        session_store.create_document(
            document_id, "cover_letter", fields,
            name=name, fallback_name=session_store.default_session_name(filename),
        )
    except session_store.DocumentNameTaken as exc:
        shutil.rmtree(ddir, ignore_errors=True)
        raise HTTPException(409, f"{exc}. Choose a different name.") from exc
    except ValueError as exc:
        shutil.rmtree(ddir, ignore_errors=True)
        raise HTTPException(400, str(exc)) from exc
    session_store.link_cover_letter(session_id, document_id)

    return CoverLetterUploadResponse(session_id=session_id, cover_letter=cover_letter_info(session_id))


@router.post("/sessions/{session_id}/cover-letter/link", response_model=CoverLetterUploadResponse)
def link_cover_letter(session_id: str, body: LinkCoverLetterRequest):
    """Use a saved cover letter in this session (its placeholders come with
    it). The previous letter stays in the library; letters generated from it
    are removed from this session."""
    _session_or_404(session_id)
    _reject_if_cl_run_active(session_id)
    try:
        session_store.link_cover_letter(session_id, body.document_id)
    except FileNotFoundError:
        raise HTTPException(404, "Saved cover letter not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return CoverLetterUploadResponse(session_id=session_id, cover_letter=cover_letter_info(session_id))


@router.delete("/cover-letter/{session_id}")
def remove_cover_letter(session_id: str):
    """Take the cover letter off this session (a saved one stays in the
    library) and delete the letters generated from it."""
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


@router.get("/cover-letter/voice-guide", response_model=VoiceGuideStatus)
def get_voice_guide_status():
    """Whether a personal voice guide is in use (the UI recommends one if not)."""
    return VoiceGuideStatus(**voice_guide_status())


@router.post("/cover-letter/generate", response_model=RunStartResponse, status_code=202)
def generate_cover_letter(req: CoverLetterGenerateRequest):
    """Start a cover-letter run. Poll ``GET /runs/{run_id}`` for the
    ``CoverLetterResponse``; cancel with ``POST /runs/{run_id}/cancel``."""
    session = _session_or_404(req.session_id)

    resume_output = _resume_output_or_400(req.session_id, req.output_id)
    # Both documents' sensitive values scrub the ACC and voice guide below.
    reject_if_detached_sensitive(session, "Cover-letter generation")
    if session.get("cover_letter"):
        reject_if_detached_sensitive(session["cover_letter"], "Cover-letter generation")

    resume_model = canonical_model_key(resume_output.get("model") or "")
    model = resolve_model_or_400(req.model, resume_model if resume_model in MODELS else DEFAULT_MODEL)
    retry_model = resolve_model_or_400(req.retry_model, model)
    faux = bool(resume_output.get("faux"))
    # The posting as the resume call saw it (decluttered when available).
    job_posting = resume_output.get("posting_clean") or resume_output.get("job_posting") or ""
    target = target_line(
        resume_output.get("posting_company") or "", resume_output.get("posting_role") or "",
    )
    keywords = resume_output.get("keywords") or []
    acc = resume_output.get("acc") or ""

    masked_resume = _masked_resume_text(req.session_id, session, resume_output)

    cl = session.get("cover_letter")

    # Backstop: redact the resume's and the cover letter's sensitive values
    # from the ACC and the voice guide before either mode sends them.
    _, resume_sensitive = _split_placeholder_dicts(session["placeholders"], timezone=req.timezone)
    scan_values = list(resume_sensitive.items())
    if cl and cl.get("placeholders"):
        _, cl_sensitive = _split_placeholder_dicts(cl["placeholders"], timezone=req.timezone)
        scan_values += list(cl_sensitive.items())
    acc = scrub_acc(acc, scan_values, where=req.session_id, skip=RESERVED_SENSITIVE_KEYS)
    voice_text, voice_source = load_voice_guide()
    voice_text, voice_hits = redact(voice_text, scan_values, skip=RESERVED_SENSITIVE_KEYS)
    if voice_hits:
        print(
            f"VOICE GUIDE SCAN [{req.session_id}]: redacted sensitive value(s) for "
            f"{', '.join(voice_hits)} before the LLM call"
        )

    common = dict(
        model=model, retry_model=retry_model, faux=faux, job_posting=job_posting,
        target=target, keywords=keywords, acc=acc, masked_resume=masked_resume,
        voice_text=voice_text, voice_source=voice_source,
    )

    def prepare(workdir: Path):
        if cl and cl.get("uploaded"):
            _reject_cl_hazards(cl)
            template_path = snapshot_template(req.session_id, cl, "cover_letter", workdir)
            return lambda ctx: _generate_template_mode(ctx, req, cl, template_path, **common)
        resume_phs = resume_output.get("placeholders_snapshot") or session["placeholders"]
        return lambda ctx: _generate_freeform_mode(ctx, req, resume_phs, **common)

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


# ── requirement-table value plumbing ───────────────────────────────


def _flat_values(placeholders: dict, list_tables: list[dict], rows: dict) -> dict:
    """Placeholders + every requirement-table cell under its ``cell_key``."""
    flat = dict(placeholders)
    for lt in list_tables:
        for ri, row in enumerate(rows.get(lt["id"], []), start=1):
            for ci, cell in enumerate(row, start=1):
                flat[cell_key(lt["id"], ri, ci)] = cell
    return flat


def _unflatten(flat: dict, placeholders: dict, list_tables: list[dict], rows: dict) -> tuple[dict, dict]:
    new_ph = {k: flat.get(k, v) for k, v in placeholders.items()}
    new_rows = {
        lt["id"]: [
            [flat.get(cell_key(lt["id"], ri, ci), cell) for ci, cell in enumerate(row, start=1)]
            for ri, row in enumerate(rows.get(lt["id"], []), start=1)
        ]
        for lt in list_tables
    }
    return new_ph, new_rows


def _diff_fields(placeholders: dict, list_tables: list[dict], rows: dict) -> dict:
    """Stage snapshot for diffs: rows land on the original cell keys (a dropped
    row diffs as removed); rows beyond the template's block get new keys."""
    out = dict(placeholders)
    for lt in list_tables:
        want = rows.get(lt["id"], [])
        for ri, row_keys in enumerate(lt["cell_keys"]):
            for ci, key in enumerate(row_keys):
                out[key] = want[ri][ci] if ri < len(want) and ci < len(want[ri]) else ""
        for ri in range(len(lt["cell_keys"]), len(want)):
            for ci, cell in enumerate(want[ri]):
                out[f"{lt['id']}_row{ri + 1}_col{ci + 1}"] = cell
    return out


def _strip_list_check(ctx, *, values: dict, voice_text: str, model: str, label: str) -> tuple[dict, list[str]]:
    """One repair call when *values* (a flat map) hit the voice guide's strip
    list. Returns (values, notes). A repair failure keeps the values."""
    hits = strip_list_hits(values)
    if not hits:
        return values, []
    flagged = ", ".join(f"{k} ({'/'.join(v)})" for k, v in hits.items())
    ctx.checkpoint(f"Repairing voice-rule breaks: calling {model}", llm=True)
    try:
        rep = CL_REPAIR(values=values, hits=hits, voice_guide=voice_text, model=model)
    except Exception as exc:  # optional step
        print(f"CL REPAIR FAILED [{label}]: {exc}")
        return values, [f"Voice-rule repair failed ({exc}); flagged: {flagged}."]
    still = strip_list_hits({k: rep["values"][k] for k in hits})
    note = f"Voice-rule repair rewrote {len(rep['changed'])} value(s) flagged for {flagged}."
    if still:
        note += f" Still flagged: {', '.join(still)}."
    return rep["values"], [note]


def _generate_template_mode(
    ctx: runs.RunContext,
    req: CoverLetterGenerateRequest,
    cl: dict,
    template_path: Path,
    *,
    model: str,
    retry_model: str,
    faux: bool,
    job_posting: str,
    target: str,
    keywords: list[str],
    acc: str,
    masked_resume: str,
    voice_text: str,
    voice_source: str,
) -> CoverLetterResponse:
    fmt = cl["file_format"]
    out_dir = ctx.workdir
    handler_cls = _handler_class(fmt)

    fields, sensitive_fields = _split_placeholder_dicts(
        cl["placeholders"], timezone=req.timezone,
    )
    handler = _handler_for(fmt, template_path, out_dir)
    cl_full_text = handler.get_resume_str()

    # Docx tables: requirement tables (all-placeholder rows) become row lists;
    # any other table keeps the table-action protocol.
    list_tables: list[dict] = []
    action_state: list[dict] | None = None
    if fmt == "docx":
        state = table_actions.extract_state(template_path)
        list_tables = table_actions.find_list_tables(state, set(fields))
        for lt in list_tables:
            lt["current_rows"] = [[fields[k] for k in row] for row in lt["cell_keys"]]
        list_indices = {lt["table_index"] for lt in list_tables}
        if any(t["table_index"] not in list_indices for t in state):
            action_state = state
    cell_keys = {k for lt in list_tables for row in lt["cell_keys"] for k in row}
    llm_fields = {k: v for k, v in fields.items() if k not in cell_keys}

    # Page constraints only exist for paged formats.
    pages = req.pages if fmt in ("docx", "tex") else None

    payload = {
        "cover_letter": cl_full_text,
        "placeholders": llm_fields,
        "tailored_resume": masked_resume,
        "job_posting": job_posting,
        "target": target or "(not stated)",
        "acc": acc,
        "keywords": keywords,
        "faux": faux,
    }

    run_ts = int(time.time())
    output_id = uuid.uuid4().hex[:8]
    run_meta = build_run_meta(
        model=model, posting="web-cl", mod_deg_value="na", faux=faux, timestamp=run_ts,
    )

    ctx.checkpoint(f"Calling {model}", llm=True)
    # Same contract as /tailor: provider failures are a 502 with the real
    # message (and logged in full), not an opaque ASGI 500.
    resp = _llm_or_502(
        f"CL {req.session_id} model={model}", CL_CALL_TEMPLATE,
        payload, model=model, page_hint=pages,
        table_state=action_state, list_tables=list_tables,
        voice_guide=voice_text, cl_instructions=req.cl_instructions,
    )
    ctx.checkpoint("Checking the letter")
    ph = {k: (resp["placeholders"].get(k) or v) for k, v in llm_fields.items()}
    if fmt == "tex":
        ph = _normalize_tex_values(ph, llm_fields)
    rows: dict = resp["tables"]

    flat, checks = _strip_list_check(
        ctx, values=_flat_values(ph, list_tables, rows), voice_text=voice_text,
        model=model, label=f"CL {req.session_id}",
    )
    ph, rows = _unflatten(flat, ph, list_tables, rows)

    # Table actions (non-requirement tables only), validated once against the
    # template's tables and re-applied to every render of this run.
    valid_actions: list[dict] = []
    action_log: list[TableActionLogEntry] = []
    proposed = resp.get("actions") or []
    if action_state is not None and proposed:
        list_indices = {lt["table_index"] for lt in list_tables}
        allowed = []
        for a in proposed:
            if a.get("table_index") in list_indices:
                action_log.append(TableActionLogEntry(
                    description=table_actions.describe_action(a), status="rejected",
                    reason="requirement tables are written through their row list",
                ))
            else:
                allowed.append(a)
        vr = table_actions.validate_actions(allowed, action_state)
        valid_actions = vr.valid
        for a in vr.valid:
            action_log.append(TableActionLogEntry(
                description=table_actions.describe_action(a), status="applied",
            ))
        for a, reason in vr.rejected:
            action_log.append(TableActionLogEntry(
                description=table_actions.describe_action(a), status="rejected", reason=reason,
            ))

    def render(cur_ph: dict, cur_rows: dict, suffix: str) -> Path:
        values = dict(cur_ph)
        for lt in list_tables:
            values.update(table_actions.list_table_context(lt, cur_rows.get(lt["id"], [])))
        clean_ctx = build_context(values, sensitive_fields)
        try:
            path = _handler_for(fmt, template_path, out_dir).post_llm_process(
                clean_ctx, metadata={**run_meta, "suffix": suffix},
            )
        except RuntimeError as exc:
            raise HTTPException(500, f"Cover letter render failed: {exc}")
        # Table changes are applied AFTER rendering (template tokens must be
        # resolved first): actions on other tables, then requirement rows.
        if valid_actions:
            table_actions.apply_actions_to_file(path, valid_actions)
        if list_tables:
            table_actions.apply_list_tables(path, list_tables, cur_rows)
        return path

    def row_note(cur_rows: dict) -> str:
        if not list_tables:
            return ""
        counts = ", ".join(f"{len(cur_rows.get(lt['id'], []))} row(s)" for lt in list_tables)
        return f" Requirement table: {counts}."

    base_fields = dict(fields)
    changes_log: list[ChangeLogEntry] = [ChangeLogEntry(
        stage="initial", label="Cover letter — initial generation",
        summary=(resp.get("changes_summary", "") + row_note(rows)).strip(),
    )]
    stages: list[dict] = [{
        "stage": "initial", "label": "Cover letter — initial generation",
        "fields": _diff_fields(ph, list_tables, rows),
    }]

    ctx.checkpoint("Rendering")
    output_path = render(ph, rows, "")
    page_info_resp: PageInfoResponse | None = None
    retry_count = 0
    attempt = 0
    while pages:
        ctx.checkpoint("Checking page count")
        pi = page_info_for(handler_cls, output_path)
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
        ctx.checkpoint("Analyzing layout for the page-fit edit")
        mbp = analyze_for(handler_cls, output_path, _flat_values(ph, list_tables, rows))
        ctx.checkpoint(f"Page-fit edit #{attempt}: calling {retry_model}", llm=True)
        fit = _llm_or_502(
            f"CL {req.session_id} model={retry_model} retry={attempt}", CL_RETRY,
            cover_letter=cl_full_text,
            placeholders=ph,
            list_tables=list_tables,
            rows=rows,
            actual_pages=pi["page_count"],
            target_pages=pages,
            last_page_fill_pct=pi["last_page_fill_pct"],
            attempt=attempt,
            max_attempts=_MAX_AUTO_RETRIES,
            mbp_analysis=mbp,
            target=target,
            model=retry_model,
            cl_instructions=req.cl_instructions,
        )
        ph = fit["placeholders"]
        if fmt == "tex":
            ph = _normalize_tex_values(ph, llm_fields)
        if list_tables:
            rows = fit["tables"]
        label = f"Cover letter — page-fit edit #{attempt}"
        changes_log.append(ChangeLogEntry(
            stage="auto_retry", label=label,
            summary=(fit.get("changes_summary", "") + row_note(rows)).strip(),
        ))
        stages.append({"stage": "auto_retry", "label": label, "fields": _diff_fields(ph, list_tables, rows)})
        ctx.checkpoint("Rendering page-fit edit")
        output_path = render(ph, rows, f"_retry{attempt}")

    ctx.checkpoint("Building preview")
    preview_html = render_preview_html(output_path, fmt)
    mod_fields = _diff_fields(ph, list_tables, rows)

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
        "table_rows": rows,
        "model": model,
        "retry_model": retry_model,
        "voice_guide": voice_source,
        "checks": checks,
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
        changes_summary=(changes_log[-1].summary or None) if changes_log else None,
        changes_log=changes_log,
        stage_diffs=_build_stage_diffs(base_fields, stages),
        table_actions=action_log,
        based_on_output_id=req.output_id,
        stale=False,
        model=model,
        retry_model=retry_model,
        voice_guide=voice_source,
        checks=checks,
    )


def _generate_freeform_mode(
    ctx: runs.RunContext,
    req: CoverLetterGenerateRequest,
    resume_placeholders: dict,
    *,
    model: str,
    retry_model: str,
    faux: bool,
    job_posting: str,
    target: str,
    keywords: list[str],
    acc: str,
    masked_resume: str,
    voice_text: str,
    voice_source: str,
) -> CoverLetterResponse:
    """No uploaded cover letter → LLM writes a fresh plain-text letter.

    The LLM never sees personal details: it writes neutral markers (one per
    sensitive resume placeholder) that are substituted locally afterwards.
    A .txt letter has no pages, so the retry model is unused here.
    """
    session_id = req.session_id

    sensitive_phs = {
        k: ph for k, ph in resume_placeholders.items() if ph["type"] == "sensitive"
    }
    markers = [_marker_for(k) for k in sensitive_phs]

    payload = {
        "tailored_resume": masked_resume,
        "job_posting": job_posting,
        "target": target or "(not stated)",
        "acc": acc,
        "keywords": keywords,
        "faux": faux,
    }
    ctx.checkpoint(f"Calling {model}", llm=True)
    resp = _llm_or_502(
        f"CL {session_id} model={model} mode=freeform", CL_CALL_FREEFORM,
        payload, markers, model=model,
        voice_guide=voice_text, cl_instructions=req.cl_instructions,
    )
    letter = resp.get("cover_letter_text") or ""
    if not letter.strip():
        raise HTTPException(502, "LLM returned an empty cover letter")

    # Strip-list repair runs on the marker version: real values never leave.
    flat, checks = _strip_list_check(
        ctx, values={"letter": letter}, voice_text=voice_text,
        model=model, label=f"CL {session_id}",
    )
    letter = flat["letter"]
    ctx.checkpoint("Writing the letter")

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
        "retry_model": retry_model,
        "voice_guide": voice_source,
        "checks": checks,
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
        changes_summary=resp.get("changes_summary") or None,
        changes_log=changes_log,
        stage_diffs=[],
        table_actions=[],
        based_on_output_id=req.output_id,
        stale=False,
        model=model,
        retry_model=retry_model,
        voice_guide=voice_source,
        checks=checks,
    )
