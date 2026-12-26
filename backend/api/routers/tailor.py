"""Template generation, tailoring (LLM pipeline), and retry endpoints."""

from __future__ import annotations

import html as html_mod
import os
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from fastapi import APIRouter, HTTPException

from backend import run_trace
from backend.constants import REMOVE_SENTINEL
from backend.llm_integration.AI_API.api_scripts.api_gateway import canonical_model_key, model_tier
from backend.llm_integration.AI_API.api_scripts.contracts import LLM_I, MOD_DEG
from backend.llm_integration.LLM_CALL import (
    CALL, DEFAULT_MODEL, KEYWORD_REPAIR, MODELS, RETRY, is_locked_key,
)
from backend.llm_integration.output_checks import (
    clean_keywords,
    dropped_keywords,
    keyword_coverage,
)
from backend.llm_integration.POSTING_CALL import declutter_or_raw
from backend.pipeline import (
    PAGE_LIMIT_HANDLERS,
    analyze_for,
    build_context,
    build_run_meta,
    page_info_for,
)
from backend.parsers_and_generators.brace_utils import (
    brace_balance,
    format_brace_culprit_report,
)
from backend.parsers_and_generators.file_type_docx import DOCXf
from backend.parsers_and_generators.file_type_tex_j2 import J2f
from backend.parsers_and_generators.file_type_txt_j2 import TXTf
from backend.parsers_and_generators.page_fit_plan import plan_fit
from backend.parsers_and_generators.resume_entries import build_removal_policy
from backend.sensitive_scan import scrub_acc

from ..reserved_placeholders import RESERVED_SENSITIVE_KEYS
from ..preview import render_preview_html
from ..models import (
    ChangeLogEntry,
    FieldDiff,
    GenerateTemplateRequest,
    GenerateTemplateResponse,
    ModelInfo,
    ModelsResponse,
    PageInfoResponse,
    RetryRequest,
    RunStartResponse,
    StageDiff,
    StageDownload,
    TailorRequest,
    TailorResponse,
)
from .. import parsee, runs, session_store

router = APIRouter()

_MOD_DEG_MAP = {m.value: m for m in MOD_DEG}


# ── helpers ─────────────────────────────────────────────────────────


def _normalize_tex_values(mod_fields: dict, original_fields: dict) -> dict:
    """For .tex files: strip trailing '}' from LLM-returned values when the LLM
    closed more braces than the original selected text had.

    This handles the common case where the LLM "completes" a partial LaTeX
    expression (e.g. turns ``\\textbf{Name`` → ``\\textbf{Name}``) when the
    template already provides the matching ``}``.  We strip the extra trailing
    ``}`` characters so the brace depth of the returned value equals that of
    the original.
    """
    result = {}
    for key, returned in mod_fields.items():
        original = original_fields.get(key, "")
        orig_bal = brace_balance(original)
        ret_val = returned
        # Strip trailing `}` while returned balance is more negative than original
        while brace_balance(ret_val) < orig_bal and ret_val and ret_val[-1] == "}":
            ret_val = ret_val[:-1]
        result[key] = ret_val
    return result


# ── diff helpers ────────────────────────────────────────────────────
#
# Only placeholder (tailor) values change between stages — the template is
# read-only — so diffs are computed per placeholder key. Each changed key
# yields a git-style hunk: the base value as the "-" side and the compared
# value as the "+" side.

def _diff_fields(base: dict, new: dict) -> list[FieldDiff]:
    """Return one FieldDiff per placeholder key whose value changed."""
    keys = list(dict.fromkeys([*base.keys(), *new.keys()]))
    diffs: list[FieldDiff] = []
    for key in keys:
        old_val = base.get(key, "") or ""
        new_val = new.get(key, "") or ""
        if old_val == new_val:
            continue
        if not old_val.strip():
            change_type = "added"
        elif not new_val.strip() or new_val.strip() == REMOVE_SENTINEL:
            change_type = "removed"
        else:
            change_type = "modified"
        diffs.append(
            FieldDiff(key=key, old=old_val, new=new_val, change_type=change_type)
        )
    return diffs


def _build_stage_diffs(base_fields: dict, stages: list[dict]) -> list[StageDiff]:
    """Build per-stage vs-original / vs-previous field diffs.

    ``stages`` is the ordered chain of render snapshots (initial → auto_retry →
    manual_retry(s)); ``base_fields`` is the pre-LLM "original" snapshot.
    """
    result: list[StageDiff] = []
    prev_fields = base_fields
    prev_label = "Original"
    for i, st in enumerate(stages, start=1):
        cur = st.get("fields") or {}
        result.append(
            StageDiff(
                stage=st["stage"],
                label=st["label"],
                stage_index=i,
                vs_original=_diff_fields(base_fields, cur),
                vs_previous=_diff_fields(prev_fields, cur),
                previous_label=prev_label,
            )
        )
        prev_fields = cur
        prev_label = st["label"]
    return result


def _reject_if_jinja_hazards(session: dict) -> None:
    """400 when the uploaded document contains pre-existing template delimiters.

    Such sequences (e.g. literal ``{{ }}`` in a docx) collide with the render
    engine: they either crash ``docxtpl``/Jinja with a TemplateSyntaxError or
    silently drop content. The frontend greys out Tailor for these sessions;
    this guard enforces the same server-side.
    """
    from .upload import ensure_hazard_fields

    session = ensure_hazard_fields(session["session_id"], session)
    visible = len(session.get("jinja_hazards") or [])
    hidden = session.get("hidden_hazard_count") or 0
    if visible or hidden:
        raise HTTPException(
            400,
            "Document contains pre-existing template markers "
            f"({visible} visible, {hidden} in non-displayed regions such as "
            "headers, footers, or text boxes). These conflict with the internal "
            "template engine, so tailoring is disabled for this session. Remove "
            "the markers from the source document and re-upload.",
        )


def reject_if_detached_sensitive(view: dict, what: str) -> None:
    """400 while a sensitive placeholder is detached after a file replace.

    Its text may have changed in the new file (a new phone number), and the
    leak check only knows the old text, so the new value could reach the LLM
    unmarked. The user re-attaches or discards it first.
    """
    keys = [d.get("key") for d in view.get("detached_placeholders") or []
            if d.get("type") == "sensitive"]
    if keys:
        raise HTTPException(
            400,
            f"{what} is blocked: sensitive placeholder(s) {', '.join(keys)} lost their place "
            "when the file was replaced. Re-attach them to the new text or discard them first, "
            "so no personal detail is sent to the LLM unmarked.",
        )


def _handler_for(fmt: str, template_path: Path, out_dir: Path):
    if fmt == "docx":
        return DOCXf(template_path, out_dir)
    if fmt == "txt":
        return TXTf(template_path, out_dir)
    if fmt == "tex":
        return J2f(template_path, out_dir)
    raise ValueError(f"Unknown format: {fmt}")


