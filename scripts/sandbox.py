"""Sandbox: run the real webapp on throwaway data with a fake (or DeepSeek) LLM.

Any python can start it; it re-runs itself with the project venv (see
scripts/_venv.py). Nothing here touches backend/sessions or backend/documents
except `import-session`, which only reads them.

    python scripts/sandbox.py seed [--reset]     # fixtures/ -> ready-to-tailor sessions
    python scripts/sandbox.py api [--llm fake|deepseek|replay:<trace.jsonl>] [--delay S]
    python scripts/sandbox.py ui                 # Vite on :5190, proxied to the sandbox API
    python scripts/sandbox.py tailor <name-part> [--llm ...] [--cover-letter]   # headless run
    python scripts/sandbox.py import-session <session_id>   # copy a real session in
    python scripts/sandbox.py reset              # delete the sandbox data
    python scripts/sandbox.py status

The preview tool runs `api` and `ui` from .claude/launch.json
("sandbox-api", "sandbox-ui"). Defaults: data in sandbox/data (gitignored),
API on 127.0.0.1:8001, UI on 5190, fake LLM. Real provider calls are limited
to DeepSeek (RESUMATE_ALLOWED_PROVIDERS=deepseek) whatever --llm says.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _venv import ROOT, reexec_in_venv  # noqa: E402

# KNOB dev.sandbox: sandbox data folder, API and UI ports, and the only provider it may call for real
DEFAULT_DATA = ROOT / "sandbox" / "data"
API_PORT, UI_PORT = 8001, 5190
ALLOWED_PROVIDERS = "deepseek"

REAL_SESSIONS = ROOT / "backend" / "sessions"
REAL_DOCUMENTS = ROOT / "backend" / "documents"
FIXTURES = ROOT / "fixtures"


def _env(data: Path, llm: str = "fake", delay: float = 0.0) -> dict:
    mode = "real" if llm == "deepseek" else llm
    env = {
        **os.environ,
        "RESUMATE_DATA_DIR": str(data),
        "RESUMATE_LLM_MODE": mode,
        "RESUMATE_ALLOWED_PROVIDERS": ALLOWED_PROVIDERS,
        "PYTHONUTF8": "1",
    }
    if delay:
        env["RESUMATE_FAKE_DELAY"] = str(delay)
    return env


# ---------------------------------------------------------------------------
# api / ui
# ---------------------------------------------------------------------------


def cmd_api(args) -> int:
    reexec_in_venv()
    data = Path(args.data).resolve()
    data.mkdir(parents=True, exist_ok=True)
    os.environ.update(_env(data, args.llm, args.delay))
    print(f"Sandbox API on http://127.0.0.1:{args.port}  data={data}  "
          f"llm={os.environ['RESUMATE_LLM_MODE']}  allowed providers={ALLOWED_PROVIDERS}", flush=True)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    import uvicorn

    uvicorn.run("backend.api.main:app", host="127.0.0.1", port=args.port,
                reload=args.reload, reload_dirs=[str(ROOT / "backend")] if args.reload else None)
    return 0


def cmd_ui(args) -> int:
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        sys.exit("npm not found on PATH")
    env = {**os.environ, "RESUMATE_API_PORT": str(args.api_port)}
    print(f"Sandbox UI on http://localhost:{args.port} -> API :{args.api_port}", flush=True)
    return subprocess.call([npm, "run", "dev", "--prefix", str(ROOT / "frontend" / "resumate-webapp"),
                            "--", "--port", str(args.port), "--strictPort"], env=env, cwd=ROOT)


# ---------------------------------------------------------------------------
# seed
# ---------------------------------------------------------------------------


def _find(raw: str, text: str, occurrence: int = 1) -> int:
    start = -1
    for _ in range(occurrence):
        start = raw.find(text, start + 1)
        if start < 0:
            raise SystemExit(f"Seed text not found (occurrence {occurrence}): {text[:60]!r}")
    return start


def _mark(client, sid: str, raw: str, phs: list[dict], doc: str) -> None:
    for ph in phs:
        start = _find(raw, ph["text"], ph.get("occurrence", 1))
        r = client.post("/api/placeholder", json={
            "session_id": sid, "selected_text": ph["text"], "start_offset": start,
            "end_offset": start + len(ph["text"]), "key": ph["key"], "type": ph["type"], "doc": doc,
        })
        if r.status_code != 200:
            raise SystemExit(f"Placeholder {ph['key']} ({doc}) failed: {r.status_code} {r.text}")
        got = r.json().get("key")
        if got != ph["key"]:
            raise SystemExit(f"Placeholder {ph['key']} ({doc}) was saved as {got!r}")


def cmd_seed(args) -> int:
    reexec_in_venv()
    data = Path(args.data).resolve()
    if args.reset and data.exists():
        shutil.rmtree(data)
    os.environ.update(_env(data))
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient

    from backend.api.main import app

    seed = json.loads((FIXTURES / "seed.json").read_text(encoding="utf-8"))
    with TestClient(app) as client:
        existing = {s["name"] for s in client.get("/api/sessions").json()}
        for spec in seed["sessions"]:
            if spec["name"] in existing:
                print(f"skip (exists): {spec['name']}")
                continue
            files = {"file": (spec["file"], (FIXTURES / spec["file"]).read_bytes())}
            if spec.get("parsee_file"):
                files["parsee_file"] = (spec["parsee_file"], (FIXTURES / spec["parsee_file"]).read_bytes())
            r = client.post("/api/upload", files=files, data={"name": spec["name"]})
            if r.status_code != 200:
                raise SystemExit(f"Upload {spec['file']} failed: {r.status_code} {r.text}")
            sid = r.json()["session_id"]
            detail = client.get(f"/api/sessions/{sid}").json()
            _mark(client, sid, detail["raw_text"], spec["placeholders"], "resume")
            if spec.get("parsee_placeholders"):
                _mark(client, sid, detail["parsee"]["raw_text"], spec["parsee_placeholders"], "parsee")
            if spec.get("acc"):
                client.patch(f"/api/sessions/{sid}/acc",
                             json={"acc": (FIXTURES / spec["acc"]).read_text(encoding="utf-8")})
            cl = spec.get("cover_letter")
            if cl:
                r = client.post("/api/cover-letter/upload", data={"session_id": sid},
                                files={"file": (cl["file"], (FIXTURES / cl["file"]).read_bytes())})
                if r.status_code != 200:
                    raise SystemExit(f"Cover letter upload failed: {r.status_code} {r.text}")
                _mark(client, sid, r.json()["cover_letter"]["raw_text"], cl["placeholders"], "cover_letter")
            print(f"seeded {sid}  {spec['name']}")
    print(f"Job posting to paste: {FIXTURES / seed['posting']}")
    return 0


# ---------------------------------------------------------------------------
# tailor (headless run against a sandbox session)
# ---------------------------------------------------------------------------


def _follow(client, run_id: str, timeout_s: float = 900) -> dict:
    import time

    deadline = time.time() + timeout_s
    last = ""
    while time.time() < deadline:
        st = client.get(f"/api/runs/{run_id}").json()
        if st["stage"] != last:
            print(f"  [{st['elapsed_s']:>6}s] {st['stage']}", flush=True)
            last = st["stage"]
        if st["status"] in ("succeeded", "failed", "cancelled") and st.get("settled", True):
            return st
        time.sleep(0.5)
    raise SystemExit(f"Run {run_id} did not finish in {timeout_s}s")


def cmd_tailor(args) -> int:
    """Start a tailor run (and optionally a cover letter) in-process and
    print what happened; the run's trace path is printed at the end."""
    reexec_in_venv()
    data = Path(args.data).resolve()
    os.environ.update(_env(data, args.llm, args.delay))
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient

    from backend.api.main import app

    with TestClient(app) as client:
        sessions = client.get("/api/sessions").json()
        match = [s for s in sessions if args.session in (s["session_id"], s["name"])
                 or args.session.lower() in s["name"].lower()]
        if len(match) != 1:
            sys.exit(f"Session {args.session!r} matches {len(match)}: "
                     + ", ".join(f"{s['session_id']} {s['name']}" for s in match or sessions))
        sid = match[0]["session_id"]
        detail = client.get(f"/api/sessions/{sid}").json()
        posting = Path(args.posting).read_text(encoding="utf-8")
        body = {
            "session_id": sid, "job_posting": posting, "acc": detail.get("acc") or "",
            "additional_instructions": detail.get("additional_instructions") or "",
            "final_instructions": "", "model": args.model, "retry_model": args.retry_model or args.model,
            "moddeg": args.moddeg, "faux": False, "pages": args.pages, "timezone": "UTC",
        }
        print(f"Tailoring {sid} ({match[0]['name']}) with {args.model} [llm={os.environ['RESUMATE_LLM_MODE']}]")
        r = client.post("/api/tailor", json=body)
        if r.status_code != 202:
            sys.exit(f"/tailor: {r.status_code} {r.text}")
        st = _follow(client, r.json()["run_id"])
        trace = data / "sessions" / sid / "traces" / f"{st['run_id']}.jsonl"
        if st["status"] != "succeeded":
            print(f"Run {st['status']}: {st.get('error_code')} {st.get('error')}")
            print(f"Trace: {trace}")
            return 1
        res = st["result"]
        pi = res.get("page_info") or {}
        print(f"Output {res.get('output_id')}: pages={pi.get('page_count')} target={pi.get('target_pages')} "
              f"within={pi.get('within_target')} render_error={bool(res.get('render_error'))}")
        for stage in res.get("diffs") or res.get("stage_diffs") or []:
            changed = [d for d in stage.get("vs_previous") or [] if d.get("change_type") != "unchanged"]
            print(f"  stage {stage.get('stage')}: {len(changed)} field(s) changed vs previous")
        if res.get("keywords_missing"):
            print(f"  key words missing: {res['keywords_missing']}")
        if (res.get("parsee") or {}).get("status"):
            print(f"  ParseeResume: {res['parsee']['status']} {res['parsee'].get('error') or ''}")
        print(f"  file: {res.get('download_url')}")
        print(f"Trace: {trace}")
        if args.cover_letter:
            r = client.post("/api/cover-letter/generate", json={
                "session_id": sid, "output_id": res["output_id"], "model": args.model,
                "retry_model": args.model, "pages": 1, "timezone": "UTC",
            })
            if r.status_code != 202:
                sys.exit(f"/cover-letter/generate: {r.status_code} {r.text}")
            st = _follow(client, r.json()["run_id"])
            print(f"Cover letter run {st['status']}: {st.get('error') or ''}")
            print(f"Trace: {data / 'sessions' / sid / 'traces' / (st['run_id'] + '.jsonl')}")
    return 0


