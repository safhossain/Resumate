"""Synthetic LLM pipeline smoke check; default mode makes no network calls.

Run with the project venv: python scripts/pipeline_smoke.py [--live]
--live makes a bounded real-provider run (DeepSeek V4.1 Flash for every call by default;
agents may call DeepSeek only, see AGENTS.md).
All documents are invented and every session lives in a new temporary folder.
No personal sessions, templates, or voice guide are read. Artifacts are retained
under the printed temporary path for inspection; credentials are never printed.
"""
from __future__ import annotations

import argparse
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

PRIVATE_NAME = "PRIVATE_CANDIDATE_ALPHA"
PRIVATE_EMAIL = "private.synthetic@example.invalid"
ACC_CANARY = "ACC_ONLY_CANARY"
POSTING_CANARY = "POSTING_ONLY_CANARY"
RESUME_ONLY = "RESUME_INSTRUCTION_ONLY_CANARY"
CL_ONLY = "LETTER_INSTRUCTION_ONLY_CANARY"
UPDATED_NAME = "PRIVATE_CANDIDATE_BETA"
POSTING = (
    "Example Robotics seeks a Software Engineer. " + POSTING_CANARY + "\n"
    + ("Build Python automation tools, validate reliable releases, and communicate clearly with teammates. " * 14)
    + "\nBenefits: free snacks and generous vacation. Salary: $100,000. Equal opportunity employer."
)


def document_bytes(*, cover_letter: bool = False) -> bytes:
    """Small DOCX fixture, including a variable-length requirement table."""
    from docx import Document
    doc = Document()
    doc.add_paragraph(PRIVATE_NAME)
    if cover_letter:
        doc.add_paragraph("Dear Hiring Team,")
        doc.add_paragraph("I build reliable software and enjoy collaborating with engineers.")
        table = doc.add_table(rows=3, cols=2)
        table.cell(0, 0).text = "Requirement"
        table.cell(0, 1).text = "Evidence"
        for ri in (1, 2):
            table.cell(ri, 0).text = f"Requirement original {ri}"
            table.cell(ri, 1).text = f"Evidence original {ri}"
        doc.add_paragraph("Thank you for considering my application.")
    else:
        doc.add_paragraph(PRIVATE_EMAIL)
        doc.add_paragraph("Software Engineer")
        doc.add_paragraph("Practical engineer focused on reliable delivery.")
        doc.add_paragraph("Built Python automation tools for reliable releases.")
        doc.sections[0].header.paragraphs[0].text = "HIDDEN_HEADER_CANARY"
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def checked(response, expected: int = 200):
    assert response.status_code == expected, (response.status_code, response.text)
    return response.json()


def mark(client, sid: str, raw: str, key: str, text: str, *, sensitive=False, doc="resume"):
    start = raw.index(text)
    return checked(client.post("/api/placeholder", json={
        "session_id": sid, "key": key, "type": "sensitive" if sensitive else "tailor",
        "selected_text": text, "start_offset": start, "end_offset": start + len(text), "doc": doc,
    }))


def seed_session(client) -> str:
    uploaded = checked(client.post("/api/upload", files={"file": ("synthetic-resume.docx", document_bytes())}))
    sid, raw = uploaded["session_id"], uploaded["raw_text"]
    for key, text, sensitive in (
        ("name", PRIVATE_NAME, True), ("email", PRIVATE_EMAIL, True),
        ("job_role", "Software Engineer", False),
        ("summary", "Practical engineer focused on reliable delivery.", False),
        ("bullet", "Built Python automation tools for reliable releases.", False),
    ):
        mark(client, sid, raw, key, text, sensitive=sensitive)
    return sid


def seed_cover_letter(client, sid: str):
    uploaded = checked(client.post("/api/cover-letter/upload", data={"session_id": sid},
        files={"file": ("synthetic-letter.docx", document_bytes(cover_letter=True))}))
    raw = uploaded["cover_letter"]["raw_text"]
    mark(client, sid, raw, "name", PRIVATE_NAME, sensitive=True, doc="cover_letter")
    mark(client, sid, raw, "body", "I build reliable software and enjoy collaborating with engineers.", doc="cover_letter")
    for ri in (1, 2):
        for prefix in ("Requirement", "Evidence"):
            mark(client, sid, raw, f"{prefix.lower()}_{ri}", f"{prefix} original {ri}", doc="cover_letter")


