from __future__ import annotations

import re
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.parsers_and_generators.brace_utils import brace_balance
from ..models import PlaceholderCreate, PlaceholderReattach, PlaceholderResize, PlaceholderResponse
from .. import session_store
from ..reserved_placeholders import resolve_reserved_type

router = APIRouter()


class PlaceholderReorderRequest(BaseModel):
    ordered_keys: list[str]

# ── key sanitization ────────────────────────────────────────────────

_INVALID_CHARS = re.compile(r"[^a-z0-9_]")
_MULTI_UNDER  = re.compile(r"_+")

# KNOB placeholder.key_rules: allowed placeholder key characters (a-z, 0-9, _)
def sanitize_key(raw: str) -> str:
    """Return a lowercase identifier: only a-z, 0-9, underscore; no leading/trailing underscores."""
    s = raw.lower()
    s = s.replace("-", "_").replace(" ", "_")
    s = _INVALID_CHARS.sub("_", s)
    s = _MULTI_UNDER.sub("_", s)
    return s.strip("_") or "field"


# ── YAKE-backed auto-naming ─────────────────────────────────────────

# Fast structural detectors that beat keyword extraction for known patterns
_RE_EMAIL   = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_RE_PHONE   = re.compile(r"(\+?\d[\d\s\-().]{7,})")
_RE_URL     = re.compile(r"https?://|www\.|linkedin\.com|github\.com", re.I)
_RE_LABELED = re.compile(r"^([^:]{1,40}):", re.I)   # "Frameworks: …"

# YAKE extractor – lazily initialized on first use (importing yake pulls in
# networkx + numpy, adding ~600 ms to cold API startup).
_YAKE = None
_YAKE_LOADED = False
_YAKE_LOCK = threading.Lock()


def _get_yake():
    global _YAKE, _YAKE_LOADED
    if _YAKE_LOADED:
        return _YAKE
    with _YAKE_LOCK:
        if not _YAKE_LOADED:
            try:
                import yake as _yake
                # KNOB placeholder.autoname: auto-suggested key names: email/phone/url/label regexes above, YAKE settings here
                _YAKE = _yake.KeywordExtractor(lan="en", n=2, dedupLim=0.7, top=3, features=None)
            except Exception:
                _YAKE = None
            _YAKE_LOADED = True
    return _YAKE


def _yake_base(text: str) -> str | None:
    yake_ext = _get_yake()
    if yake_ext is None:
        return None
    try:
        kws = yake_ext.extract_keywords(text)
        if not kws:
            return None
        best = min(kws, key=lambda x: x[1])[0]
        return sanitize_key(best)[:30] or None
    except Exception:
        return None


def _suggest_key(text: str, existing_keys: set[str]) -> str:
    stripped = text.strip()

    # ── fast structural checks (no model needed) ──────────────────
    if _RE_EMAIL.search(stripped):
        base = "email"
    elif _RE_PHONE.search(stripped):
        base = "phone"
    elif _RE_URL.search(stripped):
        # Turn URL path into a slug: strip protocol, swap / and - for _
        slug = re.sub(r"https?://", "", stripped.lower())
        slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_")[:30]
        base = slug or "url"
    elif m := _RE_LABELED.match(stripped):
        # "Frameworks and Libraries: …" → "frameworks_and_libraries"
        base = sanitize_key(m.group(1))[:30] or "field"
    elif len(stripped) > 300:
        base = "summary"
    else:
        # ── YAKE keyword extraction ───────────────────────────────
        ybase = _yake_base(stripped)
        if ybase:
            base = ybase
        else:
            # Fallback: first 3 words slugified
            words = stripped.split()[:3]
            base = sanitize_key(" ".join(words))[:30] or "field"

    # ── uniqueness suffix ─────────────────────────────────────────
    candidate = base
    counter = 2
    while candidate in existing_keys:
        candidate = f"{base}_{counter}"
        counter += 1
    return candidate


def _ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _doc_view(session: dict, doc: str) -> dict:
    """The dict holding *doc*'s raw_text/placeholders/file_format.

    ``doc="resume"`` is the session root (original layout); ``"cover_letter"``
    is the optional sub-document slot; ``"parsee"`` is the ParseeResume of a
    Parsee session.
    """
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


def _mirror_key(session: dict, text: str, ptype: str, taken: set[str]) -> str | None:
    """For a new ParseeResume placeholder: the RecruiterResume key whose
    original text is exactly *text* (same type, not yet used in the
    ParseeResume), so marking the same span in both files mirrors it."""
    for key, ph in session.get("placeholders", {}).items():
        if key not in taken and ph.get("type") == ptype and ph.get("selected_text") == text:
            return key
    return None


def _detached_keys(view: dict) -> set[str]:
    return {d.get("key") for d in view.get("detached_placeholders") or []}