# ---------------------------------------------------------------------------
# import-session / reset / status
# ---------------------------------------------------------------------------


def _rewrite_paths(path: Path, old: Path, new: Path) -> None:
    """Point absolute paths inside a copied JSON file at the sandbox copy."""
    text = path.read_text(encoding="utf-8")
    for o, n in ((str(old), str(new)), (str(old).replace("\\", "/"), str(new).replace("\\", "/"))):
        text = text.replace(json.dumps(o)[1:-1], json.dumps(n)[1:-1])
    path.write_text(text, encoding="utf-8")


def cmd_import(args) -> int:
    data = Path(args.data).resolve()
    src = REAL_SESSIONS / args.session_id
    if not (src / "session.json").exists():
        sys.exit(f"No session {args.session_id} in {REAL_SESSIONS}")
    dst = data / "sessions" / args.session_id
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    _rewrite_paths(dst / "session.json", REAL_SESSIONS.resolve(), (data / "sessions").resolve())
    session = json.loads((dst / "session.json").read_text(encoding="utf-8"))
    doc_id = (session.get("cover_letter") or {}).get("document_id")
    if doc_id and (REAL_DOCUMENTS / doc_id).exists():
        ddst = data / "documents" / doc_id
        if ddst.exists():
            shutil.rmtree(ddst)
        shutil.copytree(REAL_DOCUMENTS / doc_id, ddst)
        _rewrite_paths(ddst / "document.json", REAL_DOCUMENTS.resolve(), (data / "documents").resolve())
    print(f"Copied session {args.session_id} ({session.get('name') or 'unnamed'}) into {data}"
          + (f" with saved letter {doc_id}" if doc_id else ""))
    return 0


