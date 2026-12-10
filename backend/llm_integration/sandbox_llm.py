"""Offline LLM for the sandbox and tests: no network, no API keys, no cost.

Selected with the ``RESUMATE_LLM_MODE`` environment variable (read by
``api_gateway._call`` on every call):

- ``fake``: deterministic, schema-valid replies shaped like real ones, so
  the whole pipeline runs. The first tailoring call lengthens long values a
  little (``RESUMATE_FAKE_GROWTH=0`` turns that off) so a resume near its
  page limit overflows and page fitting really runs; page-fit edits cut
  about the characters the EDIT PLAN asks for; cover letters, repairs and
  the ParseeResume call get plausible text. Never deletes a bullet.
- ``replay:<trace.jsonl>``: replies recorded in a run trace
  (``backend/run_trace.py``), in order per call stage; when a stage runs
  out, it falls back to ``fake``. Replies are fitted to the current schema
  (missing required keys filled from the fake reply, extra keys dropped).

``RESUMATE_FAKE_DELAY=<seconds>`` sleeps before each reply (to test
spinners and Cancel).

``classify`` names the call stage from its schema and system prompt; the
trace uses it too.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import Counter
from pathlib import Path

from backend.constants import REMOVE_SENTINEL

# ---------------------------------------------------------------------------
# Stage
# ---------------------------------------------------------------------------


def classify(system: str | None, schema: dict | None) -> str:
    """Call stage: tailor, retry, keyword_repair, declutter, cover_letter,
    cover_letter_freeform, cl_retry, cl_repair, parsee, text or unknown."""
    if schema is None:
        return "text"
    props = schema.get("properties") or {}
    if {"company", "role", "posting"} <= set(props):
        return "declutter"
    if "key_words_identified" in props:
        return "tailor"
    if "cover_letter_text" in props:
        return "cover_letter_freeform"
    from .COVER_LETTER_CALL import CL_REPAIR_SYSTEM, CL_RETRY_SYSTEM
    from .LLM_CALL import KEYWORD_REPAIR_SYSTEM, RETRY_SYSTEM
    from .PARSEE_CALL import PARSEE_SYSTEM

    text = (system or "").lstrip()
    for stage, const in (("retry", RETRY_SYSTEM), ("keyword_repair", KEYWORD_REPAIR_SYSTEM),
                         ("cl_retry", CL_RETRY_SYSTEM), ("cl_repair", CL_REPAIR_SYSTEM),
                         ("parsee", PARSEE_SYSTEM)):
        if text.startswith(const.lstrip()[:80]):
            return stage
    if {"placeholders", "tables", "actions"} & set(props):
        return "cover_letter"
    return "unknown"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"\{\{.*?\}\}|\(\(\(.*?\)\)\)")
_STOP = {
    "the", "and", "you", "our", "we", "with", "for", "will", "are", "this", "that", "your",
    "who", "what", "about", "role", "team", "work", "including", "experience", "years",
    "strong", "ability", "must", "have", "has", "from", "into", "their", "they", "job",
    "company", "benefits", "salary", "apply", "equal", "opportunity", "employer", "us",
    "a", "an", "in", "of", "to", "on", "or", "as", "is", "be", "at", "by", "it",
    "engineer", "engineers", "senior", "junior", "backend", "systems", "design", "build",
    "north", "america", "nice", "comfort", "only", "submit", "improve", "own", "mentor",
    "compensation", "acme", "freight", "about", "how", "if", "please",
}


def _body(prompt: str) -> dict:
    """The JSON payload at the start of a user prompt ({} if there is none)."""
    try:
        obj, _ = json.JSONDecoder().raw_decode(prompt.lstrip())
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        return {}


def _keywords(text: str, limit: int = 10, prefer: str = "") -> list[str]:
    """Tech-looking terms of a posting (deterministic). Terms that also occur
    in *prefer* (the resume and ACC) come first, then the most frequent."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9+#.\-]*[A-Za-z0-9+#]", text or "")
    counts: Counter = Counter()
    for w in words:
        if w.lower() in _STOP or len(w) < 2:
            continue
        if w[0].isupper() or any(c.isdigit() or c in "+#" for c in w):
            counts[w] += 1
    known = (prefer or "").lower()
    ranked = sorted(counts.items(), key=lambda kv: (kv[0].lower() not in known, -kv[1], kv[0]))
    return [w for w, _ in ranked[:limit]]


def _long(value: str) -> bool:
    """A sentence-like value (bullet, summary): not a skills list or a title."""
    return (isinstance(value, str) and len(value.split()) >= 6 and value.rstrip().endswith(".")
            and not _TOKEN.search(value) and REMOVE_SENTINEL not in value)


def _grow(value: str, keyword: str) -> str:
    """Append a short, plausible clause before the final period."""
    end = "." if value.rstrip().endswith(".") else ""
    core = value.rstrip().rstrip(".")
    return (f"{core}, applying {keyword} practices to deliver measurable, well documented "
            f"results for the team and its customers{end}")


