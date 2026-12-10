"""Parsee session check (docs/PARSEE_RESUME.md); makes no network calls.

Run with the project venv: python scripts/check_parsee_session.py
Every session lives in a new temporary folder with invented documents and a
fake LLM. Checks:

- Parsee uploads need two .docx files; they start with Auto-Generate Cover
  Letter off; standard sessions are unchanged.
- An unnamed ParseeResume placeholder whose text matches a RecruiterResume
  placeholder takes that key (a mirror).
- A mirror whose type differs between the files blocks Tailor.
- Mirrors take the RecruiterResume's FIRST-PASS values, not page-fit edits;
  Parsee-only tailor keys are written by the follow-up call; sensitive values
  are filled locally and never reach any prompt.
- The follow-up call sees its own keys as tokens, mirrored text, markers for
  sensitive spans and the Recruiter-only values.
- A first-pass removal is removed from the ParseeResume too.
- Manual retries keep the ParseeResume; a failed follow-up keeps the
  RecruiterResume output and Regenerate fixes it.
- The follow-up call may remove only standalone Parsee-only bullets; an
  entry never loses its last bullet (a first-pass mirror removal counts);
  blanks and non-bullet lines keep their text; removals show in the result.
- Auto-place mirrors deletes every ParseeResume placeholder (detached ones
  included) and places the RecruiterResume's keys and types where their text
  is found: exactly, ignoring case and spacing, or fuzzily.
"""
from __future__ import annotations

from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NAME = "PRIVATE_CANDIDATE_GAMMA"
EMAIL = "gamma.private@example.invalid"
PHONE = "PRIVATE_PHONE_555"
BULLET_1 = "Built Python automation tools for reliable releases."
BULLET_2 = "Validated releases with automated tests."
SUMMARY = "Practical engineer focused on reliable delivery."
EXTRA_JOB = "Robotics Intern at Example Bots"
EXTRA_BULLET = "Programmed robot arms in C plus plus."
POSTING = "Example Robotics seeks a Software Engineer to build Python automation tools."


def docx_bytes(lines: list[str]) -> bytes:
    from docx import Document
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


RECRUITER = [NAME, EMAIL, "Software Engineer at Example Co", SUMMARY, BULLET_1, BULLET_2]
PARSEE = [NAME, EMAIL, PHONE, "Bachelor of Engineering", "Software Engineer at Example Co",
          BULLET_1, BULLET_2, EXTRA_JOB, EXTRA_BULLET]


def checked(response, expected: int = 200):
    assert response.status_code == expected, (response.status_code, response.text)
    return response.json()


def mark(client, sid, raw, text, *, key=None, sensitive=False, doc="resume"):
    start = raw.index(text)
    body = {"session_id": sid, "type": "sensitive" if sensitive else "tailor",
            "selected_text": text, "start_offset": start, "end_offset": start + len(text), "doc": doc}
    if key:
        body["key"] = key
    return checked(client.post("/api/placeholder", json=body))