def wait_run(client, start, *, timeout=300):
    rid = checked(start, 202)["run_id"]
    deadline = time.monotonic() + timeout
    last_stage = None
    while time.monotonic() < deadline:
        status = checked(client.get(f"/api/runs/{rid}"))
        if status["stage"] != last_stage:
            print(f"Stage: {status['stage']}", flush=True)
            last_stage = status["stage"]
        if status["status"] in ("failed", "cancelled"):
            raise AssertionError(f"Run {status['status']}: {status['error_code']}: {status['error']}")
        if status["status"] == "succeeded" and status["settled"]:
            return status["result"]
        time.sleep(0.05 if timeout < 60 else 0.25)
    checked(client.post(f"/api/runs/{rid}/cancel"))
    raise AssertionError("Synthetic run timed out and was cancelled")


class RecordingTransport:
    """Gateway-boundary recorder/assertions, optionally delegates to real SDKs."""
    def __init__(self, *, live=False, delay=0):
        self.live, self.delay, self.calls = live, delay, []

    def __call__(self, model, prompt, schema, system=None, effort=None):
        from backend.llm_integration import LLM_CALL as resume, COVER_LETTER_CALL as cl, POSTING_CALL as posting
        from backend.llm_integration.AI_API.api_scripts.api_gateway import ask_json
        both = prompt + "\n" + (system or "")
        for secret in (PRIVATE_NAME, PRIVATE_EMAIL, UPDATED_NAME, "HIDDEN_HEADER_CANARY"):
            assert secret not in both, f"Sensitive canary escaped in provider payload: {secret}"
        if system == posting.DECLUTTER_SYSTEM:
            stage, body = "declutter", None
        else:
            body, _ = json.JSONDecoder().raw_decode(prompt.lstrip())
            if "key_words_identified" in schema.get("properties", {}):
                stage = "tailor"
            elif (system or "").startswith(resume.KEYWORD_REPAIR_SYSTEM):
                stage = "keyword_repair"
            elif (system or "").startswith(resume.RETRY_SYSTEM):
                stage = "retry"
            elif (system or "").startswith(cl.CL_RETRY_SYSTEM):
                stage = "cl_retry"
            elif (system or "").startswith(cl.CL_REPAIR_SYSTEM):
                stage = "cl_repair"
            else:
                stage = "cover_letter"
        if stage in ("retry", "cl_retry", "keyword_repair"):
            assert ACC_CANARY not in both and POSTING_CANARY not in both
            assert "acc" not in body and "job_posting" not in body
        if stage in ("cover_letter", "cl_retry", "cl_repair"):
            assert RESUME_ONLY not in both, "Resume-only instructions reached the letter"
        if stage == "retry":
            enum = schema["properties"]["edits"]["items"]["properties"]["key"].get("enum", [])
            assert "job_role" not in enum
        self.calls.append({"stage": stage, "model": model, "effort": effort})
        print(f"Provider {'LIVE' if self.live else 'fake'}: {stage}, {model}, effort={effort}", flush=True)
        if self.delay:
            time.sleep(self.delay)
        if self.live:
            assert len(self.calls) <= 8, "Live call limit reached"
            return ask_json(model, prompt, schema, system=system, effort=effort)
        if stage == "declutter":
            return {"company": "Example Robotics", "role": "Software Engineer", "posting": POSTING.split("\nBenefits:")[0]}
        if stage == "tailor":
            return {"placeholders": dict(body["placeholders"]), "key_words_identified": ["Python"],
                    "changes_summary": "Emphasised reliable engineering and automated releases."}
        if stage == "retry":
            return {"edits": [{"key": "bullet", "value": "Built automated release tools."},
                              {"key": "job_role", "value": "FORBIDDEN LOCKED EDIT"}], "changes_summary": "Shortened the release tooling bullet."}
        if stage == "keyword_repair":
            return {"edits": [{"key": "bullet", "value": "Built Python release tools."}], "changes_summary": "Restored Python."}
        if stage == "cover_letter":
            result = {"placeholders": {k: "I supported 20 engineers with reliable release tooling." for k in body["placeholders"]},
                      "changes_summary": "Connected reliable software delivery to the role."}
            if "tables" in schema["properties"]:
                result["tables"] = {tid: [{"col_1": "Python", "col_2": "Built release tools"},
                                           {"col_1": "Testing", "col_2": "Validated releases"},
                                           {"col_1": "Collaboration", "col_2": "Shared clear notes"}]
                                    for tid in schema["properties"]["tables"]["properties"]}
            if "actions" in schema["properties"]:
                result["actions"] = []
            return result
        if stage == "cl_repair":
            return {"edits": [{"key": k, "value": "I built reliable release tools with teammates."} for k in body["flagged"]],
                    "changes_summary": "Removed headcount framing."}
        if stage == "cl_retry":
            rows_to_keep = 2 if sum(c["stage"] == "cl_retry" for c in self.calls) == 1 else 1
            return {"edits": [], "tables": {tid: [{f"col_{i + 1}": cell for i, cell in enumerate(row)} for row in value["rows"][:rows_to_keep]]
                                             for tid, value in body["tables"].items()},
                    "changes_summary": "Shortened the requirement table."}
        raise AssertionError(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make at most eight real provider calls with synthetic inputs")
    parser.add_argument("--model", default="deepseek/v4.1-flash", help="Resume model key")
    parser.add_argument("--retry-model", default="deepseek/v4.1-flash", help="Resume retry and declutter model key")
    parser.add_argument("--cl-model", default="deepseek/v4.1-flash", help="Letter and letter retry model key")
    args = parser.parse_args()
    from backend.api import session_store
    workdir = Path(tempfile.mkdtemp(prefix="resumate-pipeline-check-")).resolve()
    print(f"Isolated synthetic artifacts: {workdir}", flush=True)
    session_store.SESSIONS_DIR = workdir / "sessions"
    session_store.DOCUMENTS_DIR = workdir / "documents"
    from backend.api.main import app
    from backend.api.routers import tailor, cover_letter
    from backend.llm_integration import LLM_CALL as resume, COVER_LETTER_CALL as cl, POSTING_CALL as posting
    from fastapi.testclient import TestClient
    from docx import Document
    transport = RecordingTransport(live=args.live)
    generic_voice = cl.DEFAULT_VOICE_GUIDE_PATH.read_text(encoding="utf-8")
    guide = generic_voice if args.live else generic_voice + "\nCandidate: " + PRIVATE_NAME
    with ExitStack() as stack:
        for module in (resume, cl, posting):
            stack.enter_context(patch.object(module, "ask_json", transport))
        stack.enter_context(patch.object(cover_letter, "load_voice_guide", lambda: (guide, "default")))
        if not args.live:
            # Tailor: initial render 2 pages, page-fit pass fits (1), undoing the
            # edit overflows again (2) so it is kept, key-word repair fits (1).
            # The manual retry then starts from a fitting output; the cached
            # re-tailor at the end fits at once (1).
            page_counts = iter((2, 1, 2, 1, 1))
            stack.enter_context(patch.object(tailor, "_check_pages", lambda *_: {"page_count": next(page_counts), "last_page_fill_pct": 0.6}))
            stack.enter_context(patch.object(tailor, "analyze_for", lambda *_: None))
            cl_counts = iter((2, 2, 1))
            stack.enter_context(patch.object(cover_letter, "page_info_for", lambda *_: {"page_count": next(cl_counts), "last_page_fill_pct": 0.6}))
            stack.enter_context(patch.object(cover_letter, "analyze_for", lambda *_: None))
        with TestClient(app) as client:
            sid = seed_session(client)
            assert checked(client.get(f"/api/sessions/{sid}"))["auto_generate_cover_letter"] is True
            checked(client.patch(
                f"/api/sessions/{sid}/auto-generate-cover-letter",
                json={"auto_generate_cover_letter": False},
            ))
            prefs = {"resume": args.model or resume.DEFAULT_MODEL, "resume_retry": args.retry_model,
                     "cl": args.cl_model, "cl_retry": args.cl_model}
            checked(client.patch(f"/api/sessions/{sid}/model-prefs", json={"model_prefs": prefs}))
            checked(client.patch(f"/api/sessions/{sid}/cl-instructions", json={"cl_instructions": CL_ONLY}))
            checked(client.patch(f"/api/placeholder/{sid}/name/value", json={"value": UPDATED_NAME}))
            detail = checked(client.get(f"/api/sessions/{sid}"))
            assert detail["model_prefs"] == prefs and detail["cl_instructions"] == CL_ONLY
            assert detail["auto_generate_cover_letter"] is False
            assert detail["placeholders"]["name"]["value"] == UPDATED_NAME
            request = {"session_id": sid, "job_posting": POSTING, "acc": f"{ACC_CANARY}: {UPDATED_NAME} built release automation.",
                       "model": prefs["resume"], "retry_model": prefs["resume_retry"], "pages": 1,
                       "additional_instructions": RESUME_ONLY + ": Retain the technical evidence.", "faux": False}
            initial = wait_run(client, client.post("/api/tailor", json=request))
            assert initial["declutter_status"] == "decluttered" and not initial["render_error"]
            if not args.live:
                assert initial["retry_number"] == 1 and not initial["keywords_missing"]
            calls_before_manual = len(transport.calls)
            manual = wait_run(client, client.post("/api/retry", json={"session_id": sid, "output_id": initial["output_id"], "retry_model": prefs["resume_retry"]}))
            record = session_store.get_output(sid, manual["output_id"])
            assert record["mod_fields"]["job_role"] == session_store.get_output(sid, initial["output_id"])["mod_fields"]["job_role"]
            rendered = Document(record["file_path"])
            assert UPDATED_NAME in "\n".join(p.text for p in rendered.paragraphs)
            if not args.live:
                assert session_store.get_output(sid, initial["output_id"])["mod_fields"]["bullet"] == "Built Python release tools."
                assert len(transport.calls) == calls_before_manual, "A fitting output needs no page-fit call"
                assert manual["page_info"]["within_target"] and not manual["keywords_missing"]
                assert record["mod_fields"]["bullet"] == "Built Python release tools."
            seed_cover_letter(client, sid)
            letter = wait_run(client, client.post("/api/cover-letter/generate", json={"session_id": sid,
                "output_id": manual["output_id"], "model": prefs["cl"], "retry_model": prefs["cl_retry"],
                "pages": 1, "cl_instructions": CL_ONLY + ": Keep the letter concise and concrete."}))
            cl_record = session_store.get_session(sid)["cover_letter"]["outputs"][-1]
            cl_doc = Document(cl_record["file_path"])
            assert cl_doc.tables, "Requirement table should remain"
            if not args.live:
                assert letter["retry_count"] == 2 and len(cl_doc.tables[0].rows) == 2
                assert letter["checks"] and "20 engineers" not in "\n".join(p.text for p in cl_doc.paragraphs)
                row_counts = sorted(len(Document(path).tables[0].rows)
                    for path in Path(cl_record["run_dir"]).glob("*.docx") if path.name != "cl_template.docx")
                assert row_counts == [2, 3, 4], "Expected initial table expansion then two reductions"
                with patch.object(resume, "ask_json", return_value={"edits": [{"key": "bullet", "value": "Python " * 10}], "changes_summary": "Too long"}):
                    repair = resume.KEYWORD_REPAIR(placeholders={"bullet": "Built release tools."},
                        missing_keywords=["Python"], previous_mentions={"bullet": "Built Python release tools."})
                    assert repair["placeholders"]["bullet"] == "Built release tools." and not repair["edits"]
                before = sum(c["stage"] == "declutter" for c in transport.calls)
                again = wait_run(client, client.post("/api/tailor", json=request))
                assert again["declutter_status"] == "cached"
                assert sum(c["stage"] == "declutter" for c in transport.calls) == before
            summary = {"mode": "live" if args.live else "offline", "status": "PASS", "artifacts": str(workdir),
                       "calls": transport.calls, "resume_pages": manual["page_info"], "letter_pages": letter["page_info"],
                       "letter_table_rows": len(cl_doc.tables[0].rows), "letter_checks": letter["checks"]}
            (workdir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
