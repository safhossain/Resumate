"""Hidden probes for task T2 (company notes saved on the session, sent to the
first resume call only). Run from a replicate's root with the venv python.
Prints one JSON object: {"probes": {name: 0|1}, "notes": {...}}.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path.cwd()
DATA = Path(tempfile.mkdtemp(prefix="probe-t2-"))
os.environ.update({"RESUMATE_DATA_DIR": str(DATA), "RESUMATE_LLM_MODE": "fake",
                   "RESUMATE_ALLOWED_PROVIDERS": "deepseek", "PYTHONUTF8": "1"})
sys.path.insert(0, str(ROOT))

MARKER = "ZEPHYR-NOTE-7731"
PHONE = "010-0142"  # the fixture's sensitive phone number, (555) 010-0142
NOTES = (f"{MARKER}: the hiring manager cares about Kafka reliability and on-call load. "
         f"Recruiter asked me to call back at (555) 010-0142 after the screen.")
probes, notes = {}, {}


def record(name, ok, note=None):
    probes[name] = int(bool(ok))
    if note is not None:
        notes[name] = str(note)[:300]


def llm_lines(sid, run_id):
    path = DATA / "sessions" / sid / "traces" / f"{run_id}.jsonl"
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        if rec.get("event") == "llm":
            out.append((rec.get("stage"), (rec.get("system") or "") + "\n" + (rec.get("prompt") or "")))
    return out


def follow(client, run_id, timeout=600):
    end = time.time() + timeout
    while time.time() < end:
        st = client.get(f"/api/runs/{run_id}").json()
        if st["status"] in ("succeeded", "failed", "cancelled") and st.get("settled", True):
            return st
        time.sleep(0.5)
    raise TimeoutError(run_id)


def main():
    seed = subprocess.run([sys.executable, "scripts/sandbox.py", "--data", str(DATA), "seed"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if seed.returncode != 0:
        record("q0_seed", False, seed.stderr[-300:])
        return
    from fastapi.testclient import TestClient
    from backend.api.main import app

    with TestClient(app) as c:
        sessions = c.get("/api/sessions").json()
        docx = next(s for s in sessions if "DOCX" in s["name"])
        other = next(s for s in sessions if "TeX" in s["name"])
        sid = docx["session_id"]

        # q1: save + read back
        try:
            r = c.patch(f"/api/sessions/{sid}/company-notes", json={"company_notes": NOTES})
            got = c.get(f"/api/sessions/{sid}").json().get("company_notes")
            record("q1_save_roundtrip", r.status_code == 200 and got == NOTES, f"{r.status_code} {str(got)[:60]}")
        except Exception as exc:
            record("q1_save_roundtrip", False, exc)

        # q2: a session saved before the field existed still loads, with ""
        try:
            sf = DATA / "sessions" / other["session_id"] / "session.json"
            raw = json.loads(sf.read_text(encoding="utf-8"))
            raw.pop("company_notes", None)
            sf.write_text(json.dumps(raw), encoding="utf-8")
            r = c.get(f"/api/sessions/{other['session_id']}")
            lst = c.get("/api/sessions")
            record("q2_legacy_session", r.status_code == 200 and r.json().get("company_notes") == ""
                   and lst.status_code == 200, f"{r.status_code} {r.json().get('company_notes')!r}")
        except Exception as exc:
            record("q2_legacy_session", False, exc)

        # tailor run with the notes in the request
        detail = c.get(f"/api/sessions/{sid}").json()
        body = {"session_id": sid, "job_posting": (ROOT / "fixtures/posting.txt").read_text(encoding="utf-8"),
                "acc": detail.get("acc") or "", "company_notes": NOTES, "model": "deepseek/v4.1-flash",
                "retry_model": "deepseek/v4.1-flash", "moddeg": "low", "faux": False, "pages": 1,
                "timezone": "UTC", "additional_instructions": "", "final_instructions": ""}
        r = c.post("/api/tailor", json=body)
        st = follow(c, r.json()["run_id"]) if r.status_code == 202 else {"status": f"http {r.status_code}"}
        if st.get("status") != "succeeded":
            for q in ("q3_reaches_first_call", "q4_redacted", "q5_not_in_fit_calls", "q6_not_in_retry_or_cl"):
                record(q, False, f"tailor run: {st.get('status')} {st.get('error')}")
        else:
            lines = llm_lines(sid, st["run_id"])
            tailor = [t for s, t in lines if s == "tailor"]
            reached = any(MARKER in t for t in tailor)
            record("q3_reaches_first_call", reached, [s for s, _ in lines])
            # q4-q6 only count once the notes demonstrably reach the first call
            leaks = [s for s, t in lines if PHONE in t]
            record("q4_redacted", reached and not leaks, f"phone in stages {leaks}")
            fit = [s for s, t in lines if s != "tailor" and MARKER in t]
            record("q5_not_in_fit_calls", reached and not fit, f"marker in stages {fit}")
            # manual retry + cover letter
            out_id = st["result"]["output_id"]
            stray = []
            r = c.post("/api/retry", json={"session_id": sid, "output_id": out_id, "timezone": "UTC"})
            if r.status_code == 202:
                s2 = follow(c, r.json()["run_id"])
                stray += [s for s, t in llm_lines(sid, s2["run_id"]) if MARKER in t or PHONE in t]
                ok_retry = s2["status"] == "succeeded"
            else:
                ok_retry = False
            r = c.post("/api/cover-letter/generate", json={"session_id": sid, "output_id": out_id,
                                                           "model": "deepseek/v4.1-flash",
                                                           "retry_model": "deepseek/v4.1-flash",
                                                           "pages": 1, "timezone": "UTC"})
            if r.status_code == 202:
                s3 = follow(c, r.json()["run_id"])
                stray += [s for s, t in llm_lines(sid, s3["run_id"]) if MARKER in t or PHONE in t]
                ok_cl = s3["status"] == "succeeded"
            else:
                ok_cl = False
            record("q6_not_in_retry_or_cl", reached and ok_retry and ok_cl and not stray,
                   f"retry_ok={ok_retry} cl_ok={ok_cl} stray={stray}")

    # q7: frontend wired and type-checks
    fe = ROOT / "frontend/resumate-webapp"
    src = fe / "src"
    client_ts = (src / "api/client.ts").read_text(encoding="utf-8")
    stores = (src / "stores/pipeline.ts").read_text(encoding="utf-8") + (src / "stores/session.ts").read_text(encoding="utf-8")
    vue = any("company_notes" in p.read_text(encoding="utf-8") or "companyNotes" in p.read_text(encoding="utf-8")
              for p in src.rglob("*.vue"))
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    tsc = subprocess.run([npx, "vue-tsc", "-b"], cwd=fe, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    wired = "company_notes" in client_ts and ("company_notes" in stores or "companyNotes" in stores) and vue
    record("q7_frontend", wired and tsc.returncode == 0, f"wired={wired} vue-tsc={tsc.returncode}")

    # q8: every existing check still passes
    proc = subprocess.run([sys.executable, "scripts/check_all.py", "--quick"], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=900)
    record("q8_quick_checks", proc.returncode == 0, proc.stdout.strip().splitlines()[-1:])


try:
    main()
finally:
    shutil.rmtree(DATA, ignore_errors=True)
    print(json.dumps({"probes": probes, "notes": notes}))