def wait_run(client, start, *, expect="succeeded", timeout=60):
    rid = checked(start, 202)["run_id"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = checked(client.get(f"/api/runs/{rid}"))
        if status["status"] in ("failed", "cancelled", "succeeded") and status["settled"]:
            assert status["status"] == expect, (status["status"], status["error"])
            return status["result"] if expect == "succeeded" else status
        time.sleep(0.05)
    raise AssertionError("run timed out")


def doc_text(path) -> str:
    from docx import Document
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


class FakeLLM:
    def __init__(self):
        self.calls: list[dict] = []
        self.fail_parsee = False

    def __call__(self, model, prompt, schema, system=None, effort=None):
        from backend.llm_integration import LLM_CALL as resume, PARSEE_CALL as parsee_call
        both = prompt + "\n" + (system or "")
        for secret in (NAME, EMAIL, PHONE):
            assert secret not in both, f"sensitive value reached a prompt: {secret}"
        body, _ = json.JSONDecoder().raw_decode(prompt.lstrip())
        if (system or "").startswith(parsee_call.PARSEE_SYSTEM.split("@@")[0]):
            stage = "parsee"
        elif "key_words_identified" in schema.get("properties", {}):
            stage = "tailor"
        elif (system or "").startswith(resume.RETRY_SYSTEM):
            stage = "retry"
        elif (system or "").startswith(resume.KEYWORD_REPAIR_SYSTEM):
            stage = "keyword_repair"
        else:
            raise AssertionError(f"unexpected call: {(system or '')[:60]}")
        self.calls.append({"stage": stage, "body": body, "effort": effort})
        if stage == "tailor":
            assert "parser_resume" not in body and EXTRA_JOB not in prompt, \
                "the first call must never see the ParseeResume"
            return {"placeholders": {k: "FIRSTPASS " + v for k, v in body["placeholders"].items()},
                    "key_words_identified": ["Python"], "changes_summary": "Emphasised automation."}
        if stage == "retry":
            return {"edits": [{"key": "bullet_1", "value": "PAGEFIT Python tools."}],
                    "changes_summary": "Shortened one bullet."}
        if stage == "keyword_repair":
            return {"edits": [], "changes_summary": ""}
        if self.fail_parsee:
            raise RuntimeError("provider down")
        return {"placeholders": {k: "PARSEEFILL " + v for k, v in body["placeholders"].items()},
                "changes_summary": "Tailored the extra job."}


def check_parsee_removals(workdir: Path) -> None:
    """The follow-up call may remove standalone Parsee-only bullets only; an
    entry never loses its last bullet; mirrors and non-bullet lines stay."""
    from backend.api import parsee as parsee_mod
    from backend.constants import REMOVE_SENTINEL
    from backend.llm_integration import LLM_CALL as resume, PARSEE_CALL as parsee_call

    template = workdir / "removal_template.docx"
    template.write_bytes(docx_bytes([
        "{{ name }}",
        "Software Engineer at Example Co",
        "* {{ bullet_1 }}",
        "* {{ own_extra }}",
        EXTRA_JOB,
        "* {{ robot_1 }}",
        "* {{ robot_2 }}",
        "Skills: {{ skills }}",
        "{{ closing }}",
    ]))
    texts = {"name": NAME, "bullet_1": BULLET_1, "own_extra": "Mentored two interns.",
             "robot_1": EXTRA_BULLET, "robot_2": "Calibrated robot sensors.",
             "skills": "Python, ROS", "closing": "Open to relocation."}

    def ph(key, kind="tailor"):
        return {"key": key, "type": kind, "selected_text": texts[key],
                "start_offset": 0, "end_offset": 1, "value": None}

    parsee_phs = {"name": ph("name", "sensitive"), **{k: ph(k) for k in
                  ("bullet_1", "own_extra", "robot_1", "robot_2", "skills", "closing")}}
    recruiter_phs = {"name": ph("name", "sensitive"), "bullet_1": ph("bullet_1")}
    seen = []

    def reply(model, prompt, schema, system=None, effort=None):
        body, _ = json.JSONDecoder().raw_decode(prompt.lstrip())
        assert NAME not in prompt + (system or "")
        seen.append(body)
        # Asks to remove everything it was given, and blanks one key.
        values = {k: REMOVE_SENTINEL for k in body["placeholders"]}
        values["closing"] = ""
        return {"placeholders": values, "changes_summary": "Removed what did not fit."}

    def build(first_pass, folder):
        job = parsee_mod.ParseeJob(
            template_path=template, parsee_phs=parsee_phs, recruiter_phs=recruiter_phs,
            first_pass=first_pass, recruiter_sensitive={"name": NAME},
            parsee_sensitive={"name": NAME}, posting=POSTING, target="", keywords=[],
            content_brief="", acc="", mod_deg=None, faux=False, model=resume.DEFAULT_MODEL,
        )
        with patch.object(parsee_call, "ask_json", reply):
            return job.finish(workdir / folder, {"timestamp": len(seen) + 10})

    # 1. The mirrored bullet keeps its entry alive, so own_extra may go. The
    #    robot entry has only Parsee-only bullets: both stay. Skills (not a
    #    bullet line) and the blanked closing line keep their text.
    entry = build({"bullet_1": "FIRSTPASS " + BULLET_1}, "removal_1")
    assert seen[-1]["removable"] == ["own_extra", "robot_1", "robot_2"], seen[-1]["removable"]
    assert entry["status"] == "ok", entry
    assert entry["removed_keys"] == ["own_extra"], entry["removed_keys"]
    fields = entry["fields"]
    assert fields["robot_1"] == EXTRA_BULLET and fields["robot_2"] == texts["robot_2"]
    assert fields["skills"] == "Python, ROS" and fields["closing"] == "Open to relocation."
    assert fields["bullet_1"] == "FIRSTPASS " + BULLET_1
    assert "robot_1" in entry["summary"] and "skills" in entry["summary"], entry["summary"]
    text = doc_text(entry["file_path"])
    assert "Mentored" not in text and REMOVE_SENTINEL not in text, text
    assert [line for line in text.splitlines() if line.startswith("* ")] == [
        "* FIRSTPASS " + BULLET_1, "* " + EXTRA_BULLET, "* " + texts["robot_2"]], text
    view = parsee_mod.result("sid", "oid", entry)
    removed = [d for d in view.diffs if d.key == "own_extra"]
    assert view.removed_keys == ["own_extra"] and "own_extra" not in view.written_keys
    assert removed and removed[0].change_type == "removed" and removed[0].new == ""

    # 2. The first pass removed the mirror: own_extra is now that entry's
    #    last bullet, so its removal is restored.
    entry = build({"bullet_1": REMOVE_SENTINEL}, "removal_2")
    assert entry["removed_keys"] == [], entry["removed_keys"]
    text = doc_text(entry["file_path"])
    assert BULLET_1 not in text and "* Mentored two interns." in text, text


def main():
    from backend.api import session_store
    workdir = Path(tempfile.mkdtemp(prefix="resumate-parsee-check-")).resolve()
    print(f"Isolated artifacts: {workdir}", flush=True)
    session_store.SESSIONS_DIR = workdir / "sessions"
    session_store.DOCUMENTS_DIR = workdir / "documents"
    from backend.api.main import app
    from backend.api import parsee as parsee_mod
    from backend.api.routers import tailor
    from backend.constants import REMOVE_SENTINEL
    from backend.llm_integration import LLM_CALL as resume, POSTING_CALL as posting, PARSEE_CALL as parsee_call
    from fastapi.testclient import TestClient

    llm = FakeLLM()
    with ExitStack() as stack:
        for module in (resume, posting, parsee_call):
            stack.enter_context(patch.object(module, "ask_json", llm))
        # Tailor: first render 2 pages, the page-fit pass fits, undoing its
        # edit overflows again (so the edit is kept).
        pages = iter((2, 1, 2))
        stack.enter_context(patch.object(tailor, "_check_pages",
                                         lambda *_: {"page_count": next(pages), "last_page_fill_pct": 0.5}))
        stack.enter_context(patch.object(tailor, "analyze_for", lambda *_: None))
        with TestClient(app) as client:
            # ── uploads ──────────────────────────────────────────────
            standard = checked(client.post("/api/upload", data={"name": "standard"},
                                           files={"file": ("r.docx", docx_bytes(RECRUITER))}))
            assert standard["session_type"] == "standard" and standard["parsee"] is None
            checked(client.post("/api/upload", data={"name": "bad"},
                                files={"file": ("r.docx", docx_bytes(RECRUITER)),
                                       "parsee_file": ("p.txt", b"plain text")}), 400)
            up = checked(client.post("/api/upload", data={"name": "parsee"},
                                     files={"file": ("recruiter.docx", docx_bytes(RECRUITER)),
                                            "parsee_file": ("parsee.docx", docx_bytes(PARSEE))}))
            sid = up["session_id"]
            assert up["session_type"] == "parsee" and up["auto_generate_cover_letter"] is False
            detail = checked(client.get(f"/api/sessions/{sid}"))
            assert detail["session_type"] == "parsee" and detail["auto_generate_cover_letter"] is False
            assert detail["parsee"]["original_filename"] == "parsee.docx"
            listed = {s["session_id"]: s["session_type"] for s in checked(client.get("/api/sessions"))}
            assert listed == {standard["session_id"]: "standard", sid: "parsee"}

            # ── placeholders ─────────────────────────────────────────
            raw = up["raw_text"]
            mark(client, sid, raw, NAME, key="name", sensitive=True)
            mark(client, sid, raw, EMAIL, key="email", sensitive=True)
            mark(client, sid, raw, SUMMARY, key="summary")
            mark(client, sid, raw, BULLET_1, key="bullet_1")
            mark(client, sid, raw, BULLET_2, key="bullet_2")
            praw = up["parsee"]["raw_text"]
            # No key given: matching text of the same type takes the Recruiter key.
            assert mark(client, sid, praw, NAME, sensitive=True, doc="parsee")["key"] == "name"
            assert mark(client, sid, praw, BULLET_1, doc="parsee")["key"] == "bullet_1"
            mark(client, sid, praw, EMAIL, key="email", sensitive=True, doc="parsee")
            mark(client, sid, praw, PHONE, key="phone", sensitive=True, doc="parsee")
            mark(client, sid, praw, BULLET_2, key="bullet_2", doc="parsee")
            mark(client, sid, praw, EXTRA_BULLET, key="extra_bullet", doc="parsee")

            # ── a type mismatch blocks Tailor ────────────────────────
            request = {"session_id": sid, "job_posting": POSTING, "acc": f"{NAME} built robot arms.",
                       "pages": 1, "faux": False}
            checked(client.patch(f"/api/placeholder/{sid}/bullet_2/type?new_type=sensitive&doc=parsee"))
            err = checked(client.post("/api/tailor", json=request), 400)
            assert "bullet_2" in err["detail"]
            checked(client.patch(f"/api/placeholder/{sid}/bullet_2/type?new_type=tailor&doc=parsee"))

            # ── tailor ───────────────────────────────────────────────
            first = wait_run(client, client.post("/api/tailor", json=request))
            assert first["retry_number"] == 1
            out = session_store.get_output(sid, first["output_id"])
            assert out["mod_fields"]["bullet_1"] == "PAGEFIT Python tools."
            p = first["parsee"]
            assert p["status"] == "ok", p
            assert sorted(p["mirrored_keys"]) == ["bullet_1", "bullet_2", "email", "name"]
            assert p["written_keys"] == ["extra_bullet"] and p["download_url"]
            text = doc_text(out["parsee"]["file_path"])
            assert "FIRSTPASS " + BULLET_1 in text and "PAGEFIT" not in text, text
            assert "PARSEEFILL " + EXTRA_BULLET in text
            assert NAME in text and EMAIL in text and PHONE in text and "Bachelor of Engineering" in text
            fill = next(c for c in llm.calls if c["stage"] == "parsee")
            assert list(fill["body"]["placeholders"]) == ["extra_bullet"]
            assert fill["effort"] == resume.EFFORT["parsee"]
            pr = fill["body"]["parser_resume"]
            assert "{{ extra_bullet }}" in pr and "[NAME]" in pr and "[PHONE]" in pr
            assert "FIRSTPASS " + BULLET_2 in pr
            assert fill["body"]["recruiter_only"] == {"summary": "FIRSTPASS " + SUMMARY}
            dl = client.get(p["download_url"])
            assert dl.status_code == 200 and dl.content[:2] == b"PK"

            # ── manual retry keeps the ParseeResume ──────────────────
            again = wait_run(client, client.post("/api/retry", json={
                "session_id": sid, "output_id": first["output_id"]}))
            assert session_store.get_output(sid, again["output_id"])["parsee"] == out["parsee"]
            assert again["parsee"]["status"] == "ok"

            # ── a failed follow-up keeps the RecruiterResume ─────────
            llm.fail_parsee = True
            failed = wait_run(client, client.post("/api/tailor", json={**request, "pages": None}))
            assert failed["parsee"]["status"] == "failed" and "provider down" in failed["parsee"]["error"]
            assert Path(session_store.get_output(sid, failed["output_id"])["file_path"]).exists()
            checked(client.get(f"/api/output/{sid}/{failed['output_id']}/parsee/download"), 404)
            llm.fail_parsee = False
            regen = wait_run(client, client.post("/api/parsee/regenerate", json={
                "session_id": sid, "output_id": failed["output_id"]}))
            assert regen["status"] == "ok" and regen["written_keys"] == ["extra_bullet"]
            stored = session_store.get_output(sid, failed["output_id"])["parsee"]
            assert stored["status"] == "ok" and "FIRSTPASS " + BULLET_1 in doc_text(stored["file_path"])
            checked(client.post("/api/parsee/regenerate", json={
                "session_id": standard["session_id"], "output_id": "x"}), 400)

            # ── standard sessions are unchanged ──────────────────────
            for text, key, sens in ((NAME, "name", True), (EMAIL, "email", True), (BULLET_1, "bullet_1", False)):
                mark(client, standard["session_id"], standard["raw_text"], text, key=key, sensitive=sens)
            plain = wait_run(client, client.post("/api/tailor", json={
                **request, "session_id": standard["session_id"], "pages": None}))
            assert plain["parsee"] is None

            # ── a first-pass removal is removed in the ParseeResume ──
            session = session_store.get_session(sid)
            template = Path(out["parsee"]["template_path"])
            job = parsee_mod.ParseeJob(
                template_path=template, parsee_phs=session["parsee"]["placeholders"],
                recruiter_phs=session["placeholders"],
                first_pass={"summary": SUMMARY, "bullet_1": BULLET_1, "bullet_2": REMOVE_SENTINEL},
                recruiter_sensitive={"name": NAME, "email": EMAIL},
                parsee_sensitive={"name": NAME, "email": EMAIL, "phone": PHONE},
                posting=POSTING, target="", keywords=[], content_brief="", acc="",
                mod_deg=None, faux=False, model=resume.DEFAULT_MODEL,
            )
            entry = job.finish(workdir / "removal", {"timestamp": 1})
            removed = doc_text(entry["file_path"])
            assert entry["status"] == "ok" and BULLET_2 not in removed and REMOVE_SENTINEL not in removed
            assert BULLET_1 in removed

            # ── auto-place mirrors ───────────────────────────────────
            checked(client.post("/api/parsee/auto-place", json={"session_id": standard["session_id"]}), 400)
            before = session_store.get_session(sid)["parsee"]
            assert len(before["placeholders"]) == 6
            placed = checked(client.post("/api/parsee/auto-place", json={"session_id": sid}))
            assert placed["removed"] == 6, placed
            assert placed["not_found"] == ["summary"], placed
            assert placed["placed"] == ["name", "email", "bullet_1", "bullet_2"], placed
            after = session_store.get_session(sid)["parsee"]
            phs = after["placeholders"]
            assert list(phs) == placed["placed"] and "phone" not in phs and "extra_bullet" not in phs
            assert phs["name"]["type"] == "sensitive" and phs["bullet_1"]["type"] == "tailor"
            for ph in phs.values():
                assert after["raw_text"][ph["start_offset"]:ph["end_offset"]] == ph["selected_text"]
            assert after["template_generated"] is False and after["detached_placeholders"] == []

    check_parsee_removals(workdir)

    # Approximate matching, directly: case, extra text and a reworded degree.
    from backend.api.parsee_autoplace import auto_place
    rec_raw = f"{NAME}\nB.Eng., Example University\n{BULLET_1}\nLed a team of four."
    rec = {}
    for key, text in (("name", NAME), ("edu", "B.Eng., Example University"),
                      ("bullet_1", BULLET_1), ("lead", "Led a team of four.")):
        i = rec_raw.index(text)
        rec[key] = {"key": key, "type": "tailor", "selected_text": text,
                    "start_offset": i, "end_offset": i + len(text)}
    par_raw = (f"{NAME.lower()}\n* Built Python automation tools for more reliable releases\n"
               "Education: Bachelor of Engineering, Example University")
    got, missing = auto_place(rec, par_raw)
    assert missing == ["lead"], missing
    assert got["name"]["selected_text"] == NAME.lower()
    assert got["bullet_1"]["selected_text"] == "Built Python automation tools for more reliable releases"
    assert got["edu"]["selected_text"] == "Bachelor of Engineering, Example University", got["edu"]

    stages = [c["stage"] for c in llm.calls]
    print(json.dumps({"status": "PASS", "artifacts": str(workdir), "calls": stages}, indent=2))


if __name__ == "__main__":
    main()
