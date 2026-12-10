"""ParseeResume routes (Parsee sessions; docs/PARSEE_RESUME.md).

``POST /parsee/regenerate`` remakes one resume output's ParseeResume from what
that output stored (its first-pass values, template snapshots and posting),
so it matches the RecruiterResume it was made with, not the live session.

``POST /parsee/auto-place`` replaces every ParseeResume placeholder with
mirrors of the RecruiterResume's current placeholders, placed approximately
(``parsee_autoplace.py``).
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter, HTTPException

from backend.llm_integration.AI_API.api_scripts.contracts import MOD_DEG
from backend.pipeline import build_run_meta

from .. import parsee, parsee_autoplace, runs, session_store
from ..models import (
    ParseeAutoPlaceRequest,
    ParseeAutoPlaceResponse,
    ParseeRegenerateRequest,
    ParseeResult,
    RunStartResponse,
)
from .tailor import (
    _session_or_404,
    _split_placeholder_dicts,
    start_snapshot_run,
    target_line,
)

router = APIRouter()

_MOD_DEG_MAP = {m.value: m for m in MOD_DEG}


@router.post("/parsee/auto-place", response_model=ParseeAutoPlaceResponse)
def auto_place_mirrors(req: ParseeAutoPlaceRequest):
    """Delete every ParseeResume placeholder (detached ones included) and
    place mirrors of the RecruiterResume's placeholders where their text is
    found (approximately). Keys not found are listed; nothing else changes."""
    with session_store.session_lock(req.session_id):
        session = _session_or_404(req.session_id)
        if not parsee.is_parsee_session(session):
            raise HTTPException(400, "Not a Parsee session")
        doc = session["parsee"]
        removed = len(doc.get("placeholders") or {}) + len(doc.get("detached_placeholders") or [])
        new_phs, missing = parsee_autoplace.auto_place(
            session.get("placeholders") or {}, doc.get("raw_text", ""),
        )
        session_store.replace_all_placeholders(req.session_id, new_phs, doc="parsee")
    return ParseeAutoPlaceResponse(placed=list(new_phs), not_found=missing, removed=removed)


@router.post("/parsee/regenerate", response_model=RunStartResponse, status_code=202)
def regenerate_parsee(req: ParseeRegenerateRequest):
    """Start a run that remakes the ParseeResume of resume output
    *output_id*. Poll ``GET /runs/{run_id}`` for the ``ParseeResult``."""
    session = _session_or_404(req.session_id)
    if not parsee.is_parsee_session(session):
        raise HTTPException(400, "Only Parsee sessions have a ParseeResume")
    output = next((o for o in session.get("outputs") or [] if o["output_id"] == req.output_id), None)
    if output is None:
        raise HTTPException(404, "Resume output not found")
    entry = output.get("parsee") or {}
    template = entry.get("template_path")
    snapshot = entry.get("placeholders_snapshot")
    stages = output.get("stages") or []
    if not (template and Path(template).exists() and snapshot is not None and stages):
        raise HTTPException(
            400, "This output has no ParseeResume snapshot to regenerate from. Tailor again.",
        )

    recruiter_phs = output.get("placeholders_snapshot") or session["placeholders"]
    _, recruiter_sensitive = _split_placeholder_dicts(recruiter_phs, timezone=req.timezone)
    _, parsee_sensitive = _split_placeholder_dicts(snapshot, timezone=req.timezone)
    initial_summary = next(
        (e.get("summary") for e in output.get("changes_log") or []
         if e.get("stage") == "initial" and e.get("summary")), "",
    )
    model = output["model"]
    job = parsee.ParseeJob(
        template_path=Path(template),
        parsee_phs=snapshot,
        recruiter_phs=recruiter_phs,
        first_pass=stages[0].get("fields") or {},
        recruiter_sensitive=recruiter_sensitive,
        parsee_sensitive=parsee_sensitive,
        posting=output.get("posting_clean") or output.get("job_posting") or "",
        target=target_line(output.get("posting_company") or "", output.get("posting_role") or ""),
        keywords=output.get("keywords") or [],
        content_brief=initial_summary,
        acc=output.get("acc") or "",
        mod_deg=_MOD_DEG_MAP.get(output.get("moddeg"), MOD_DEG.LOW),
        faux=bool(output.get("faux")),
        model=model,
        additional_instructions=req.additional_instructions,
        final_instructions=req.final_instructions,
        where=req.session_id,
    )

    def prepare(_workdir: Path):
        return lambda ctx: _regenerate_pipeline(ctx, req, output, job)

    return start_snapshot_run(req.session_id, "parsee", prepare)


def _regenerate_pipeline(ctx: runs.RunContext, req: ParseeRegenerateRequest,
                         output: dict, job: parsee.ParseeJob) -> ParseeResult:
    if job.needs_llm:
        ctx.checkpoint(f"ParseeResume: calling {job.model}", llm=True)
    else:
        ctx.checkpoint("Building ParseeResume")
    run_meta = {
        **build_run_meta(
            model=output["model"], posting="web", mod_deg_value=output.get("moddeg") or "low",
            faux=bool(output.get("faux")), timestamp=int(time.time()),
        ),
    }
    entry = job.finish(ctx.workdir, run_meta)
    ctx.checkpoint("Saving")

    def persist():
        try:
            session_store.set_output_parsee(req.session_id, req.output_id, entry)
        except KeyError:
            raise HTTPException(409, "The resume output was removed; result discarded.")

    ctx.commit(persist)
    return parsee.result(req.session_id, req.output_id, entry)