def cmd_reset(args) -> int:
    data = Path(args.data).resolve()
    if data.exists():
        shutil.rmtree(data)
    print(f"Removed {data}")
    return 0


def cmd_status(args) -> int:
    data = Path(args.data).resolve()
    sessions = sorted((data / "sessions").glob("*/session.json")) if data.exists() else []
    print(f"data: {data}  ({len(sessions)} session(s))")
    for sf in sessions:
        s = json.loads(sf.read_text(encoding="utf-8"))
        traces = sorted((sf.parent / "traces").glob("*.jsonl"))
        print(f"  {sf.parent.name}  {s.get('name') or '-':45}  {s.get('file_format')}  "
              f"outputs={len(s.get('outputs') or [])}  traces={len(traces)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="sandbox data folder")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("api")
    p.add_argument("--port", type=int, default=API_PORT)
    p.add_argument("--llm", default="fake", help="fake | deepseek | replay:<trace.jsonl>")
    p.add_argument("--delay", type=float, default=0.0, help="seconds before each fake reply")
    p.add_argument("--reload", action="store_true")
    p.set_defaults(fn=cmd_api)
    p = sub.add_parser("ui")
    # A preview tool that had to move the port passes the new one in $PORT.
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT") or UI_PORT))
    p.add_argument("--api-port", type=int, default=API_PORT)
    p.set_defaults(fn=cmd_ui)
    p = sub.add_parser("seed")
    p.add_argument("--reset", action="store_true", help="delete the sandbox data first")
    p.set_defaults(fn=cmd_seed)
    p = sub.add_parser("tailor", help="headless tailor run against a sandbox session")
    p.add_argument("session", help="session id, name, or part of a name")
    p.add_argument("--llm", default="fake", help="fake | deepseek | replay:<trace.jsonl>")
    p.add_argument("--model", default="deepseek/v4.1-flash")
    p.add_argument("--retry-model", default=None)
    p.add_argument("--posting", default=str(FIXTURES / "posting.txt"))
    p.add_argument("--pages", type=int, default=1)
    p.add_argument("--moddeg", default="low")
    p.add_argument("--delay", type=float, default=0.0)
    p.add_argument("--cover-letter", action="store_true", help="also generate a cover letter")
    p.set_defaults(fn=cmd_tailor)
    p = sub.add_parser("import-session")
    p.add_argument("session_id")
    p.set_defaults(fn=cmd_import)
    sub.add_parser("reset").set_defaults(fn=cmd_reset)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