def _trim(value: str, cut: int) -> str:
    """Drop words from the end until about *cut* characters are gone
    (keeps at least four words, never splits a token)."""
    if not isinstance(value, str) or _TOKEN.search(value):
        return value
    end = "." if value.rstrip().endswith(".") else ""
    words = value.rstrip().rstrip(".").split()
    target = len(value) - max(1, cut)
    while len(words) > 4 and len(" ".join(words)) + len(end) > target:
        words.pop()
    return " ".join(words).rstrip(",;:") + end


def _rows(body_table: dict, cols: int) -> list[list[str]]:
    rows = body_table.get("current_rows") or body_table.get("rows") or []
    return [[str(c) for c in (r if isinstance(r, list) else list(r.values()))][:cols] for r in rows]


def _row_objects(rows: list[list[str]], cols: int) -> list[dict]:
    return [{f"col_{i + 1}": (r[i] if i < len(r) else "") for i in range(cols)} for r in rows]


def _cols(schema_rows: dict) -> int:
    return len(((schema_rows.get("items") or {}).get("properties") or {}))


def _fill(schema: dict, hint: str = "fake") -> object:
    """A minimal value for any schema (the fallback for unknown stages)."""
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: _fill(v, k) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        return []
    if t == "integer":
        return 0
    if t == "number":
        return 0.0
    if t == "boolean":
        return False
    return f"Fake {hint}"


def _conform(reply: object, schema: dict, fallback: object) -> object:
    """Fit a (recorded) reply to *schema*: keep known keys, fill missing ones."""
    if schema.get("type") != "object" or not isinstance(reply, dict) or not isinstance(fallback, dict):
        return reply if reply is not None else fallback
    props = schema.get("properties") or {}
    out = {}
    for key, sub in props.items():
        if key in reply:
            out[key] = _conform(reply[key], sub, fallback.get(key))
        elif key in fallback:
            out[key] = fallback[key]
    if schema.get("additionalProperties", True) is not False:
        out.update({k: v for k, v in reply.items() if k not in out})
    return out


# ---------------------------------------------------------------------------
# Fake replies per stage
# ---------------------------------------------------------------------------

_SUMMARY = "Fake LLM (sandbox): "