def _handler_class(fmt: str):
    return {"docx": DOCXf, "txt": TXTf, "tex": J2f}[fmt]


def _split_placeholder_dicts(
    placeholders: dict,
    *,
    timezone: str | None = None,
) -> tuple[dict, dict]:
    """Return (tailor_fields, sensitive_fields) from the session placeholder map."""
    from ..reserved_placeholders import inject_reserved_sensitive_values

    fields: dict[str, str] = {}
    sensitive: dict[str, str] = {}
    for key, ph in placeholders.items():
        if ph["type"] == "tailor":
            fields[key] = ph["selected_text"]
        elif ph["type"] == "sensitive":
            sensitive[key] = ph.get("value") or ph["selected_text"]
    inject_reserved_sensitive_values(sensitive, timezone=timezone)
    return fields, sensitive


def _check_pages(output_path: Path, fmt: str) -> Optional[dict]:
    pi = page_info_for(_handler_class(fmt), output_path)
    if pi is None:
        return None
    return {"page_count": pi["page_count"], "last_page_fill_pct": pi["last_page_fill_pct"]}


# ── offset-based template generation ───────────────────────────────


def _effective_runs(para) -> list:
    """All runs of a paragraph in document order, flattening hyperlink wrappers.

    ``para.text`` (the basis for raw_text offsets) concatenates the paragraph's
    ``w:r | w:hyperlink`` children in document order — but ``para.runs`` only
    returns direct ``w:r`` children, skipping runs inside ``<w:hyperlink>``.
    Walking ``iter_inner_content()`` and expanding each hyperlink's runs yields
    a run sequence whose concatenated text is exactly ``para.text``, so offset
    windowing stays aligned and hyperlinked text (emails, URLs) is replaceable.
    The hyperlink element itself is untouched — only its display-text runs are
    edited — so links survive template generation and rendering.
    """
    from docx.text.hyperlink import Hyperlink

    runs: list = []
    for item in para.iter_inner_content():
        if isinstance(item, Hyperlink):
            runs.extend(item.runs)
        else:
            runs.append(item)
    return runs


def _replace_in_docx_paragraph(para, local_start: int, local_end: int, token: str) -> bool:
    """Replace characters [local_start:local_end] in a DOCX paragraph's runs.

    Returns True when a replacement was made; False when the span could not be
    mapped onto any run (callers must treat that as an error — a silent no-op
    here previously leaked unreplaced sensitive text to the LLM).
    """
    runs = _effective_runs(para)
    if not runs:
        return False

    cum = []
    pos = 0
    for run in runs:
        cum.append(pos)
        pos += len(run.text)

    first = last = None
    for i, run in enumerate(runs):
        rs = cum[i]
        re_ = rs + len(run.text)
        if rs < local_end and re_ > local_start:
            if first is None:
                first = i
            last = i

    if first is None:
        return False

    first_run = runs[first]
    first_rs = cum[first]
    prefix = first_run.text[: local_start - first_rs]

    last_run = runs[last]
    last_rs = cum[last]
    suffix = last_run.text[local_end - last_rs :]

    if first == last:
        first_run.text = prefix + token + suffix
    else:
        first_run.text = prefix + token
        for i in range(first + 1, last):
            runs[i].text = ""
        last_run.text = suffix
    return True


def _verify_no_sensitive_leak(doc_view: dict, template_path: Path) -> None:
    """Backstop privacy guard: 400 when sensitive text survives templating.

    Extracts the generated template's text with the same extractor that later
    builds ``full_resume`` for the LLM (``visible_text``: body + table cells
    for docx; plain read for txt/tex) and fails loudly if any sensitive
    placeholder's captured text is still present. This catches both mapping
    bugs and second, unmarked occurrences of the same sensitive string in the
    visible document — either would otherwise be sent to the LLM. Copies in a
    docx header/footer/text box are fine: that text is never sent.

    *doc_view* is the dict holding the document's placeholders/file_format —
    the session root for the resume, or the ``cover_letter`` sub-document.
    """
    sensitive = [
        ph for ph in doc_view["placeholders"].values() if ph["type"] == "sensitive"
    ]
    if not sensitive:
        return

    if doc_view["file_format"] == "docx":
        from backend.parsers_and_generators.docx_structure import visible_text

        text = visible_text(template_path)
    else:
        text = template_path.read_text(encoding="utf-8")

    leaked = [
        ph["key"]
        for ph in sensitive
        if ph["selected_text"] and ph["selected_text"] in text
    ]
    if leaked:
        raise HTTPException(
            400,
            "Sensitive placeholder(s) still present in the generated template: "
            f"{', '.join(leaked)}. The captured text appears in the document "
            "after tokenization — possibly a second, unmarked occurrence of the "
            "same text (check tables and repeated mentions, and mark them too). "
            "Aborted to avoid sending sensitive data to the LLM.",
        )


def write_template(view: dict, original: Path, template: Path) -> None:
    """Insert placeholder tokens from *view* into a copy of *original* at *template*.

    Doc-agnostic: *view* is the resume (session root) or the ``cover_letter``
    sub-document, which share the same offset contract and placeholder model.
    Pure with respect to the session: it never touches ``session.json``, so
    runs can write their own snapshot template into their run folder.
    """
    fmt = view["file_format"]
    phs = view["placeholders"]
    template.parent.mkdir(parents=True, exist_ok=True)

    sorted_phs = sorted(phs.values(), key=lambda p: p["start_offset"], reverse=True)

    if fmt in ("txt", "tex"):
        with open(original, "r", encoding="utf-8") as f:
            content = f.read()

        for ph in sorted_phs:
            if fmt == "tex":
                # KNOB-MIRROR delimiters: tokens written into generated templates (tex here; txt + docx just below)
                token = "((( " + ph["key"] + " )))"
            else:
                token = "{{ " + ph["key"] + " }}"
            content = (
                content[: ph["start_offset"]] + token + content[ph["end_offset"] :]
            )

        with open(template, "w", encoding="utf-8") as f:
            f.write(content)

    elif fmt == "docx":
        from docx import Document

        from backend.parsers_and_generators.docx_structure import iter_document_paragraphs

        shutil.copy2(original, template)
        word_doc = Document(str(template))

        # Paragraph sequence MUST mirror the raw_text the document's offsets
        # were computed against. v2 (sessions with table support) includes
        # table-cell paragraphs in document order; older sessions' raw_text
        # was body-paragraphs-only, so keep the legacy walk for them.
        if view.get("docx_structure") == "v2":
            paragraphs = list(iter_document_paragraphs(word_doc))
        else:
            paragraphs = list(word_doc.paragraphs)
        para_offsets: list[tuple[int, int]] = []
        offset = 0
        for para in paragraphs:
            plen = len(para.text)
            para_offsets.append((offset, offset + plen))
            offset += plen + 1

        failed: list[str] = []
        for ph in sorted_phs:
            s, e = ph["start_offset"], ph["end_offset"]
            token = "{{ " + ph["key"] + " }}"

            replaced = False
            for pi, (ps, pe) in enumerate(para_offsets):
                if ps <= s < pe:
                    local_s = s - ps
                    local_e = min(e, pe) - ps
                    replaced = _replace_in_docx_paragraph(
                        paragraphs[pi], local_s, local_e, token
                    )
                    break

            if not replaced:
                failed.append(ph["key"])

        if failed:
            raise HTTPException(
                400,
                "Couldn't insert placeholder token(s) into the document: "
                f"{', '.join(sorted(failed))}. The selected text couldn't be "
                "mapped back onto the document's runs. Aborted so no "
                "placeholder is silently left untailored (or, if sensitive, "
                "leaked to the LLM).",
            )

        word_doc.save(str(template))

    _verify_no_sensitive_leak(view, template)


