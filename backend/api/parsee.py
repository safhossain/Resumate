"""ParseeResume pipeline for Parsee sessions (docs/PARSEE_RESUME.md).

A Parsee session holds two DOCX templates. The RecruiterResume is the
session's resume and goes through the normal tailoring pipeline. The
ParseeResume is built from it:

- **MirrorPlaceholders**: Parsee keys that also exist in the RecruiterResume
  take the RecruiterResume's FIRST-PASS value (after the first tailoring call,
  before page fitting), the removal sentinel included. Sensitive mirrors take
  the RecruiterResume's sensitive value. No LLM.
- **ParseePlaceholders**: Parsee-only keys. Tailor-type ones are written by
  ``PARSEE_FILL`` with everything else as read-only context; sensitive ones
  keep their own value. Sensitive values are filled in locally at render and
  never reach the LLM.
- **Removing Parsee-only bullets**: ``PARSEE_FILL`` may remove a Parsee-only
  tailor key that is a standalone bullet in the ParseeResume template (the
  same ``build_removal_policy`` the RecruiterResume uses; typed "* " lines
  count as bullets). ``guard_removals`` then restores an entry's removals when
  nothing would be left in it (mirrored first-pass bullets and fixed bullets
  count as survivors). Mirrors are never removed here.

The ParseeResume has no page target and is made once per tailor run: manual
retries copy it unchanged, and ``POST /parsee/regenerate`` remakes it from
the stored first-pass values.
"""

from __future__ import annotations

import re
import contextvars
import threading
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

from backend.constants import REMOVE_SENTINEL
from backend.llm_integration.PARSEE_CALL import PARSEE_FILL
from backend.parsers_and_generators.file_type_docx import DOCXf
from backend.parsers_and_generators.resume_entries import build_removal_policy, guard_removals
from backend.pipeline import build_context
from backend.sensitive_scan import redact, scrub_acc

from . import session_store
from .models import ParseeResult
from .reserved_placeholders import RESERVED_SENSITIVE_KEYS


# ── links between the two documents ─────────────────────────────────


def links(recruiter_phs: dict, parsee_phs: dict) -> dict:
    """How each ParseeResume placeholder gets its value.

    ``mirrored``: keys also in the RecruiterResume; ``parsee_only``: the rest;
    ``mismatched``: mirrored keys whose type differs between the files.
    """
    mirrored = [k for k in parsee_phs if k in recruiter_phs]
    return {
        "mirrored": mirrored,
        "parsee_only": [k for k in parsee_phs if k not in recruiter_phs],
        "mismatched": [k for k in mirrored
                       if parsee_phs[k].get("type") != recruiter_phs[k].get("type")],
    }


def is_parsee_session(session: dict) -> bool:
    return session_store.session_type(session) == "parsee"


def check_parsee(session: dict) -> None:
    """400 when a Parsee session's ParseeResume can't be built safely.

    No-op for standard sessions.
    """
    if not is_parsee_session(session):
        return
    from .routers.tailor import reject_if_detached_sensitive

    parsee = session.get("parsee")
    if not parsee:
        raise HTTPException(400, "This Parsee session has no ParseeResume document.")
    if parsee.get("jinja_hazards") or parsee.get("hidden_hazard_count"):
        raise HTTPException(
            400,
            "The ParseeResume contains pre-existing template markers that conflict with the "
            "template engine. Remove them from the file and replace it.",
        )
    reject_if_detached_sensitive(parsee, "Tailoring (ParseeResume)")
    bad = links(session["placeholders"], parsee["placeholders"])["mismatched"]
    if bad:
        raise HTTPException(
            400,
            f"Tailoring is blocked: ParseeResume placeholder(s) {', '.join(bad)} mirror a "
            "RecruiterResume placeholder of a different type (tailor vs sensitive). Give them the "
            "same type, or rename one so it no longer mirrors.",
        )


# ── building the ParseeResume ───────────────────────────────────────


def _marker(key: str) -> str:
    # Same [KEY] markers as the cover letter and the ACC scan.
    return f"[{key.upper()}]"