def _fake(stage: str, prompt: str, schema: dict | None) -> object:
    if schema is None:
        return "Fake LLM reply (RESUMATE_LLM_MODE=fake)."
    body = _body(prompt)
    props = schema.get("properties") or {}

    if stage == "declutter":
        noise = re.compile(r"salary|\$\d|benefit|401|insurance|vacation|equal opportunity|"
                           r"accommodation|privacy|how to apply", re.I)
        kept = [p for p in re.split(r"\n\s*\n", prompt) if not noise.search(p)]
        role = next((ln.strip() for ln in prompt.splitlines() if ln.strip()), "")
        company = re.search(r"(?:Company|About)\s*:?\s*([A-Z][\w&.\- ]{1,40})", prompt)
        return {"company": company.group(1).strip() if company else "",
                "role": role[:80], "posting": "\n\n".join(kept).strip() or prompt}

    if stage == "tailor":
        keys = list((props.get("placeholders") or {}).get("properties") or {})
        current = body.get("placeholders") or {}
        kws = _keywords(body.get("job_posting", ""),
                        prefer=f"{body.get('full_resume', '')} {body.get('acc', '')}") or ["the posting's tools"]
        grow = os.environ.get("RESUMATE_FAKE_GROWTH", "1") != "0"
        values, i = {}, 0
        for key in keys:
            value = current.get(key, "")
            if grow and _long(value) and "_role" not in key and "_url" not in key:
                values[key] = _grow(value, kws[i % len(kws)])
                i += 1
            else:
                values[key] = value
        return {"placeholders": values, "key_words_identified": kws[:8],
                "changes_summary": _SUMMARY + f"lengthened {i} value(s) with posting terms."}

    if stage in ("retry", "keyword_repair"):
        if stage == "keyword_repair":
            return {"edits": [], "changes_summary": _SUMMARY + "no key words restored."}
        current = body.get("placeholders") or {}
        cuts = {m.group(1): int(m.group(2)) for m in re.finditer(
            r"^\s+- (\S+) \([^)]*\):.*\n\s+Cut about (\d+) characters", prompt, re.M)}
        if cuts:
            planned = {k: c for k, c in cuts.items() if k in current}
        else:  # no plan: trim the two longest values a little
            planned = {k: 15 for k in sorted(current, key=lambda k: -len(current[k]))[:2]}
        edits = [{"key": k, "value": _trim(current[k], c)} for k, c in planned.items()]
        edits = [e for e in edits if e["value"] != current[e["key"]]]
        return {"edits": edits,
                "changes_summary": _SUMMARY + f"trimmed {len(edits)} planned value(s)."}

    if stage == "cover_letter":
        target = body.get("target") or "this role"
        kws = body.get("keywords") or ["the required skills"]
        out: dict = {}
        if "placeholders" in props:
            out["placeholders"] = {
                k: f"I would bring hands-on {kws[i % len(kws)]} experience to {target}."
                for i, k in enumerate((props["placeholders"].get("properties") or {}))
            }
        if "tables" in props:
            out["tables"] = {}
            for tid, sub in (props["tables"].get("properties") or {}).items():
                cols = _cols(sub)
                rows = _rows((body.get("tables") or {}).get(tid) or {}, cols)
                rows = rows or [[f"Requirement {n}"] + [f"Evidence {n}"] * (cols - 1) for n in (1, 2)]
                out["tables"][tid] = _row_objects(rows, cols)
        if "actions" in props:
            out["actions"] = []
        out["changes_summary"] = _SUMMARY + "wrote placeholder letter text."
        return out

    if stage == "cover_letter_freeform":
        markers = body.get("markers") or []
        sign = markers[0] if markers else ""
        return {"cover_letter_text": ("Dear Hiring Manager,\n\nThis is a fake cover letter written "
                                      "by the sandbox LLM.\n\nSincerely,\n" + str(sign)).strip(),
                "changes_summary": _SUMMARY + "wrote a freeform letter."}

    if stage == "cl_retry":
        current = body.get("placeholders") or {}
        edits = [{"key": k, "value": _trim(v, max(10, len(v) // 7))} for k, v in current.items()
                 if isinstance(v, str) and len(v.split()) > 6]
        out = {"edits": [e for e in edits if e["value"] != current[e["key"]]]}
        if "tables" in props:
            out["tables"] = {}
            for tid, sub in (props["tables"].get("properties") or {}).items():
                cols = _cols(sub)
                rows = _rows((body.get("tables") or {}).get(tid) or {}, cols)
                out["tables"][tid] = _row_objects(rows[:-1] if len(rows) > 1 else rows, cols)
        out["changes_summary"] = _SUMMARY + "shortened the letter."
        return out

    if stage == "cl_repair":
        flagged = body.get("flagged") or {}
        edits = [{"key": k, "value": re.sub(r"\s*\$?\d[\d,.]*\s*%?", "", (v or {}).get("value", "")).strip()
                  or "I worked on this with my team."} for k, v in flagged.items()]
        return {"edits": edits, "changes_summary": _SUMMARY + "removed flagged numbers."}

    if stage == "parsee":
        current = body.get("placeholders") or {}
        kws = body.get("keywords") or ["the posting's tools"]
        values = {k: (_grow(v, kws[i % len(kws)]) if _long(v) else v)
                  for i, (k, v) in enumerate(current.items())}
        keys = list((props.get("placeholders") or {}).get("properties") or {})
        return {"placeholders": {k: values.get(k, "") for k in keys},
                "changes_summary": _SUMMARY + "rewrote the ParseeResume-only values."}

    return _fill(schema)


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------

_REPLAY_LOCK = threading.Lock()
_REPLAY: dict[str, dict] = {}  # path -> {"mtime", "queues": {stage: [reply, ...]}}


def _replay_next(path: str, stage: str):
    p = Path(path)
    with _REPLAY_LOCK:
        mtime = p.stat().st_mtime
        state = _REPLAY.get(path)
        if state is None or state["mtime"] != mtime:
            queues: dict[str, list] = {}
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("event") == "llm" and "reply" in rec and not rec.get("error"):
                        queues.setdefault(rec.get("stage") or "unknown", []).append(rec["reply"])
            state = _REPLAY[path] = {"mtime": mtime, "queues": queues}
        queue = state["queues"].get(stage) or []
        return queue.pop(0) if queue else None


def reset_replay() -> None:
    """Forget replay positions (the next call re-reads the trace from the start)."""
    with _REPLAY_LOCK:
        _REPLAY.clear()


# ---------------------------------------------------------------------------
# Entry point (api_gateway._call)
# ---------------------------------------------------------------------------


def respond(mode: str, stage: str, prompt: str, schema: dict | None, system: str | None):
    """Return ``(reply, source)`` for a non-real *mode*; source is
    ``fake``, ``replay`` or ``fake(replay exhausted)``."""
    delay = float(os.environ.get("RESUMATE_FAKE_DELAY") or 0)
    if delay > 0:
        time.sleep(delay)
    fake = _fake(stage, prompt, schema)
    if mode.startswith("replay:"):
        recorded = _replay_next(mode.split(":", 1)[1], stage)
        if recorded is not None:
            return (_conform(recorded, schema, fake) if schema else recorded), "replay"
        return fake, "fake(replay exhausted)"
    if mode == "fake":
        return fake, "fake"
    raise ValueError(f"Unknown RESUMATE_LLM_MODE {mode!r} (use real, fake or replay:<trace.jsonl>)")