def _generate_template_files(session_id: str, session: dict, doc: str = "resume") -> None:
    """Write the session-level template (``/generate-template`` preview only).

    Runs never use this file: each run snapshots its own template into its
    run folder (``snapshot_template``) so later edits can't race with it.
    """
    view = session if doc == "resume" else session["cover_letter"]
    write_template(
        view,
        session_store.original_file_path(session_id, doc),
        session_store.template_file_path(session_id, doc),
    )
    if doc == "resume":
        session_store.update_session(session_id, {"template_generated": True})
    else:
        session_store.update_cover_letter(session_id, {"template_generated": True})


def snapshot_template(session_id: str, view: dict, doc: str, workdir: Path) -> Path:
    """Generate *view*'s template into a run's *workdir*; return its path.

    The file keeps the session template's name (``template.docx``,
    ``cl_template.tex.j2``, ...) so output filenames are unchanged.
    """
    name = session_store.template_file_path(session_id, doc).name
    template = workdir / name
    write_template(view, session_store.original_file_path(session_id, doc), template)
    return template


def _session_or_404(session_id: str) -> dict:
    try:
        return session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")


def start_snapshot_run(
    session_id: str,
    kind: str,
    prepare: Callable[[Path], Callable[[runs.RunContext], object]],
) -> RunStartResponse:
    """Shared start sequence for every run endpoint.

    *prepare(workdir)* does the fast, synchronous part (template snapshot,
    validation that should fail with an immediate 4xx) and returns the
    pipeline function the background thread will run.
    """
    runs.ensure_idle(session_id)
    run_id = runs.new_run_id()
    workdir = session_store.run_dir(session_id, run_id)
    try:
        pipeline_fn = prepare(workdir)
        rec = runs.start_run(session_id, kind, pipeline_fn, run_id=run_id, workdir=workdir)
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return RunStartResponse(run_id=rec.run_id, kind=rec.kind, status=rec.status)


def _commit_resume_output(session_id: str, output_info: dict) -> None:
    """Persist a resume output; any existing cover letter is now stale."""
    with session_store.session_lock(session_id):
        session_store.add_output(session_id, output_info)
        session_store.mark_cover_letter_stale(session_id)


