from __future__ import annotations

from pydantic import BaseModel, StrictBool
from typing import Optional


class DocumentElement(BaseModel):
    id: str
    type: str  # "paragraph" | "line"
    text: str
    offset: int  # character offset in raw_text


class JinjaHazard(BaseModel):
    """A pre-existing template-delimiter sequence found in an uploaded document.

    Offsets index into ``raw_text``. Their presence conflicts with the internal
    template engine, so tailoring is blocked for the session.
    """
    start: int
    end: int
    text: str


class ParseeDocInfo(BaseModel):
    """The ParseeResume of a Parsee session (docs/PARSEE_RESUME.md): the
    parser-friendly DOCX whose placeholders mirror the RecruiterResume's by
    key name or are written by the Parsee follow-up call."""
    file_format: str = "docx"
    original_filename: Optional[str] = None
    rendered_html: str = ""
    raw_text: str = ""
    document_structure: list[DocumentElement] = []
    placeholders: dict = {}
    template_generated: bool = False
    jinja_hazards: list[JinjaHazard] = []
    hidden_hazard_count: int = 0
    hidden_text_parts: list[str] = []
    revision: int = 1
    detached_placeholders: list = []
    last_replace: Optional[dict] = None


class UploadResponse(BaseModel):
    session_id: str
    name: str  # unique, display-only session name
    rendered_html: str
    raw_text: str
    document_structure: list[DocumentElement]
    file_format: str  # "docx" | "txt" | "tex"
    tex_pdf_url: Optional[str] = None
    jinja_hazards: list[JinjaHazard] = []
    # Delimiters found outside the visible text (docx tables/headers/footers).
    hidden_hazard_count: int = 0
    # docx regions with text the viewer doesn't show (header, footer, text box).
    # That text stays in the output and is never sent to the LLM.
    hidden_text_parts: list[str] = []
    # "standard" | "parsee". Parsee sessions also return their ParseeResume.
    session_type: str = "standard"
    parsee: Optional[ParseeDocInfo] = None
    auto_generate_cover_letter: Optional[bool] = None


class PlaceholderCreate(BaseModel):
    session_id: str
    selected_text: str
    start_offset: int
    end_offset: int
    key: Optional[str] = None
    type: str  # "tailor" | "sensitive"
    value: Optional[str] = None
    doc: str = "resume"  # "resume" | "cover_letter" | "parsee"


class PlaceholderResize(BaseModel):
    start_offset: int
    end_offset: int


class PlaceholderReattach(BaseModel):
    """New span for a detached placeholder (after a file replace)."""
    selected_text: str
    start_offset: int
    end_offset: int


class ReplaceFileResponse(BaseModel):
    """Summary of a file replace: how each placeholder was carried over."""
    doc: str
    revision: int
    original_filename: str
    replaced_at: str
    # {exact, edited, relocated, detached}: placeholder counts per outcome
    counts: dict[str, int]
    # [{key, type, status, old_text, new_text, similarity}]
    items: list[dict]
    # Older resume outputs given a frozen copy of the previous template, and
    # how many could not be (they then retry against the new file).
    frozen_outputs: int = 0
    freeze_failed: int = 0


class PlaceholderResponse(BaseModel):
    key: str
    type: str
    selected_text: str
    start_offset: int
    end_offset: int
    value: Optional[str] = None
    warning: Optional[str] = None  # non-blocking advisory (e.g. brace imbalance in .tex)
    reserved_note: Optional[str] = None  # reserved key auto-converted to sensitive


class GenerateTemplateRequest(BaseModel):
    session_id: str


class GenerateTemplateResponse(BaseModel):
    success: bool
    template_preview: Optional[str] = None
    message: str


class TailorRequest(BaseModel):
    session_id: str
    job_posting: str
    acc: str = ""
    model: Optional[str] = None
    # Page-fit edits + posting declutter. None/empty = same as ``model``.
    retry_model: Optional[str] = None
    # KNOB-MIRROR moddeg.default: API default when a request omits moddeg
    moddeg: str = "low"
    # KNOB-MIRROR faux.default: API default when a request omits faux
    faux: bool = False
    pages: Optional[int] = None
    timezone: Optional[str] = None  # IANA tz for reserved keys (e.g. date_0)
    # Also stored on the session (debounced). Empty means omit the prompt block.
    additional_instructions: str = ""
    # Run-only; never stored on the session. Appended last to the user prompt.
    final_instructions: str = ""


