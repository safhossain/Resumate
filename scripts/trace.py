"""Read run traces (backend/run_trace.py). Stdlib only: any python works.

    python scripts/trace.py                    # list recent traces (sandbox data)
    python scripts/trace.py --real             # ... in backend/sessions instead
    python scripts/trace.py latest             # timeline of the newest trace
    python scripts/trace.py <run_id|path>      # timeline of one trace
    python scripts/trace.py <run> --show 5     # event 5 in full (system, prompt, reply)
    python scripts/trace.py <run> --show 5 --part prompt
    python scripts/trace.py <run> --scan       # any sensitive value in a prompt? (exit 1)

The timeline numbers every event; LLM events show stage, model, mode
(real / fake / replay), duration and reply size; page events show the page
count; fit_plan events show the planned keys and cuts.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANDBOX = ROOT / "sandbox" / "data" / "sessions"
REAL = ROOT / "backend" / "sessions"


def _all_traces(base: Path) -> list[Path]:
    return sorted(base.glob("*/traces/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)


def _load(path: Path) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def _resolve(ref: str, base: Path) -> Path:
    p = Path(ref)
    if p.exists():
        return p
    traces = _all_traces(base)
    if ref == "latest" and traces:
        return traces[0]
    hits = [t for t in traces if t.stem.startswith(ref)]
    if len(hits) == 1:
        return hits[0]
    sys.exit(f"No single trace matches {ref!r} under {base} ({len(hits)} found)")


def _size(v) -> str:
    n = len(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _pt(v) -> str:
    return "?" if v is None else f"{v:.0f}"


def _line(i: int, r: dict) -> str:
    ev = r.get("event")
    head = f"{i:>3} {r.get('t', 0):>7.2f}s  {ev:<14}"
    if ev == "llm":
        err = f"  ERROR {r['error']}" if r.get("error") else f"  reply {_size(r.get('reply'))}"
        return (f"{head}{r.get('stage', '?'):<22} {r.get('model')} [{r.get('mode')}] "
                f"effort={r.get('effort')} {r.get('duration_s')}s  prompt {_size(r.get('prompt', ''))}{err}")
    if ev == "pages":
        info = r.get("info") or {}
        extra = f"  edited={list(r['edited'])}" if r.get("edited") else ""
        return (f"{head}{r.get('stage')}: pages={info.get('page_count')} "
                f"fill={round((info.get('last_page_fill_pct') or 0) * 100)}% target={r.get('target')}{extra}")
    if ev == "fit_plan":
        sel = ", ".join(f"{e['key']}(-{e.get('suggested_cut')}ch, {e.get('lines_now')}->{e.get('target_lines')})"
                        for e in r.get("selected") or [])
        return (f"{head}pass {r.get('pass_n')}: pages={r.get('pages_now')} need={_pt(r.get('required_pt'))}pt "
                f"plan={_pt(r.get('planned_pt'))}pt  {sel or '(nothing planned)'}")
    if ev == "undo_trial":
        return f"{head}{r.get('key')}: pages={(r.get('info') or {}).get('page_count')} kept_original={r.get('kept_original')}"
    if ev == "run_start":
        return f"{head}{r.get('kind')} run {r.get('run_id')} session {r.get('session_id')} at {r.get('started_at')}"
    if ev == "run_end":
        return f"{head}{r.get('status')} {r.get('error_code') or ''} {r.get('error') or ''}".rstrip()
    rest = {k: v for k, v in r.items() if k not in ("t", "event", "run_stage")}
    return f"{head}{json.dumps(rest, ensure_ascii=False)[:160]}"


def _sensitive_values(session_dir: Path) -> dict[str, str]:
    """Sensitive placeholder values of every document in a session (resume,
    ParseeResume, cover letter; a linked saved letter is read from documents/)."""
    data = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    docs = [data, data.get("parsee") or {}]
    cl = data.get("cover_letter") or {}
    if cl.get("document_id"):
        doc_file = session_dir.parent.parent / "documents" / cl["document_id"] / "document.json"
        if doc_file.exists():
            cl = json.loads(doc_file.read_text(encoding="utf-8"))
    docs.append(cl)
    out: dict[str, str] = {}
    for doc in docs:
        for key, ph in (doc.get("placeholders") or {}).items():
            if ph.get("type") != "sensitive" or key.startswith("date_"):
                continue
            for v in (ph.get("value"), ph.get("selected_text")):
                if isinstance(v, str) and len(v.strip()) >= 4:
                    out[f"{key}:{v.strip()}"] = v.strip()
    return out


def _scan(path: Path, events: list[dict]) -> int:
    values = _sensitive_values(path.parent.parent)
    hits = 0
    for i, r in enumerate(events):
        if r.get("event") != "llm":
            continue
        sent = ((r.get("system") or "") + "\n" + (r.get("prompt") or "")).lower()
        found = sorted({label.split(":", 1)[0] for label, v in values.items() if v.lower() in sent})
        if found:
            hits += 1
            print(f"event {i} ({r.get('stage')}): sensitive value(s) of {', '.join(found)} in the prompt")
    print(f"scanned {sum(r.get('event') == 'llm' for r in events)} LLM call(s) against "
          f"{len(values)} sensitive value(s): {'LEAK' if hits else 'clean'}")
    return 1 if hits else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trace", nargs="?", help="'latest', a run id (prefix) or a path")
    ap.add_argument("--real", action="store_true", help="look in backend/sessions")
    ap.add_argument("--data", help="sandbox data folder (default sandbox/data)")
    ap.add_argument("--show", type=int, help="print event N in full")
    ap.add_argument("--part", choices=["system", "prompt", "reply"], help="with --show: one part only")
    ap.add_argument("-n", type=int, default=15, help="traces to list")
    ap.add_argument("--scan", action="store_true",
                    help="check every prompt sent for the session's sensitive values (exit 1 on a hit)")
    args = ap.parse_args()
    base = REAL if args.real else (Path(args.data) / "sessions" if args.data else SANDBOX)

    if not args.trace:
        for t in _all_traces(base)[: args.n]:
            events = _load(t)
            start = next((e for e in events if e.get("event") == "run_start"), {})
            end = next((e for e in events if e.get("event") == "run_end"), {})
            llm = sum(e.get("event") == "llm" for e in events)
            print(f"{t.stem}  {start.get('started_at', '?')}  {start.get('kind', '?'):<12} "
                  f"{end.get('status', 'running?'):<10} llm={llm:<3} session={t.parent.parent.name}")
        return 0

    path = _resolve(args.trace, base)
    events = _load(path)
    if args.scan:
        return _scan(path, events)
    if args.show is not None:
        r = events[args.show]
        if args.part:
            v = r.get(args.part)
            print(v if isinstance(v, str) else json.dumps(v, indent=2, ensure_ascii=False))
            return 0
        for k, v in r.items():
            if k in ("system", "prompt"):
                print(f"===== {k} =====\n{v}")
            elif k == "reply":
                print(f"===== reply =====\n{v if isinstance(v, str) else json.dumps(v, indent=2, ensure_ascii=False)}")
            else:
                print(f"{k}: {json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v}")
        return 0
    print(path)
    stage = None
    for i, r in enumerate(events):
        if r.get("run_stage") != stage:
            stage = r.get("run_stage")
        print(_line(i, r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