def _check_span(view: dict, start: int, end: int, text: str, *, ignore_key: str | None = None) -> str:
    """Validate a new span against the document; returns the text at it."""
    raw_text = view.get("raw_text", "")
    if start < 0 or end > len(raw_text):
        raise HTTPException(400, "Offsets out of range")
    if start >= end:
        raise HTTPException(400, "Empty selection")
    actual = raw_text[start:end]
    if actual != text:
        raise HTTPException(
            400,
            f"Selected text mismatch: expected {text!r}, found {actual!r} at offsets [{start}:{end}]",
        )
    for other_key, other in view["placeholders"].items():
        if other_key != ignore_key and _ranges_overlap(start, end, other["start_offset"], other["end_offset"]):
            raise HTTPException(409, f"Selection overlaps with existing placeholder '{other['key']}'")
    return actual


def _tex_brace_warning(view: dict, text: str) -> str | None:
    """Non-blocking advisory when a .tex selection has unbalanced braces."""
    if view.get("file_format") != "tex":
        return None
    balance = brace_balance(text)
    if balance > 0:
        return (
            f"Selection has {balance} unclosed '{{' — this may cause LaTeX rendering errors. "
            "Consider adjusting your selection to exclude the opening brace(s)."
        )
    if balance < 0:
        return (
            f"Selection has {-balance} extra '}}' — this may cause LaTeX rendering errors. "
            "Consider adjusting your selection to exclude the trailing brace(s)."
        )
    return None


def _ph_response(
    ph: dict,
    warning: str | None = None,
    reserved_note: str | None = None,
) -> PlaceholderResponse:
    """Build a PlaceholderResponse from a stored placeholder dict."""
    return PlaceholderResponse(
        key=ph["key"],
        type=ph["type"],
        selected_text=ph["selected_text"],
        start_offset=ph["start_offset"],
        end_offset=ph["end_offset"],
        value=ph.get("value"),
        warning=warning,
        reserved_note=reserved_note,
    )


