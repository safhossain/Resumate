from __future__ import annotations

import html as html_mod
import re
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ..models import DocumentElement, JinjaHazard, ParseeDocInfo, UploadResponse
from .. import session_store

router = APIRouter()


# ── Jinja-hazard detection ─────────────────────────────────────────
#
# The GUI treats uploads as plain documents and inserts placeholder tokens
# itself. Pre-existing template delimiters in the file therefore collide with
# the render engine (docx/txt use standard Jinja `{{ }}`; tex uses the custom
# `((( )))` family) — they either crash the render with a TemplateSyntaxError
# or silently vanish from the output. Detected sequences are stored on the
# session: the frontend red-highlights them and tailoring is blocked.

# KNOB-MIRROR delimiters: upload hazard scan looks for these delimiters
_JINJA_HAZARD_SEQS: dict[str, list[str]] = {
    "docx": ["{{", "}}", "{%", "%}", "{#", "#}"],
    "txt": ["{{", "}}", "{%", "%}", "{#", "#}"],
    "tex": ["(((", ")))", "{%%", "%%}", "{##", "##}"],
}


def _hazard_pattern(file_format: str) -> re.Pattern[str]:
    seqs = sorted(_JINJA_HAZARD_SEQS[file_format], key=len, reverse=True)
    return re.compile("|".join(re.escape(s) for s in seqs))


def find_jinja_hazards(text: str, file_format: str) -> list[dict]:
    """Return merged [{start, end, text}] spans of template delimiters in *text*."""
    spans: list[dict] = []
    for m in _hazard_pattern(file_format).finditer(text):
        if spans and m.start() <= spans[-1]["end"]:
            # Contiguous delimiters (e.g. `{{{{`) merge into one span.
            spans[-1]["end"] = max(spans[-1]["end"], m.end())
            spans[-1]["text"] = text[spans[-1]["start"] : spans[-1]["end"]]
        else:
            spans.append({"start": m.start(), "end": m.end(), "text": m.group(0)})
    return spans


def ensure_hazard_fields(session_id: str, session: dict) -> dict:
    """Backfill hazard fields on sessions created before hazard detection existed.

    Computed once from the stored raw_text/original file, then persisted, so
    older sessions get the same banner + tailor blocking as new uploads.
    """
    if "jinja_hazards" in session and "hidden_hazard_count" in session:
        return session
    fmt = session.get("file_format", "docx")
    raw_text = session.get("raw_text", "")
    hazards = find_jinja_hazards(raw_text, fmt)
    try:
        original = session_store.original_file_path(session_id)
        hidden = _count_hidden_hazards(original, raw_text, fmt)
    except Exception:
        hidden = 0
    return session_store.update_session(
        session_id,
        {"jinja_hazards": hazards, "hidden_hazard_count": hidden},
    )


def hidden_text_parts_for(original_path: Path, file_format: str) -> list[str]:
    """docx regions holding text the viewer doesn't show; [] for txt/tex."""
    if file_format != "docx":
        return []
    from backend.parsers_and_generators.docx_structure import hidden_text_parts

    return hidden_text_parts(original_path)


def ensure_hidden_text_fields(session_id: str, session: dict) -> dict:
    """Backfill ``hidden_text_parts`` (resume + cover letter) on older sessions."""
    updates: dict = {}
    if "hidden_text_parts" not in session:
        try:
            original = session_store.original_file_path(session_id)
            updates["hidden_text_parts"] = hidden_text_parts_for(original, session["file_format"])
        except Exception:
            updates["hidden_text_parts"] = []
    cl = session.get("cover_letter")
    if cl and "hidden_text_parts" not in cl:
        parts: list[str] = []
        if cl.get("uploaded"):
            try:
                original = session_store.original_file_path(session_id, "cover_letter")
                parts = hidden_text_parts_for(original, cl["file_format"])
            except Exception:
                parts = []
        cl = {**cl, "hidden_text_parts": parts}
        updates["cover_letter"] = cl
    if not updates:
        return session
    return session_store.update_session(session_id, updates)