def _parser_text(template_path: Path, values: dict, sensitive_keys: set[str], own: set[str]) -> str:
    """The ParseeResume as the follow-up call sees it: mirrored values filled
    in, sensitive spans as ``[KEY]`` markers, its own keys left as tokens."""
    text = DOCXf(template_path).get_resume_str()

    def sub(match: re.Match) -> str:
        key = match.group(1)
        if key in own:
            return match.group(0)
        if key in sensitive_keys:
            return _marker(key)
        value = values.get(key, "")
        return "" if value == REMOVE_SENTINEL else value

    # KNOB-MIRROR delimiters: ParseeResume (docx) token pattern
    return re.sub(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", sub, text)


class _Background:
    """Run *fn* on a daemon thread; ``result()`` waits and re-raises."""

    def __init__(self, fn: Callable[[], Any]):
        self._value: Any = None
        self._error: BaseException | None = None
        # Copy the run thread's context so the call lands in the run's trace.
        context = contextvars.copy_context()
        self._thread = threading.Thread(target=context.run, args=(self._run, fn), daemon=True,
                                        name="parsee-fill")
        self._thread.start()

    def _run(self, fn):
        try:
            self._value = fn()
        except BaseException as exc:  # handed to the waiting run thread
            self._error = exc

    def result(self):
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._value


class ParseeJob:
    """One ParseeResume build: prepared from a tailor run's first pass (or a
    stored output for Regenerate), then ``start()`` / ``finish()``.

    The follow-up call runs on a helper thread that never touches the session
    or the run context, so it can overlap the RecruiterResume's page fitting.
    """

    def __init__(
        self,
        *,
        template_path: Path,
        parsee_phs: dict,
        recruiter_phs: dict,
        first_pass: dict,
        recruiter_sensitive: dict,
        parsee_sensitive: dict,
        posting: str,
        target: str,
        keywords: list[str],
        content_brief: str,
        acc: str,
        mod_deg,
        faux: bool,
        model: str,
        additional_instructions: str = "",
        final_instructions: str = "",
        where: str = "",
    ):
        self.template_path = Path(template_path)
        self.parsee_phs = parsee_phs
        self.model = model
        link = links(recruiter_phs, parsee_phs)
        self.mirrored = link["mirrored"]
        tailor_keys = [k for k, ph in parsee_phs.items() if ph["type"] == "tailor"]
        self.own = [k for k in tailor_keys if k not in recruiter_phs]
        self.originals = {k: parsee_phs[k]["selected_text"] for k in self.own}

        # Tailor values: mirrors from the first pass, Parsee-only ones start
        # as their own text until the follow-up call writes them.
        self.values = {
            k: (first_pass.get(k, parsee_phs[k]["selected_text"]) if k in recruiter_phs
                else parsee_phs[k]["selected_text"])
            for k in tailor_keys
        }
        # Sensitive values: mirrors from the RecruiterResume, the rest their own.
        self.sensitive = {
            k: (recruiter_sensitive.get(k, v) if k in recruiter_phs else v)
            for k, v in parsee_sensitive.items()
        }
        self._fill: _Background | None = None
        self._fill_args: dict | None = None
        # Entry structure of the ParseeResume: mirrors are listed too, so their
        # first-pass values count as an entry's surviving bullets.
        self.policy = (build_removal_policy(self.template_path, "docx", tailor_keys)
                       if self.own else None)
        self.removable = ([k for k in self.own if k in self.policy.removable_keys]
                          if self.policy else [])
        if self.own:
            # Every sensitive value of both documents is scrubbed from what
            # the follow-up call reads (backstop; markers already replace them).
            scan = list(recruiter_sensitive.items()) + list(self.sensitive.items())
            sensitive_keys = set(self.sensitive) | {
                k for k, ph in recruiter_phs.items() if ph["type"] == "sensitive"
            }
            parser_resume = _parser_text(self.template_path, self.values,
                                         sensitive_keys, set(self.own))
            parser_resume, _ = redact(parser_resume, scan, skip=RESERVED_SENSITIVE_KEYS)
            recruiter_only = {
                k: v for k, v in first_pass.items()
                if k not in parsee_phs and recruiter_phs.get(k, {}).get("type") == "tailor"
                and isinstance(v, str) and v.strip() and v != REMOVE_SENTINEL
            }
            recruiter_only = {
                k: redact(v, scan, skip=RESERVED_SENSITIVE_KEYS)[0]
                for k, v in recruiter_only.items()
            }
            self._fill_args = dict(
                parser_resume=parser_resume,
                placeholders=dict(self.originals),
                recruiter_only=recruiter_only,
                target=target,
                content_brief=content_brief,
                keywords=keywords,
                job_posting=posting,
                acc=scrub_acc(acc, scan, where=f"{where} parsee", skip=RESERVED_SENSITIVE_KEYS),
                mod_deg=mod_deg,
                faux=faux,
                model=model,
                removable=self.removable,
                additional_instructions=additional_instructions,
                final_instructions=final_instructions,
            )

    @property
    def needs_llm(self) -> bool:
        return self._fill_args is not None

    def start(self) -> None:
        """Start the follow-up call (no-op without Parsee-only tailor keys)."""
        if self._fill_args is not None and self._fill is None:
            args = self._fill_args
            self._fill = _Background(lambda: PARSEE_FILL(**args))

    def finish(self, out_dir: Path, run_meta: dict) -> dict:
        """Wait for the follow-up call, render, and return the output's
        ``parsee`` entry. Failures give ``status: "failed"`` instead of raising."""
        entry = {
            "status": "failed",
            "file_path": None,
            "template_path": str(self.template_path),
            "placeholders_snapshot": self.parsee_phs,
            "mirrored_keys": self.mirrored,
            "written_keys": [],
            "removed_keys": [],
            "fields": dict(self.values),
            "original_fields": dict(self.originals),
            "summary": "",
            "model": self.model if self.needs_llm else None,
            "error": None,
        }
        values = dict(self.values)
        if self.needs_llm:
            self.start()
            try:
                resp = self._fill.result()
            except Exception as exc:
                print(f"PARSEE FILL FAILED [{self.template_path.parent.name}]: {exc}")
                entry["error"] = f"LLM call failed: {exc}"
                return entry
            proposed = {k: resp["placeholders"][k] for k in self.own}
            # Never empty an entry: removals that would leave it without a
            # bullet are all restored (resume_entries.guard_removals).
            guarded, blocked = guard_removals(values, proposed, self.policy)
            values.update({k: guarded[k] for k in self.own})
            summary = resp.get("changes_summary", "")
            restored = [k for k in blocked if k in self.own]
            if restored:
                summary = (summary + " Local safeguard: kept " + ", ".join(restored)
                           + " so every job or project keeps at least one bullet.").strip()
            entry["summary"] = summary
            entry["removed_keys"] = [k for k in self.own if values[k] == REMOVE_SENTINEL]
            entry["written_keys"] = [k for k in self.own if values[k] != REMOVE_SENTINEL
                                     and values[k] != self.originals[k]]
        try:
            path = DOCXf(self.template_path, out_dir).post_llm_process(
                build_context(values, self.sensitive),
                metadata={**run_meta, "suffix": "_parsee"},
            )
        except Exception as exc:
            print(f"PARSEE RENDER FAILED [{self.template_path.parent.name}]: {exc}")
            entry["error"] = f"Render failed: {exc}"
            entry["fields"] = values
            return entry
        entry.update(status="ok", file_path=str(path), fields=values)
        return entry


def job_for_tailor(
    *,
    session: dict,
    template_path: Path,
    first_pass: dict,
    recruiter_sensitive: dict,
    timezone: str | None,
    **kw,
) -> ParseeJob:
    """A ParseeJob from a tailor run's snapshot (*session* as of the click)."""
    from .routers.tailor import _split_placeholder_dicts

    parsee_phs = session["parsee"]["placeholders"]
    _, parsee_sensitive = _split_placeholder_dicts(parsee_phs, timezone=timezone)
    return ParseeJob(
        template_path=template_path,
        parsee_phs=parsee_phs,
        recruiter_phs=session["placeholders"],
        first_pass=first_pass,
        recruiter_sensitive=recruiter_sensitive,
        parsee_sensitive=parsee_sensitive,
        **kw,
    )


def result(session_id: str, output_id: str, entry: dict | None) -> ParseeResult | None:
    """The API view of an output's ``parsee`` entry."""
    if not entry:
        return None
    from .preview import render_preview_html
    from .models import FieldDiff

    preview = None
    path = Path(entry["file_path"]) if entry.get("file_path") else None
    if entry.get("status") == "ok" and path is not None and path.exists():
        try:
            preview = render_preview_html(path, "docx")
        except Exception as exc:  # the file is still downloadable
            print(f"PARSEE PREVIEW FAILED [{session_id}/{output_id}]: {exc}")
    fields = entry.get("fields") or {}
    diffs = []
    for k, old in (entry.get("original_fields") or {}).items():
        new = fields.get(k, old)
        if new == REMOVE_SENTINEL:
            diffs.append(FieldDiff(key=k, old=old, new="", change_type="removed"))
        elif new != old:
            diffs.append(FieldDiff(key=k, old=old, new=new, change_type="modified"))
    return ParseeResult(
        status=entry.get("status", "failed"),
        preview_html=preview,
        download_url=(f"/api/output/{session_id}/{output_id}/parsee/download"
                      if entry.get("status") == "ok" else None),
        summary=entry.get("summary") or "",
        error=entry.get("error"),
        model=entry.get("model"),
        mirrored_keys=entry.get("mirrored_keys") or [],
        written_keys=entry.get("written_keys") or [],
        removed_keys=entry.get("removed_keys") or [],
        diffs=diffs,
    )