class PageInfoResponse(BaseModel):
    page_count: int
    last_page_fill_pct: float
    target_pages: Optional[int] = None
    within_target: bool


class ChangeLogEntry(BaseModel):
    """A single LLM call's contribution to the running summary of changes."""
    stage: str               # "initial" | "auto_retry" | "manual_retry"
    label: str               # human-friendly stage description
    text: str = ""           # legacy per-key changes_made list (older outputs only)
    summary: str = ""        # 2-3 sentence high-level changes_summary from the LLM
    page_count: Optional[int] = None
    target_pages: Optional[int] = None


class StageDownload(BaseModel):
    """Download links for a single pipeline stage output."""
    stage: str               # "initial" | "auto_retry" | "manual_retry"
    label: str               # human-readable, e.g. "Stage 1 — Initial"
    pdf_url: Optional[str] = None   # always set unless render failed
    tex_url: Optional[str] = None   # set for .tex outputs only


class FieldDiff(BaseModel):
    """A single placeholder whose value changed between two stages."""
    key: str
    old: str                 # value on the base side (the "-" lines)
    new: str                 # value on the compared side (the "+" lines)
    change_type: str         # "added" | "removed" | "modified"


class StageDiff(BaseModel):
    """Per-stage +/- comparison against the original and the previous stage.

    A "stage" is one rendered snapshot in the chain
    original → initial → auto_retry → manual_retry(s).
    The original is never itself a StageDiff; it is only a comparison base.
    """
    stage: str               # "initial" | "auto_retry" | "manual_retry"
    label: str               # human-friendly stage description
    stage_index: int         # 1-based position among non-original stages
    vs_original: list[FieldDiff] = []
    vs_previous: list[FieldDiff] = []
    # Label describing what "previous" is for this stage (e.g. "Original",
    # "Initial tailoring") so the UI can clarify the toggle.
    previous_label: str = "Original"


class TailorResponse(BaseModel):
    output_id: str
    preview_html: str
    download_url: str  # kept for backwards-compat — points to final/latest output
    page_info: Optional[PageInfoResponse] = None
    can_retry: bool = False
    retry_number: int = 0
    changes_made: Optional[str] = None  # legacy; no longer produced
    changes_summary: Optional[str] = None  # most recent stage high-level summary
    changes_log: list[ChangeLogEntry] = []
    render_error: Optional[str] = None
    stage_downloads: list[StageDownload] = []  # per-stage download links
    stage_diffs: list[StageDiff] = []  # per-stage +/- field comparisons
    # First call's key_words_identified, and those the final values lack.
    keywords: list[str] = []
    keywords_missing: list[str] = []
    # The posting as the LLM saw it, and how it got that way:
    # "decluttered" | "cached" | "skipped" | "rejected" | "failed: ...".
    posting_clean: Optional[str] = None
    declutter_status: Optional[str] = None
    retry_model: Optional[str] = None
    # Parsee sessions only: the ParseeResume made with this output.
    parsee: Optional["ParseeResult"] = None


class ParseeResult(BaseModel):
    """The ParseeResume of one resume output (Parsee sessions)."""
    status: str  # "ok" | "failed"
    preview_html: Optional[str] = None
    download_url: Optional[str] = None
    summary: str = ""
    error: Optional[str] = None
    model: Optional[str] = None
    # Parsee keys that took the RecruiterResume's first-pass value, the
    # Parsee-only keys the follow-up call rewrote, and the ones it removed.
    mirrored_keys: list[str] = []
    written_keys: list[str] = []
    removed_keys: list[str] = []
    # Original -> generated values of the written (and removed) keys.
    diffs: list[FieldDiff] = []


TailorResponse.model_rebuild()


class ParseeAutoPlaceRequest(BaseModel):
    session_id: str