def _count_hidden_hazards(original_path: Path, raw_text: str, file_format: str) -> int:
    """Count delimiter sequences living outside the visible raw_text.

    Only meaningful for docx. v2 raw_text covers body paragraphs and table
    cells, but headers, footers, text boxes, and nested tables are still not
    displayed while going through the render engine. docx2txt extracts the
    full text, so the surplus of matches over raw_text is the hidden count.
    """
    if file_format != "docx":
        return 0
    try:
        import docx2txt

        full_text = docx2txt.process(str(original_path)) or ""
    except Exception:
        return 0
    pattern = _hazard_pattern(file_format)
    total = len(pattern.findall(full_text))
    visible = len(pattern.findall(raw_text))
    return max(0, total - visible)


def _text_to_inner_html(text: str) -> str:
    """HTML-escape then convert \\t and \\n to elements the browser preserves
    in Range.toString(), so character offsets stay in sync with raw_text."""
    if not text:
        return "&nbsp;"
    h = html_mod.escape(text)
    h = h.replace("\t", '<span class="docx-tab">\t</span>')
    h = h.replace("\n", "<br>")
    return h


# ── DOCX processing ────────────────────────────────────────────────


def _para_extra_classes(para) -> str:
    """Visual-only CSS classes for a paragraph (headings, bullets)."""
    style_name = (para.style.name or "").lower()
    extra_cls = ""
    if "heading 1" in style_name:
        extra_cls = " resume-h1"
    elif "heading 2" in style_name:
        extra_cls = " resume-h2"
    elif "heading 3" in style_name:
        extra_cls = " resume-h3"

    # Detect bullet/numbered paragraphs via <w:numPr> — purely visual flag.
    _WNS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    _pPr = para._p.find(f"{{{_WNS}}}pPr")
    if _pPr is not None and _pPr.find(f"{{{_WNS}}}numPr") is not None:
        extra_cls += " resume-bullet"
    return extra_cls


def _process_docx(file_path: Path) -> tuple[str, list[dict], str]:
    """v2 docx structure: body paragraphs AND table cells, in document order.

    Each offset-mapped element is one `<div data-element-id data-offset>` per
    the offset contract (see docs/ARCHITECTURE.md). Table cells are wrapped
    in a real `<table>` scaffold for display, but the scaffold itself carries
    no offsets — only the per-cell inner divs do, so highlighting/selection
    logic treats cells exactly like paragraphs. Offsets must match
    `docx_structure.iter_document_paragraphs` (used at template-generation
    time): every paragraph — body or in-cell — advances the offset by
    len(text) + 1.
    """
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    from backend.parsers_and_generators.docx_structure import cell_text, iter_unique_cells

    doc = Document(str(file_path))
    html_parts: list[str] = []
    structure: list[dict] = []
    offset = 0
    para_i = 0
    table_i = 0

    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            text = block.text
            elem_id = f"p_{para_i}"
            para_i += 1
            html_parts.append(
                f'<div data-element-id="{elem_id}" data-offset="{offset}"'
                f' class="resume-element{_para_extra_classes(block)}">'
                f"{_text_to_inner_html(text)}</div>"
            )
            structure.append(
                {"id": elem_id, "type": "paragraph", "text": text, "offset": offset}
            )
            offset += len(text) + 1  # +1 for the \n joining elements

        elif isinstance(block, Table):
            rows_html: dict[int, list[str]] = {}
            for ri, ci, cell in iter_unique_cells(block):
                text = cell_text(cell)
                elem_id = f"t{table_i}_r{ri}_c{ci}"
                cell_div = (
                    f'<div data-element-id="{elem_id}" data-offset="{offset}"'
                    f' class="resume-element resume-cell">'
                    f"{_text_to_inner_html(text)}</div>"
                )
                rows_html.setdefault(ri, []).append(f'<td class="resume-td">{cell_div}</td>')
                structure.append(
                    {
                        "id": elem_id,
                        "type": "table_cell",
                        "text": text,
                        "offset": offset,
                    }
                )
                offset += len(text) + 1

            body = "".join(
                f"<tr>{''.join(cells)}</tr>" for _ri, cells in sorted(rows_html.items())
            )
            html_parts.append(f'<table class="resume-table"><tbody>{body}</tbody></table>')
            table_i += 1

    raw_text = "\n".join(s["text"] for s in structure)
    return "\n".join(html_parts), structure, raw_text