@router.post("/placeholder", response_model=PlaceholderResponse)
def add_placeholder(body: PlaceholderCreate):
    try:
        session = session_store.get_session(body.session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    view = _doc_view(session, body.doc)
    raw_text = view.get("raw_text", "")

    if body.start_offset < 0 or body.end_offset > len(raw_text):
        raise HTTPException(400, "Offsets out of range")
    if body.start_offset >= body.end_offset:
        raise HTTPException(400, "Empty selection")

    actual_text = raw_text[body.start_offset : body.end_offset]
    if actual_text != body.selected_text:
        raise HTTPException(
            400,
            f"Selected text mismatch: expected {body.selected_text!r}, "
            f"found {actual_text!r} at offsets [{body.start_offset}:{body.end_offset}]",
        )

    # For .tex files, flag selections with unbalanced curly braces.
    # This is non-blocking (placeholder is still created) but a warning is returned
    # so the frontend can show an amber advisory to the user.
    tex_warning = _tex_brace_warning(view, actual_text)

    # Check for overlapping placeholders
    for existing_ph in view["placeholders"].values():
        if _ranges_overlap(
            body.start_offset,
            body.end_offset,
            existing_ph["start_offset"],
            existing_ph["end_offset"],
        ):
            raise HTTPException(
                409,
                f"Selection overlaps with existing placeholder '{existing_ph['key']}'",
            )

    # Detached placeholders (after a file replace) keep their keys reserved.
    existing_keys = set(view["placeholders"].keys()) | _detached_keys(view)
    if body.key:
        key = sanitize_key(body.key)
        if not key:
            raise HTTPException(400, "Key is empty after sanitization")
    else:
        key = (
            (_mirror_key(session, body.selected_text, body.type, existing_keys)
             if body.doc == "parsee" else None)
            or _suggest_key(body.selected_text, existing_keys)
        )

    if key in existing_keys:
        raise HTTPException(409, f"Key '{key}' already exists")

    final_type, reserved_note = resolve_reserved_type(key, body.type)

    ph = session_store.add_placeholder(
        session_id=body.session_id,
        key=key,
        ptype=final_type,
        selected_text=body.selected_text,
        start_offset=body.start_offset,
        end_offset=body.end_offset,
        value=body.value,
        doc=body.doc,
    )

    return _ph_response(ph, warning=tex_warning, reserved_note=reserved_note)


@router.patch("/placeholder/{session_id}/reorder")
def reorder_placeholders(session_id: str, body: PlaceholderReorderRequest, doc: str = "resume"):
    try:
        session = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    view = _doc_view(session, doc)
    existing = set(view["placeholders"].keys())
    incoming = list(body.ordered_keys)
    if len(incoming) != len(set(incoming)):
        raise HTTPException(400, "ordered_keys contains duplicates")
    if set(incoming) != existing:
        raise HTTPException(
            400, "ordered_keys must contain exactly the existing placeholder keys"
        )

    session_store.reorder_placeholders(session_id, incoming, doc=doc)
    return {"ok": True}


@router.patch("/placeholder/{session_id}/{key}/resize", response_model=PlaceholderResponse)
def resize_placeholder(session_id: str, key: str, body: PlaceholderResize, doc: str = "resume"):
    """Move a placeholder's start/end boundary to a new pair of offsets.

    Rejects (409) when the new range overlaps a *different* placeholder — this
    is what backs the drag-handle "drop onto another placeholder" failure.
    """
    try:
        session = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    view = _doc_view(session, doc)
    phs = view["placeholders"]
    if key not in phs:
        raise HTTPException(404, f"Placeholder '{key}' not found")

    raw_text = view.get("raw_text", "")
    start, end = body.start_offset, body.end_offset
    if start < 0 or end > len(raw_text):
        raise HTTPException(400, "Offsets out of range")
    if start >= end:
        raise HTTPException(400, "Empty selection")

    for other_key, other in phs.items():
        if other_key == key:
            continue
        if _ranges_overlap(start, end, other["start_offset"], other["end_offset"]):
            raise HTTPException(
                409,
                f"Selection overlaps with existing placeholder '{other['key']}'",
            )

    new_text = raw_text[start:end]

    # Keep `value` tracking the highlight when it was an unedited copy of the
    # old captured text; preserve a genuinely customized value otherwise.
    current = phs[key]
    cur_val = current.get("value")
    new_val = new_text if (cur_val is not None and cur_val == current.get("selected_text")) else None

    tex_warning = _tex_brace_warning(view, new_text)

    ph = session_store.resize_placeholder(
        session_id=session_id,
        key=key,
        start_offset=start,
        end_offset=end,
        selected_text=new_text,
        value=new_val,
        doc=doc,
    )

    return _ph_response(ph, warning=tex_warning)


@router.patch("/placeholder/{session_id}/{key}/rename")
def rename_placeholder(session_id: str, key: str, new_key: str, doc: str = "resume"):
    clean = sanitize_key(new_key)
    if not clean:
        raise HTTPException(400, "New key is empty after sanitization")
    try:
        if clean in _detached_keys(_doc_view(session_store.get_session(session_id), doc)):
            raise ValueError(f"Key '{clean}' belongs to a detached placeholder")
        ph = session_store.rename_placeholder(session_id, key, clean, doc=doc)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    except KeyError:
        raise HTTPException(404, f"Placeholder '{key}' not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))

    reserved_note: str | None = None
    final_type, note = resolve_reserved_type(clean, ph["type"])
    if final_type != ph["type"]:
        ph = session_store.update_placeholder_type(session_id, clean, final_type, doc=doc)
        reserved_note = note

    return _ph_response(ph, reserved_note=reserved_note)


@router.patch("/placeholder/{session_id}/{key}/type")
def update_placeholder_type(session_id: str, key: str, new_type: str, doc: str = "resume"):
    if new_type not in ("tailor", "sensitive"):
        raise HTTPException(400, f"Invalid type: {new_type!r}")
    final_type, reserved_note = resolve_reserved_type(key, new_type)
    try:
        ph = session_store.update_placeholder_type(session_id, key, final_type, doc=doc)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    except KeyError:
        raise HTTPException(404, f"Placeholder '{key}' not found")
    return _ph_response(ph, reserved_note=reserved_note)


class PlaceholderValueUpdate(BaseModel):
    value: str


@router.patch("/placeholder/{session_id}/{key}/value", response_model=PlaceholderResponse)
def update_placeholder_value(
    session_id: str, key: str, body: PlaceholderValueUpdate, doc: str = "resume",
):
    """Save the real value a sensitive placeholder renders as. Before this
    existed the edit box only changed the browser copy, so renders kept
    using the captured text."""
    try:
        ph = session_store.update_placeholder_value(session_id, key, body.value, doc=doc)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    except KeyError:
        raise HTTPException(404, f"Placeholder '{key}' not found")
    return _ph_response(ph)


@router.post("/placeholder/{session_id}/{key}/reattach", response_model=PlaceholderResponse)
def reattach_placeholder(session_id: str, key: str, body: PlaceholderReattach, doc: str = "resume"):
    """Attach a detached placeholder (left over from a file replace) to new
    text. Same checks as creating one; key, type and value are kept."""
    try:
        session = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    view = _doc_view(session, doc)
    if key not in _detached_keys(view):
        raise HTTPException(404, f"No detached placeholder '{key}'")
    text = _check_span(view, body.start_offset, body.end_offset, body.selected_text)
    ph = session_store.reattach_placeholder(
        session_id, key, body.start_offset, body.end_offset, text, doc=doc,
    )
    return _ph_response(ph, warning=_tex_brace_warning(view, text))


@router.delete("/placeholder/{session_id}/{key}/detached")
def discard_detached_placeholder(session_id: str, key: str, doc: str = "resume"):
    """Drop a detached placeholder for good (its text is gone from the file)."""
    try:
        session = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")
    _doc_view(session, doc)
    try:
        session_store.discard_detached(session_id, key, doc=doc)
    except KeyError:
        raise HTTPException(404, f"No detached placeholder '{key}'")
    return {"ok": True}


@router.delete("/placeholder/{session_id}/{key}")
def delete_placeholder(session_id: str, key: str, doc: str = "resume"):
    try:
        session = session_store.get_session(session_id)
    except FileNotFoundError:
        raise HTTPException(404, "Session not found")

    view = _doc_view(session, doc)
    if key not in view["placeholders"]:
        raise HTTPException(404, f"Placeholder '{key}' not found")

    session_store.remove_placeholder(session_id, key, doc=doc)
    return {"ok": True}