class ParseeAutoPlaceResponse(BaseModel):
    placed: list[str]     # mirror keys placed in the ParseeResume (document order)
    not_found: list[str]  # RecruiterResume keys with no match (RecruiterResume order)
    removed: int          # ParseeResume placeholders deleted first (detached included)


class ParseeRegenerateRequest(BaseModel):
    session_id: str
    output_id: str  # the resume output whose ParseeResume is remade
    timezone: Optional[str] = None  # IANA tz for reserved keys (e.g. date_0)
    additional_instructions: str = ""
    final_instructions: str = ""  # run-only, not stored


class RetryRequest(BaseModel):
    session_id: str
    output_id: str
    retry_model: Optional[str] = None  # None = the output's retry model
    timezone: Optional[str] = None  # IANA tz for reserved keys (e.g. date_0)
    additional_instructions: str = ""
    final_instructions: str = ""  # run-only, not stored


class SessionSummary(BaseModel):
    session_id: str
    # Effective name: the saved one, or the file name without its extension
    # for sessions saved before names existed (session_store.effective_name).
    name: str
    file_format: str
    original_filename: str
    placeholder_count: int
    created_at: str
    updated_at: str
    starred: bool = False
    session_type: str = "standard"  # "standard" | "parsee"


class CoverLetterInfo(BaseModel):
    """The cover-letter sub-document attached to a resume session.

    ``uploaded=False`` means the slot exists only to hold freeform-generated
    outputs (no source document, no placeholders).
    """
    uploaded: bool
    file_format: str  # "docx" | "txt" | "tex" (freeform slots are "txt")
    original_filename: Optional[str] = None
    rendered_html: str = ""
    raw_text: str = ""
    document_structure: list[DocumentElement] = []
    placeholders: dict = {}
    template_generated: bool = False
    outputs: list = []
    jinja_hazards: list[JinjaHazard] = []
    hidden_hazard_count: int = 0
    # docx regions with text the viewer doesn't show (header, footer, text box).
    # That text stays in the output and is never sent to the LLM.
    hidden_text_parts: list[str] = []
    tex_pdf_url: Optional[str] = None
    # True when a resume manual retry happened after the latest CL output —
    # the letter no longer reflects the current resume.
    stale: bool = False
    # Saved cover letters (library): the linked document, its name, and how
    # many OTHER sessions use it (edits there change this letter too). None /
    # 0 for letters embedded in the session (before the library) and
    # freeform-only slots.
    document_id: Optional[str] = None
    document_name: Optional[str] = None
    shared_session_count: int = 0
    # Replace file, keep placeholders (routers/replace_file.py): version
    # number, placeholders waiting to be re-attached, and the last replace's
    # summary (None once dismissed or undone).
    revision: int = 1
    detached_placeholders: list = []
    last_replace: Optional[dict] = None


class CoverLetterUploadResponse(BaseModel):
    session_id: str
    cover_letter: CoverLetterInfo


class LinkedSession(BaseModel):
    session_id: str
    name: str


class SavedDocumentSummary(BaseModel):
    """A saved cover letter in the library (GET /documents)."""
    document_id: str
    kind: str
    name: str
    file_format: str
    original_filename: Optional[str] = None
    placeholder_count: int
    created_at: str
    updated_at: str
    # Sessions currently using it.
    sessions: list[LinkedSession] = []


class LinkCoverLetterRequest(BaseModel):
    document_id: str


class DocumentRenameRequest(BaseModel):
    name: str


class CoverLetterGenerateRequest(BaseModel):
    session_id: str
    output_id: str  # the resume output the letter is based on
    pages: Optional[int] = None  # CL page constraint (docx/tex uploads only)
    timezone: Optional[str] = None  # IANA tz for reserved keys (e.g. date_0)
    # Letter models; None = the resume output's model / the letter model.
    model: Optional[str] = None
    retry_model: Optional[str] = None
    # The letter's own instructions box (also stored on the session). The
    # resume's Additional / Final Instructions are NOT sent to the letter.
    cl_instructions: str = ""


class TableActionLogEntry(BaseModel):
    """One LLM-proposed table action and how the pipeline handled it."""
    description: str
    status: str  # "applied" | "rejected"
    reason: Optional[str] = None