# ── line-based processing (TXT + TEX) ──────────────────────────────


def _process_lines(file_path: Path, extra_class: str = "") -> tuple[str, list[dict], str]:
    """Render a plain-text/line-based file to per-line offset-tagged divs.

    *extra_class* appends an extra CSS class to each line div (e.g. ``tex-line``).
    """
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    lines = content.split("\n")
    structure: list[dict] = []
    html_parts: list[str] = []
    offset = 0
    cls = "resume-element resume-line" + (f" {extra_class}" if extra_class else "")

    for i, line_text in enumerate(lines):
        inner = _text_to_inner_html(line_text)
        elem_id = f"line_{i}"
        html_parts.append(
            f'<div data-element-id="{elem_id}" data-offset="{offset}"'
            f' class="{cls}">{inner}</div>'
        )
        structure.append(
            {"id": elem_id, "type": "line", "text": line_text, "offset": offset}
        )
        offset += len(line_text) + 1  # +1 for \n

    return "\n".join(html_parts), structure, content


def _process_txt(file_path: Path) -> tuple[str, list[dict], str]:
    return _process_lines(file_path)


def _process_tex(file_path: Path) -> tuple[str, list[dict], str, str | None]:
    rendered_html, structure, content = _process_lines(file_path, extra_class="tex-line")

    tex_pdf_url: str | None = None
    try:
        from backend.parsers_and_generators.tex_to_pdf import gen_pdf

        pdf_path = gen_pdf(file_path, file_path.parent)
        sid = file_path.parent.name
        tex_pdf_url = f"/api/static/sessions/{sid}/{pdf_path.name}"
    except Exception:
        pass

    return rendered_html, structure, content, tex_pdf_url


# ── endpoint ───────────────────────────────────────────────────────


def _name_taken(name: str) -> HTTPException:
    return HTTPException(
        409,
        f"A session named '{name}' already exists. Choose a different name.",
    )


def _process_parsee(path: Path, filename: str) -> dict:
    """The ParseeResume sub-document for a new Parsee session (docx only)."""
    rendered_html, structure, raw_text = _process_docx(path)
    return {
        "file_format": "docx",
        "original_filename": filename,
        "rendered_html": rendered_html,
        "raw_text": raw_text,
        "document_structure": structure,
        "placeholders": {},
        "template_generated": False,
        "jinja_hazards": find_jinja_hazards(raw_text, "docx"),
        "hidden_hazard_count": _count_hidden_hazards(path, raw_text, "docx"),
        "hidden_text_parts": hidden_text_parts_for(path, "docx"),
        "docx_structure": "v2",
    }