def _llm_or_502(label: str, fn, *args, **kwargs):
    """Call an LLM function; provider failures become a 502 with the real
    message (logged in full: the UI toast is width-clipped)."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        print(f"LLM CALL FAILED [{label}]: {exc}")
        raise HTTPException(502, f"LLM call failed: {exc}") from exc


def _render_or_500(handler, ctx_values: dict, metadata: dict, what: str) -> Path:
    try:
        return handler.post_llm_process(ctx_values, metadata=metadata)
    except RuntimeError as exc:
        raise HTTPException(500, f"Render failed ({what}): {exc}") from exc


def resolve_model_or_400(model: str | None, fallback: str) -> str:
    """*model* if given (400 when unknown), else *fallback*."""
    selected = canonical_model_key(model or fallback)
    if selected not in MODELS:
        raise HTTPException(400, f"Unknown model: {selected}")
    return selected


def posting_for_run(ctx: runs.RunContext, session: dict, job_posting: str, model: str) -> dict:
    """The decluttered posting for this run: reused from an earlier output of
    this session with the same raw posting, otherwise one declutter call.

    Returns ``{posting, company, role, status}``; any declutter failure falls
    back to the raw posting (status says so), so it never blocks a tailor.
    """
    for out in reversed(session.get("outputs") or []):
        if out.get("job_posting") == job_posting and out.get("posting_clean"):
            return {
                "posting": out["posting_clean"],
                "company": out.get("posting_company") or "",
                "role": out.get("posting_role") or "",
                "status": "cached",
            }
    ctx.checkpoint(f"Decluttering the posting with {model}", llm=True)
    return declutter_or_raw(job_posting, model=model)


def target_line(company: str, role: str) -> str:
    """'Role at Company' for the page-fit prompts (either part may be empty)."""
    if role and company:
        return f"{role} at {company}"
    return role or company


def output_insights(output_info: dict) -> dict:
    """TailorResponse fields describing what the LLM saw and found: the key
    words, which of them the final values lack, and the decluttered posting."""
    keywords = output_info.get("keywords") or []
    _, missing = keyword_coverage(keywords, output_info.get("mod_fields") or {})
    return {
        "keywords": keywords,
        "keywords_missing": missing,
        "posting_clean": output_info.get("posting_clean"),
        "declutter_status": output_info.get("declutter_status"),
        "retry_model": output_info.get("retry_model"),
    }


# KNOB fit.max_passes: page-fit LLM passes per run (the automatic edit in /tailor and each manual retry)
MAX_FIT_PASSES = 3
# KNOB fit.max_prune_renders: renders spent trying to undo edits once the page fits
MAX_PRUNE_RENDERS = 8


def _editable_keys(fields: dict) -> list[str]:
    """Keys a page-fit pass may shorten: not locked, not empty, not removed."""
    return [k for k, v in fields.items()
            if not is_locked_key(k) and isinstance(v, str) and v.strip()
            and REMOVE_SENTINEL not in v]


def _info_lost(before: str, after: str) -> tuple[int, int]:
    """Sort key for undoing edits: deletions first, then the biggest cuts."""
    return (1 if after == REMOVE_SENTINEL else 0, len(before or "") - len(after or ""))


def _page_fit_edit(
    ctx: runs.RunContext,
    *,
    label: str,
    rendered_path: Path,
    fields_before: dict,
    original_fields: dict,
    sensitive_fields: dict,
    full_resume: str,
    fmt: str,
    template_path: Path,
    out_dir: Path,
    metadata: dict,
    pi: dict,
    pages: int,
    attempt: int,
    target: str,
    content_brief: str,
    keywords: list[str],
    mod_deg,
    model: str,
    additional_instructions: str,
    final_instructions: str,
) -> dict:
    """Fit the page with as few edits as possible (page_fit_plan.py has the planner).

    1. Up to ``MAX_FIT_PASSES`` passes: measure the layout, plan the cheapest
       one-line edits that should recover the overflow (``plan_fit``), have
       RETRY shorten exactly those keys, render, re-measure. Each pass checks
       which planned edits really lost a line; misses are planned again with a
       note, successes are not planned twice. Passes stop once it fits.
       Deletion is offered only in the first pass of a manual retry
       (*attempt* > 1), and RETRY's guards still apply.
    2. Once it fits, undo edits one at a time (deletions and the biggest cuts
       first) and keep each undo whose render still fits, so only the edits
       the page actually needs survive.
    3. Key-word repair when the fitting result trimmed key words away; kept
       only if its render still fits.

    Returns ``{fields, output_path, pi, summary, keywords_dropped, passes}``.
    """
    removal_policy = build_removal_policy(template_path, fmt, fields_before)
    handler_cls = _handler_class(fmt)
    base_suffix = metadata.get("suffix", "")
    fields, output_path, cur_pi = fields_before, rendered_path, pi
    summaries: list[str] = []
    shortened: set[str] = set()       # keys that lost a line during this run
    notes: dict[str, str] = {}        # per-key hints for the next plan
    last_planned: dict[str, int] = {}  # key -> line count when it was planned
    passes = 0

    def fits(info) -> bool:
        return bool(info) and info.get("page_count") is not None and info["page_count"] <= pages

    for n in range(1, MAX_FIT_PASSES + 1):
        if fits(cur_pi) or (n > 1 and not cur_pi):
            break
        ctx.checkpoint(f"Page-fit pass {n}: analyzing layout")
        mbp = analyze_for(handler_cls, output_path, fields)
        if mbp is None and n > 1:
            break  # without a measurement a further pass would be blind
        if mbp is not None and last_planned:
            lines_now = {d.key: d.visual_line_count for d in mbp.mbp_details}
            for key, before in last_planned.items():
                if fields.get(key) == REMOVE_SENTINEL:
                    continue
                if lines_now.get(key, 1) >= before:
                    notes[key] = (f"An earlier edit shortened it to {len(fields[key])} characters "
                                  f"but it still wraps to {lines_now[key]} lines.")
                else:
                    shortened.add(key)
                    notes.pop(key, None)
        editable = _editable_keys(fields)
        page_count = cur_pi.get("page_count") if cur_pi else None
        plan = plan_fit(mbp, pages_now=page_count, target_pages=pages, editable=editable,
                        exclude=shortened, notes=notes)
        if plan is not None and not plan.selected:
            # Every untouched candidate is used up: allow a second line off one.
            plan = plan_fit(mbp, pages_now=page_count, target_pages=pages,
                            editable=editable, notes=notes)
        if n > 1 and (plan is None or not plan.selected):
            break
        planned_lines = {e.key: e.lines_now for e in plan.selected} if plan else {}
        run_trace.event(
            "fit_plan", label=label, pass_n=n, pages_now=page_count, target=pages,
            required_pt=plan.required_pt if plan else None,
            planned_pt=plan.planned_pt if plan else None,
            selected=plan.selected if plan else [], notes=dict(notes),
            already_shortened=sorted(shortened), analysis=mbp is not None,
        )

        ctx.checkpoint(f"Page-fit pass {n} of up to {MAX_FIT_PASSES}: calling {model}", llm=True)
        resp = _llm_or_502(
            label, RETRY,
            placeholders=fields,
            resume_skeleton=full_resume,
            actual_pages=page_count,
            target_pages=pages,
            last_page_fill_pct=(cur_pi or {}).get("last_page_fill_pct", 0.5),
            mbp_analysis=mbp,
            removal_policy=removal_policy,
            attempt=attempt + n - 1,
            plan=plan,
            allow_removals=attempt > 1 and n == 1,
            target=target,
            content_brief=content_brief,
            keywords=keywords,
            mod_deg=mod_deg,
            file_format=fmt,
            model=model,
            additional_instructions=additional_instructions,
            final_instructions=final_instructions,
        )
        passes = n
        if resp.get("changes_summary"):
            summaries.append(resp["changes_summary"])
        if not resp["edits"]:
            break
        new_fields = resp["placeholders"]
        if fmt == "tex":
            new_fields = _normalize_tex_values(new_fields, original_fields)
        ctx.checkpoint(f"Page-fit pass {n}: rendering")
        suffix = base_suffix if n == 1 else f"{base_suffix}_p{n}"
        output_path = _render_or_500(
            _handler_for(fmt, template_path, out_dir),
            build_context(new_fields, sensitive_fields),
            {**metadata, "suffix": suffix}, "page-fit edit",
        )
        ctx.checkpoint("Checking page count")
        cur_pi = _check_pages(output_path, fmt)
        run_trace.event("pages", stage=f"fit pass {n}", target=pages, info=cur_pi, path=output_path,
                        edited={k: {"before": fields.get(k), "after": new_fields.get(k)}
                                for k in new_fields if new_fields.get(k) != fields.get(k)})
        # Planned keys this pass actually changed: checked by the next analysis.
        last_planned = {k: lines for k, lines in planned_lines.items()
                        if new_fields.get(k) != fields.get(k)}
        fields = new_fields

    if len(summaries) > 1:
        summary = " ".join(f"Pass {i}: {text}" for i, text in enumerate(summaries, start=1))
    else:
        summary = summaries[0] if summaries else ""

    # Undo edits the page does not need. Deletions and the biggest cuts are
    # tried first, since they lose the most; each undo is kept only when its
    # render still fits.
    if fits(cur_pi):
        changed = sorted(
            (k for k, v in fields.items() if v != fields_before.get(k) and k in fields_before),
            key=lambda k: _info_lost(fields_before[k], fields[k]), reverse=True,
        )[:MAX_PRUNE_RENDERS]
        kept: list[str] = []
        for index, key in enumerate(changed, start=1):
            ctx.checkpoint(f"Checking whether edit {index} of {len(changed)} is needed")
            trial = {**fields, key: fields_before[key]}
            try:
                trial_path = _handler_for(fmt, template_path, out_dir).post_llm_process(
                    build_context(trial, sensitive_fields),
                    metadata={**metadata, "suffix": f"{base_suffix}_restore{index}"},
                )
                trial_pi = _check_pages(trial_path, fmt)
            except Exception as exc:  # optional step: a failure keeps the fitting render
                print(f"EDIT UNDO FAILED [{label}] {key}: {exc}")
                continue
            run_trace.event("undo_trial", key=key, info=trial_pi, kept_original=fits(trial_pi))
            if fits(trial_pi):
                fields, output_path, cur_pi = trial, trial_path, trial_pi
                kept.append(key)
        if kept:
            summary = (summary + " Kept the original text for " + ", ".join(kept)
                       + " after rendering confirmed the page still fits without those edits.").strip()

    lost = dropped_keywords(keywords, fields_before, fields) if keywords else []
    if lost and fits(cur_pi):
        mentions = {
            k: v for k, v in fields_before.items()
            if isinstance(v, str) and keyword_coverage(lost, {k: v})[0]
        }
        ctx.checkpoint(f"Restoring key words: calling {model}", llm=True)
        try:
            rep = KEYWORD_REPAIR(
                placeholders=fields, missing_keywords=lost,
                previous_mentions=mentions, file_format=fmt, model=model,
            )
        except Exception as exc:  # optional step: a failure keeps the plain edit
            print(f"KEYWORD REPAIR FAILED [{label}]: {exc}")
            rep = None
        if rep and rep["edits"]:
            ctx.checkpoint("Rendering key-word repair")
            rep_fields = rep["placeholders"]
            if fmt == "tex":
                rep_fields = _normalize_tex_values(rep_fields, original_fields)
            try:
                rep_path = _handler_for(fmt, template_path, out_dir).post_llm_process(
                    build_context(rep_fields, sensitive_fields),
                    metadata={**metadata, "suffix": f"{base_suffix}_kw"},
                )
            except RuntimeError as exc:
                print(f"KEYWORD REPAIR RENDER FAILED [{label}]: {exc}")
                rep_path = None
            rep_pi = _check_pages(rep_path, fmt) if rep_path else None
            run_trace.event("keyword_repair", missing=lost, edits=rep["edits"], info=rep_pi,
                            accepted=fits(rep_pi))
            if fits(rep_pi):
                still_lost = dropped_keywords(lost, fields_before, rep_fields)
                restored = [k for k in lost if k not in still_lost]
                fields, output_path, cur_pi = rep_fields, rep_path, rep_pi
                if restored:
                    summary = (summary + f" Key words restored afterwards: {', '.join(restored)}.").strip()

    return {
        "fields": fields,
        "output_path": output_path,
        "pi": cur_pi,
        "summary": summary,
        "keywords_dropped": dropped_keywords(keywords, fields_before, fields) if keywords else [],
        "passes": passes,
    }


@router.post("/generate-template", response_model=GenerateTemplateResponse)
def generate_template(body: GenerateTemplateRequest):
    session = _session_or_404(body.session_id)

    if not session["placeholders"]:
        raise HTTPException(400, "No placeholders defined — mark regions first")

    _reject_if_jinja_hazards(session)
    reject_if_detached_sensitive(session, "Generating the template")

    _generate_template_files(body.session_id, session)
    template_path = session_store.template_file_path(body.session_id)
    preview: str | None = None
    try:
        with open(template_path, "r", encoding="utf-8") as f:
            preview = f.read()[:4000]
    except Exception:
        pass

    return GenerateTemplateResponse(
        success=True,
        template_preview=preview,
        message="Template generated successfully",
    )


# ── tailor ──────────────────────────────────────────────────────────


@router.post("/tailor", response_model=RunStartResponse, status_code=202)
def tailor(req: TailorRequest):
    """Start a resume tailoring run. Poll ``GET /runs/{run_id}`` for the
    ``TailorResponse``; cancel with ``POST /runs/{run_id}/cancel``."""
    session = _session_or_404(req.session_id)
    if not session["placeholders"]:
        raise HTTPException(400, "No placeholders defined")
    _reject_if_jinja_hazards(session)
    reject_if_detached_sensitive(session, "Tailoring")
    parsee.check_parsee(session)

    model = resolve_model_or_400(req.model, DEFAULT_MODEL)
    # The retry model also runs the posting declutter; empty = same as model.
    retry_model = resolve_model_or_400(req.retry_model, model)

    def prepare(workdir: Path):
        # The session dict loaded above IS the snapshot: placeholders, format
        # and structure as of this click. Later edits only affect later runs.
        template_path = snapshot_template(req.session_id, session, "resume", workdir)
        parsee_template = (
            snapshot_template(req.session_id, session["parsee"], "parsee", workdir)
            if parsee.is_parsee_session(session) else None
        )
        return lambda ctx: _tailor_pipeline(
            ctx, req, session, template_path, model, retry_model, parsee_template,
        )

    return start_snapshot_run(req.session_id, "tailor", prepare)


def _tailor_pipeline(
    ctx: runs.RunContext,
    req: TailorRequest,
    session: dict,
    template_path: Path,
    model: str,
    retry_model: str,
    parsee_template: Path | None = None,
) -> TailorResponse:
    fmt = session["file_format"]
    out_dir = ctx.workdir
    placeholders_snapshot = session["placeholders"]

    fields, sensitive_fields = _split_placeholder_dicts(
        placeholders_snapshot, timezone=req.timezone,
    )
    handler = _handler_for(fmt, template_path, out_dir)
    handler_cls = _handler_class(fmt)
    full_resume = handler.get_resume_str()
    removal_policy = build_removal_policy(template_path, fmt, fields)

    # KNOB-MIRROR moddeg.default: fallback for an unknown moddeg value
    mod_deg = _MOD_DEG_MAP.get(req.moddeg, MOD_DEG.LOW)

    posting = posting_for_run(ctx, session, req.job_posting, retry_model)
    posting_fields = {
        "posting_clean": posting["posting"],
        "posting_company": posting["company"],
        "posting_role": posting["role"],
        "declutter_status": posting["status"],
    }

    payload: LLM_I = {
        "full_resume": full_resume,
        "placeholders": fields,
        "mod_deg": mod_deg,
        "faux": req.faux,
        "job_posting": posting["posting"],
        "acc": scrub_acc(
            req.acc, sensitive_fields, where=req.session_id, skip=RESERVED_SENSITIVE_KEYS,
        ),
    }

    page_hint = req.pages if (req.pages and handler_cls in PAGE_LIMIT_HANDLERS) else None

    ctx.checkpoint(f"Calling {model}", llm=True)
    llm_resp = _llm_or_502(
        f"{req.session_id} model={model}", CALL,
        payload,
        model=model,
        page_hint=page_hint,
        file_format=fmt,
        removal_policy=removal_policy,
        additional_instructions=req.additional_instructions,
        final_instructions=req.final_instructions,
    )
    # A reply that arrives after Cancel stops here: nothing is rendered or saved.
    ctx.checkpoint("Rendering")
    mod_fields = llm_resp["placeholders"]
    if fmt == "tex":
        mod_fields = _normalize_tex_values(mod_fields, fields)
    keywords = clean_keywords(llm_resp.get("key_words_identified"))
    initial_summary: str = llm_resp.get("changes_summary", "")
    changes_log: list[ChangeLogEntry] = [
        ChangeLogEntry(
            stage="initial",
            label="Initial tailoring",
            text="",
            summary=initial_summary,
        )
    ]
    changes_summary: str = initial_summary
    target = target_line(posting["company"], posting["role"])

    # Parsee sessions: the ParseeResume takes these first-pass values (before
    # page fitting); its own placeholders are written alongside page fitting.
    parsee_job: parsee.ParseeJob | None = None
    parsee_entry: dict | None = None
    if parsee_template is not None:
        try:
            parsee_job = parsee.job_for_tailor(
                session=session, template_path=parsee_template, first_pass=dict(mod_fields),
                recruiter_sensitive=sensitive_fields, timezone=req.timezone,
                posting=posting["posting"], target=target, keywords=keywords,
                content_brief=initial_summary, acc=req.acc, mod_deg=mod_deg, faux=req.faux,
                model=model, additional_instructions=req.additional_instructions,
                final_instructions=req.final_instructions, where=req.session_id,
            )
            parsee_job.start()
        except Exception as exc:
            print(f"PARSEE PREPARE FAILED [{req.session_id}]: {exc}")
            parsee_entry = {"status": "failed", "error": f"Could not prepare the ParseeResume: {exc}"}
    run_info = {
        "retry_model": retry_model,
        "keywords": keywords,
        **posting_fields,
    }

    # Per-stage placeholder-value snapshots for diffing. ``fields`` here is the
    # pre-LLM "original" baseline; ``mod_fields`` is the initial tailoring.
    base_fields: dict = dict(fields)
    stages: list[dict] = [
        {"stage": "initial", "label": "Initial tailoring", "fields": dict(mod_fields)}
    ]

    run_ts = int(time.time())
    output_id = uuid.uuid4().hex[:8]
    run_meta = build_run_meta(
        model=model, posting="web", mod_deg_value=mod_deg.value,
        faux=req.faux, timestamp=run_ts,
    )
    # Ties the output to its run folder + the exact template/placeholders it
    # was made from (retries and cover letters reuse them, not the live session).
    run_fields = {
        "run_id": ctx.run_id,
        "run_dir": str(out_dir),
        "template_path": str(template_path),
        "placeholders_snapshot": placeholders_snapshot,
    }

    clean_ctx = build_context(mod_fields, sensitive_fields)
    render_error: str | None = None
    try:
        output_path = handler.post_llm_process(clean_ctx, metadata=run_meta)
    except RuntimeError as exc:
        ctx.checkpoint()
        render_error = str(exc)
        # Return partial response: LLM succeeded but render failed.
        # Build a .tex source preview so the user still sees the output.
        tex_source_preview = ""
        candidates: list = []
        try:
            # The rendered .tex was written before gen_pdf was called; find it
            # (this run's folder holds only this run's files).
            candidates = sorted(
                out_dir.glob("*.tex"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                tex_source_preview = candidates[0].read_text(encoding="utf-8")
        except Exception:
            pass

        # Fast deterministic hints (no LLM): likely .tex line(s) + placeholders
        # whose brace depth drifted vs the pre-tailor values.
        culprit_report = format_brace_culprit_report(
            tex_source_preview or None,
            mod_fields,
            fields,
        )
        if culprit_report:
            render_error = f"{render_error}\n\n{culprit_report}"
        print(f"RENDER ERROR [{req.session_id}/{output_id}]: {render_error}")

        # Always surface the real cause first — the badge tooltip used to be
        # the only place that showed it, which made brace/pdflatex failures
        # look like a generic "couldn't render" mystery.
        err_block = (
            '<div class="mb-3 rounded border border-red-800/70 bg-red-950/50 p-3">'
            '<p class="text-red-300 text-sm font-semibold mb-1">PDF render failed</p>'
            f'<p class="text-red-200/90 text-xs whitespace-pre-wrap leading-relaxed">'
            f"{html_mod.escape(render_error)}</p>"
            "</div>"
        )
        if tex_source_preview:
            preview_html = (
                err_block
                + '<p class="text-amber-400/90 text-xs mb-2">'
                "Showing raw LaTeX source below (no PDF was produced).</p>"
                f'<pre class="text-xs text-gray-300 whitespace-pre-wrap overflow-x-auto">'
                f"{html_mod.escape(tex_source_preview)}</pre>"
            )
        else:
            preview_html = err_block

        output_info = {
            "output_id": output_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "file_path": str(candidates[0]) if tex_source_preview else "",
            "mod_fields": mod_fields,
            "page_info": None,
            "retry_number": 0,
            "model": model,
            "moddeg": mod_deg.value,
            "faux": req.faux,
            "pages": req.pages,
            "job_posting": req.job_posting,
            "acc": req.acc,
            "changes_log": [e.model_dump() for e in changes_log],
            "render_error": render_error,
            "base_fields": base_fields,
            "stages": stages,
            **run_info,
            **run_fields,
        }
        ctx.commit(lambda: session_store.add_output(req.session_id, output_info))

        return TailorResponse(
            output_id=output_id,
            preview_html=preview_html,
            download_url=f"/api/output/{req.session_id}/{output_id}/download",
            page_info=None,
            can_retry=False,
            retry_number=0,
            changes_summary=changes_summary or None,
            changes_log=changes_log,
            render_error=render_error,
            **output_insights(output_info),
            stage_diffs=_build_stage_diffs(base_fields, stages),
            stage_downloads=[
                StageDownload(
                    stage="initial",
                    label="Stage 1 — Initial (.tex source only, PDF render failed)",
                    tex_url=f"/api/output/{req.session_id}/{output_id}/download/stage/initial/tex"
                    if tex_source_preview else None,
                )
            ],
        )

    page_info_resp: PageInfoResponse | None = None
    can_retry = False
    retry_number = 0

    # Preserve initial output path before any auto-retry overwrites it.
    initial_output_path: Path | None = output_path

    if req.pages and handler_cls in PAGE_LIMIT_HANDLERS:
        ctx.checkpoint("Checking page count")
        pi = _check_pages(output_path, fmt)
        run_trace.event("pages", stage="initial", target=req.pages, info=pi, path=output_path)

        if pi:
            within = pi["page_count"] <= req.pages
            page_info_resp = PageInfoResponse(
                page_count=pi["page_count"],
                last_page_fill_pct=pi["last_page_fill_pct"],
                target_pages=req.pages,
                within_target=within,
            )

            if not within:
                fit = _page_fit_edit(
                    ctx,
                    label=f"{req.session_id} model={retry_model} auto_retry",
                    rendered_path=output_path,
                    fields_before=mod_fields,
                    original_fields=fields,
                    sensitive_fields=sensitive_fields,
                    full_resume=full_resume,
                    fmt=fmt,
                    template_path=template_path,
                    out_dir=out_dir,
                    metadata={**run_meta, "suffix": "_retry"},
                    pi=pi,
                    pages=req.pages,
                    attempt=1,
                    target=target,
                    content_brief=initial_summary,
                    keywords=keywords,
                    mod_deg=mod_deg,
                    model=retry_model,
                    additional_instructions=req.additional_instructions,
                    final_instructions=req.final_instructions,
                )
                mod_fields = fit["fields"]
                output_path = fit["output_path"]
                retry_summary = fit["summary"]
                changes_summary = retry_summary or changes_summary
                retry_number = 1
                pi2 = fit["pi"]
                if pi2:
                    within2 = pi2["page_count"] <= req.pages
                    page_info_resp = PageInfoResponse(
                        page_count=pi2["page_count"],
                        last_page_fill_pct=pi2["last_page_fill_pct"],
                        target_pages=req.pages,
                        within_target=within2,
                    )
                    can_retry = not within2

                _auto_retry_label = (
                    f"Page-fit retry "
                    f"({pi['page_count']}p → target {req.pages}p)"
                )
                changes_log.append(
                    ChangeLogEntry(
                        stage="auto_retry",
                        label=_auto_retry_label,
                        text="",
                        summary=retry_summary,
                        page_count=pi2["page_count"] if pi2 else None,
                        target_pages=req.pages,
                    )
                )
                stages.append(
                    {
                        "stage": "auto_retry",
                        "label": _auto_retry_label,
                        "fields": dict(mod_fields),
                    }
                )

    if parsee_job is not None:
        if parsee_job.needs_llm:
            ctx.checkpoint(f"ParseeResume: waiting for {model}", llm=True)
        else:
            ctx.checkpoint("Building ParseeResume")
        parsee_entry = parsee_job.finish(out_dir, run_meta)

    ctx.checkpoint("Building preview")
    preview_html = render_preview_html(output_path, fmt)

    # Build per-stage download metadata.
    is_tex_fmt = fmt == "tex"
    auto_retried = retry_number > 0  # initial_output_path differs from output_path

    stage_downloads: list[StageDownload] = []
    # Stage 1 — initial
    stage_downloads.append(StageDownload(
        stage="initial",
        label="Stage 1 — Initial",
        pdf_url=f"/api/output/{req.session_id}/{output_id}/download/stage/initial",
        tex_url=f"/api/output/{req.session_id}/{output_id}/download/stage/initial/tex" if is_tex_fmt else None,
    ))
    # Stage 2 — auto-retry (only when it actually happened)
    if auto_retried:
        stage_downloads.append(StageDownload(
            stage="auto_retry",
            label="Stage 2 — Page-fit retry",
            pdf_url=f"/api/output/{req.session_id}/{output_id}/download/stage/auto_retry",
            tex_url=f"/api/output/{req.session_id}/{output_id}/download/stage/auto_retry/tex" if is_tex_fmt else None,
        ))

    output_info = {
        "output_id": output_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "file_path": str(output_path),
        "tex_path": str(output_path.with_suffix(".tex")) if is_tex_fmt else None,
        # Stored only when auto-retry produced a different file from the initial pass.
        "initial_file_path": str(initial_output_path) if auto_retried else None,
        "initial_tex_path": str(initial_output_path.with_suffix(".tex")) if (is_tex_fmt and auto_retried) else None,
        "mod_fields": mod_fields,
        "page_info": page_info_resp.model_dump() if page_info_resp else None,
        "retry_number": retry_number,
        "model": model,
        "moddeg": mod_deg.value,
        "faux": req.faux,
        "pages": req.pages,
        "job_posting": req.job_posting,
        "acc": req.acc,
        "changes_log": [e.model_dump() for e in changes_log],
        "base_fields": base_fields,
        "stages": stages,
        "parsee": parsee_entry,
        **run_info,
        **run_fields,
    }
    # The single write of this run; refused if the run was cancelled.
    ctx.commit(lambda: _commit_resume_output(req.session_id, output_info))

    stage_diffs = _build_stage_diffs(base_fields, stages)

    return TailorResponse(
        output_id=output_id,
        preview_html=preview_html,
        download_url=f"/api/output/{req.session_id}/{output_id}/download",
        page_info=page_info_resp,
        can_retry=can_retry,
        retry_number=retry_number,
        changes_summary=changes_summary or None,
        changes_log=changes_log,
        stage_downloads=stage_downloads,
        stage_diffs=stage_diffs,
        parsee=parsee.result(req.session_id, output_id, parsee_entry),
        **output_insights(output_info),
    )


# ── retry (user-initiated, indefinite) ─────────────────────────────


@router.post("/retry", response_model=RunStartResponse, status_code=202)
def retry(req: RetryRequest):
    """Start a manual page-fit retry run on a previous output."""
    session = _session_or_404(req.session_id)

    prev_output = session_store.get_output(req.session_id, req.output_id)
    if prev_output is None:
        raise HTTPException(404, "Output not found")

    if not prev_output.get("pages"):
        raise HTTPException(400, "Cannot retry without a page target")

    # The retry model picked now wins; older outputs fall back to the model
    # that tailored them.
    retry_model = resolve_model_or_400(
        req.retry_model, prev_output.get("retry_model") or prev_output["model"],
    )

    def prepare(workdir: Path):
        # Retry the output against the exact template + placeholders that made
        # it. Outputs from before runs existed fall back to the live session.
        snap_template = prev_output.get("template_path")
        snap_phs = prev_output.get("placeholders_snapshot")
        if snap_template and Path(snap_template).exists() and snap_phs is not None:
            template_path = Path(snap_template)
            placeholders = snap_phs
        else:
            template_path = snapshot_template(req.session_id, session, "resume", workdir)
            placeholders = session["placeholders"]
        return lambda ctx: _retry_pipeline(
            ctx, req, session["file_format"], prev_output, template_path, placeholders,
            retry_model,
        )

    return start_snapshot_run(req.session_id, "retry", prepare)


def _retry_pipeline(
    ctx: runs.RunContext,
    req: RetryRequest,
    fmt: str,
    prev_output: dict,
    template_path: Path,
    placeholders_snapshot: dict,
    retry_model: str,
) -> TailorResponse:
    """Manual page-fit edit on *prev_output*. Gets no ACC and no posting: only
    the current values, the layout, the key words and the tailoring summary."""
    out_dir = ctx.workdir
    pages = prev_output["pages"]

    prev_mod_fields = prev_output["mod_fields"]
    model = prev_output["model"]
    mod_deg = _MOD_DEG_MAP.get(prev_output["moddeg"], MOD_DEG.LOW)
    faux = prev_output["faux"]
    job_posting = prev_output["job_posting"]
    acc = prev_output["acc"]
    keywords = prev_output.get("keywords") or []

    original_fields, sensitive_fields = _split_placeholder_dicts(
        placeholders_snapshot, timezone=req.timezone,
    )

    handler = _handler_for(fmt, template_path, out_dir)
    full_resume = handler.get_resume_str()

    prev_pi = prev_output.get("page_info") or {}
    if prev_pi.get("page_count") is None:
        ctx.checkpoint("Measuring the previous output before retrying")
        prev_pi = _check_pages(Path(prev_output["file_path"]), fmt) or {}
    # Missing measurements must not masquerade as overflow and authorize deletion.
    actual = prev_pi.get("page_count")
    fill = prev_pi.get("last_page_fill_pct", 0.5)
    retry_number = prev_output["retry_number"] + 1

    # Carry forward the prior log and append this manual retry entry
    prev_log_raw = prev_output.get("changes_log") or []
    changes_log: list[ChangeLogEntry] = [ChangeLogEntry(**e) for e in prev_log_raw]
    initial_summary = next(
        (e.summary for e in changes_log if e.stage == "initial" and e.summary), "",
    )

    # Carry forward the per-stage field-snapshot chain for diffing. Older
    # outputs may predate this; fall back to the original fields + the previous
    # output's final field snapshot so the chain still has a "previous" entry.
    base_fields: dict = prev_output.get("base_fields") or dict(original_fields)
    stages: list[dict] = [dict(s) for s in (prev_output.get("stages") or [])]
    if not stages:
        stages = [
            {
                "stage": "initial",
                "label": "Initial tailoring",
                "fields": dict(prev_mod_fields),
            }
        ]
    run_ts = int(time.time())
    output_id = uuid.uuid4().hex[:8]
    run_meta = {
        **build_run_meta(
            model=model, posting="web", mod_deg_value=mod_deg.value,
            faux=faux, timestamp=run_ts,
        ),
        "suffix": f"_retry{retry_number}",
    }

    fit = _page_fit_edit(
        ctx,
        label=f"{req.session_id} model={retry_model} manual_retry",
        rendered_path=Path(prev_output["file_path"]),
        fields_before=prev_mod_fields,
        original_fields=original_fields,
        sensitive_fields=sensitive_fields,
        full_resume=full_resume,
        fmt=fmt,
        template_path=template_path,
        out_dir=out_dir,
        metadata=run_meta,
        pi={"page_count": actual, "last_page_fill_pct": fill},
        pages=pages,
        attempt=retry_number,
        target=target_line(prev_output.get("posting_company") or "", prev_output.get("posting_role") or ""),
        content_brief=initial_summary,
        keywords=keywords,
        mod_deg=mod_deg,
        model=retry_model,
        additional_instructions=req.additional_instructions,
        final_instructions=req.final_instructions,
    )
    new_mod = fit["fields"]
    output_path = fit["output_path"]
    changes_summary_retry: str = fit["summary"]

    page_info_resp: PageInfoResponse | None = None
    can_retry = False
    pi = fit["pi"]
    if pi:
        within = pi["page_count"] <= pages
        page_info_resp = PageInfoResponse(
            page_count=pi["page_count"],
            last_page_fill_pct=pi["last_page_fill_pct"],
            target_pages=pages,
            within_target=within,
        )
        can_retry = not within

    _manual_retry_label = (
        f"Manual retry #{retry_number} "
        f"({actual if actual is not None else '?'}p → target {pages}p)"
    )
    changes_log.append(
        ChangeLogEntry(
            stage="manual_retry",
            label=_manual_retry_label,
            text="",
            summary=changes_summary_retry,
            page_count=pi["page_count"] if pi else None,
            target_pages=pages,
        )
    )
    stages.append(
        {
            "stage": "manual_retry",
            "label": _manual_retry_label,
            "fields": dict(new_mod),
        }
    )

    ctx.checkpoint("Building preview")
    preview_html = render_preview_html(output_path, fmt)

    is_tex_fmt = fmt == "tex"
    stage_downloads: list[StageDownload] = [
        StageDownload(
            stage="manual_retry",
            label=f"Stage {len(changes_log)} — Manual retry #{retry_number}",
            pdf_url=f"/api/output/{req.session_id}/{output_id}/download/stage/manual_retry",
            tex_url=f"/api/output/{req.session_id}/{output_id}/download/stage/manual_retry/tex" if is_tex_fmt else None,
        )
    ]

    output_info = {
        "output_id": output_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "file_path": str(output_path),
        "tex_path": str(output_path.with_suffix(".tex")) if is_tex_fmt else None,
        "initial_file_path": None,
        "initial_tex_path": None,
        "mod_fields": new_mod,
        "page_info": page_info_resp.model_dump() if page_info_resp else None,
        "retry_number": retry_number,
        "model": model,
        "moddeg": mod_deg.value,
        "faux": faux,
        "pages": pages,
        "job_posting": job_posting,
        "acc": acc,
        "changes_log": [e.model_dump() for e in changes_log],
        "base_fields": base_fields,
        "stages": stages,
        "retry_model": retry_model,
        "keywords": keywords,
        "posting_clean": prev_output.get("posting_clean"),
        "posting_company": prev_output.get("posting_company"),
        "posting_role": prev_output.get("posting_role"),
        "declutter_status": prev_output.get("declutter_status"),
        "run_id": ctx.run_id,
        "run_dir": str(out_dir),
        "template_path": str(template_path),
        "placeholders_snapshot": placeholders_snapshot,
        # Retries change the RecruiterResume only; the ParseeResume carries over.
        "parsee": prev_output.get("parsee"),
    }
    ctx.commit(lambda: _commit_resume_output(req.session_id, output_info))

    stage_diffs = _build_stage_diffs(base_fields, stages)

    return TailorResponse(
        output_id=output_id,
        preview_html=preview_html,
        download_url=f"/api/output/{req.session_id}/{output_id}/download",
        page_info=page_info_resp,
        can_retry=can_retry,
        retry_number=retry_number,
        changes_summary=changes_summary_retry or None,
        changes_log=changes_log,
        stage_downloads=stage_downloads,
        stage_diffs=stage_diffs,
        parsee=parsee.result(req.session_id, output_id, output_info["parsee"]),
        **output_insights(output_info),
    )


# ── models list ─────────────────────────────────────────────────────


@router.get("/models", response_model=ModelsResponse)
async def list_models():
    # RESUMATE_ALLOWED_PROVIDERS (sandbox) hides models the gateway would refuse
    # on real calls. In fake/replay mode no real network call is sent, so show
    # the full catalog for UI testing (gateway._check_allowed still guards real calls).
    llm_mode = (os.environ.get("RESUMATE_LLM_MODE") or "real").strip()
    allowed = (
        {p.strip() for p in os.environ.get("RESUMATE_ALLOWED_PROVIDERS", "").split(",") if p.strip()}
        if llm_mode == "real"
        else set()
    )
    keys = [k for k in MODELS if not allowed or MODELS[k]["provider"] in allowed] or list(MODELS)
    return ModelsResponse(
        models=[ModelInfo(key=key, tier=model_tier(key)) for key in keys],
        default_model=DEFAULT_MODEL if DEFAULT_MODEL in keys else keys[0],
    )