class CoverLetterResponse(BaseModel):
    output_id: str
    mode: str  # "template" | "freeform"
    file_format: str
    preview_html: str
    download_url: str
    page_info: Optional[PageInfoResponse] = None
    retry_count: int = 0  # automatic page retries performed (0-2)
    changes_made: Optional[str] = None  # legacy; no longer produced
    changes_summary: Optional[str] = None
    changes_log: list[ChangeLogEntry] = []
    stage_diffs: list[StageDiff] = []
    table_actions: list[TableActionLogEntry] = []
    based_on_output_id: str
    stale: bool = False
    model: Optional[str] = None
    retry_model: Optional[str] = None
    voice_guide: str = "default"  # "custom" | "default"
    # Notes from the local checks (strip-list repair, typography), for the UI.
    checks: list[str] = []


# KNOB-MIRROR ui.auto_cover_letter.default: fallback for sessions without a saved choice
DEFAULT_AUTO_GENERATE_COVER_LETTER = True


class SessionDetail(BaseModel):
    session_id: str
    name: str  # effective name, as in SessionSummary
    file_format: str
    original_filename: str
    created_at: str
    updated_at: str
    rendered_html: str
    raw_text: str
    document_structure: list[DocumentElement]
    placeholders: dict
    template_generated: bool
    outputs: list
    tex_pdf_url: Optional[str] = None
    acc: str = ""
    additional_instructions: str = ""
    cl_instructions: str = ""
    auto_generate_cover_letter: bool = DEFAULT_AUTO_GENERATE_COVER_LETTER
    # {resume, resume_retry, cl, cl_retry}: model keys; "" = default / same as init.
    model_prefs: dict = {}
    jinja_hazards: list[JinjaHazard] = []
    hidden_hazard_count: int = 0
    # docx regions with text the viewer doesn't show (header, footer, text box).
    # That text stays in the output and is never sent to the LLM.
    hidden_text_parts: list[str] = []
    cover_letter: Optional[CoverLetterInfo] = None
    starred: bool = False
    # Replace file, keep placeholders (routers/replace_file.py): version
    # number, placeholders waiting to be re-attached, and the last replace's
    # summary (None once dismissed or undone).
    revision: int = 1
    detached_placeholders: list = []
    last_replace: Optional[dict] = None
    # "standard" | "parsee"; Parsee sessions also carry their ParseeResume.
    session_type: str = "standard"
    parsee: Optional[ParseeDocInfo] = None


class SessionRenameRequest(BaseModel):
    name: str


class SessionStarUpdateRequest(BaseModel):
    starred: StrictBool


class ModelInfo(BaseModel):
    key: str
    # Relative token-pricing tier: "high" | "medium" | "light". Sourced from
    # the `tier` field of each MODELS entry in AI_API/api_scripts/api_gateway.py
    # (single source of truth) — the frontend only displays it.
    tier: str


class ModelsResponse(BaseModel):
    models: list[ModelInfo]
    default_model: str


class VoiceGuideStatus(BaseModel):
    custom: bool  # a personal guide exists at ``path``
    path: str


# ── background runs (see backend/api/runs.py) ──────────────────────


class RunStartResponse(BaseModel):
    """Returned (HTTP 202) by /tailor, /retry, /cover-letter/generate and
    /parsee/regenerate."""
    run_id: str
    kind: str  # "tailor" | "retry" | "cover_letter" | "parsee"
    status: str


class RunStatusResponse(BaseModel):
    run_id: str
    session_id: str
    kind: str
    # "running" | "committing" | "succeeded" | "failed" | "cancelled"
    status: str
    stage: str  # human-readable current step, e.g. "Calling claude/opus-5.5"
    elapsed_s: float
    # TailorResponse (tailor/retry) or CoverLetterResponse once succeeded.
    result: Optional[dict] = None
    error: Optional[str] = None
    error_code: Optional[int] = None  # HTTP-style code of the failure (502 = LLM)
    late: bool = False  # cancel only: the run had already saved its result
    # The run's thread has exited. A cancelled run keeps working until its
    # next checkpoint (e.g. its in-flight LLM call returns), then settles.
    settled: bool = False
    # Cancelled runs only: LLM replies that arrived and were thrown away.
    ignored_replies: int = 0