@router.post("/upload", response_model=UploadResponse)
def upload_file(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    parsee_file: UploadFile | None = File(None),
):
    """Create a session from *file*. With *parsee_file* it is a Parsee
    session: *file* is the RecruiterResume and *parsee_file* the ParseeResume
    (both .docx; docs/PARSEE_RESUME.md)."""
    filename = file.filename or "upload"
    suffix = Path(filename).suffix.lower()
    parsee_filename = (parsee_file.filename or "parsee.docx") if parsee_file else None

    # KNOB formats.upload: file types the webapp accepts for resumes
    if suffix not in (".docx", ".txt", ".tex"):
        raise HTTPException(
            400,
            f"Unsupported file type: {suffix}. Accepted: .docx, .txt, .tex",
        )
    if parsee_file is not None:
        parsee_suffix = Path(parsee_filename).suffix.lower()
        if suffix != ".docx" or parsee_suffix != ".docx":
            raise HTTPException(
                400,
                "A Parsee session needs two .docx files (RecruiterResume and ParseeResume).",
            )

    format_map = {".docx": "docx", ".txt": "txt", ".tex": "tex"}
    file_format = format_map[suffix]

    # Session names are unique (session_store). Refuse a taken name before
    # doing any work; the authoritative check happens again at save time.
    try:
        session_name = session_store.clean_session_name(
            name if name is not None else session_store.default_session_name(filename)
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if session_store.name_owner(session_name):
        raise _name_taken(session_name)

    import uuid
    from datetime import datetime, timezone

    temp_id = uuid.uuid4().hex[:12]
    sdir = session_store.SESSIONS_DIR / temp_id
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "outputs").mkdir(exist_ok=True)

    original_path = sdir / f"original{suffix}"
    content = file.file.read()
    with open(original_path, "wb") as f:
        f.write(content)

    tex_pdf_url: str | None = None
    parsee_doc: dict | None = None
    try:
        if file_format == "docx":
            rendered_html, structure, raw_text = _process_docx(original_path)
        elif file_format == "txt":
            rendered_html, structure, raw_text = _process_txt(original_path)
        else:
            rendered_html, structure, raw_text, tex_pdf_url = _process_tex(
                original_path
            )
        if parsee_file is not None:
            parsee_path = sdir / "parsee_original.docx"
            parsee_path.write_bytes(parsee_file.file.read())
            parsee_doc = _process_parsee(parsee_path, parsee_filename)
    except Exception as exc:
        import shutil

        shutil.rmtree(sdir, ignore_errors=True)
        raise HTTPException(500, f"Failed to process file: {exc}") from exc

    jinja_hazards = find_jinja_hazards(raw_text, file_format)
    hidden_hazard_count = _count_hidden_hazards(original_path, raw_text, file_format)
    hidden_text_parts = hidden_text_parts_for(original_path, file_format)

    now = datetime.now(timezone.utc).isoformat()
    session_data = {
        "session_id": temp_id,
        "name": session_name,
        "file_format": file_format,
        "original_filename": filename,
        "created_at": now,
        "updated_at": now,
        "document_structure": structure,
        "rendered_html": rendered_html,
        "raw_text": raw_text,
        "tex_pdf_url": tex_pdf_url,
        "placeholders": {},
        "template_generated": False,
        "outputs": [],
        "jinja_hazards": jinja_hazards,
        "hidden_hazard_count": hidden_hazard_count,
        "hidden_text_parts": hidden_text_parts,
        # Offset-coordinate version. "v2" raw_text includes table cells (docx);
        # sessions created before table support lack this key and keep v1
        # (body-paragraphs-only) semantics at template-generation time.
        "docx_structure": "v2",
    }
    if parsee_doc is not None:
        session_data["session_type"] = "parsee"
        session_data["parsee"] = parsee_doc
        # KNOB-MIRROR ui.auto_cover_letter.default: Parsee sessions start with Auto-Generate Cover Letter off
        session_data["auto_generate_cover_letter"] = False
    # Check and claim the name together, so two uploads can't both take it.
    # (Processing above can take a while for .tex, so it runs unlocked.)
    with session_store.names_lock():
        if session_store.name_owner(session_name, exclude=temp_id):
            import shutil

            shutil.rmtree(sdir, ignore_errors=True)
            raise _name_taken(session_name)
        session_store._save(temp_id, session_data)

    return UploadResponse(
        session_id=temp_id,
        name=session_name,
        rendered_html=rendered_html,
        raw_text=raw_text,
        document_structure=[DocumentElement(**s) for s in structure],
        file_format=file_format,
        tex_pdf_url=tex_pdf_url,
        jinja_hazards=[JinjaHazard(**h) for h in jinja_hazards],
        hidden_hazard_count=hidden_hazard_count,
        hidden_text_parts=hidden_text_parts,
        session_type=session_store.session_type(session_data),
        parsee=ParseeDocInfo(**parsee_doc) if parsee_doc is not None else None,
        auto_generate_cover_letter=session_data.get("auto_generate_cover_letter"),
    )
