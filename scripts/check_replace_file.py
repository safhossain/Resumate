"""Offline API checks for "replace file, keep placeholders".

Run with the project venv: python scripts/check_replace_file.py
Sessions are created in a temporary directory from synthetic documents; the
real backend/sessions/ folder is never read or written. No LLM calls.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import runs, session_store
from backend.api.routers import cover_letter, placeholders, replace_file, sessions, tailor, upload

RESUME = (
    "Jane Example\n"
    "jane@example.com | 555-0100\n"
    "Built a data pipeline in Python that cut report time by half\n"
    "Led a team of four engineers on the billing rewrite\n"
    "Skills: Python, SQL, Airflow\n"
)
EDITED = (
    "Jane Example\n"
    "jane@example.com | 555-0199\n"                                   # phone changed
    "Built a data pipeline in Python that cut report time by 60%\n"   # edit inside a placeholder
    "Owned vendor negotiations for cloud contracts\n"                 # bullet rewritten
    "Skills: Python, SQL, Airflow, dbt\n"                             # edit outside
)


def docx_bytes(lines: list[str]) -> bytes:
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


class ReplaceFileChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resumate-replace-check-")
        self.addCleanup(self.temp.cleanup)
        real, real_docs = session_store.SESSIONS_DIR, session_store.DOCUMENTS_DIR
        session_store.SESSIONS_DIR = Path(self.temp.name) / "sessions"
        session_store.DOCUMENTS_DIR = Path(self.temp.name) / "documents"
        self.addCleanup(setattr, session_store, "SESSIONS_DIR", real)
        self.addCleanup(setattr, session_store, "DOCUMENTS_DIR", real_docs)
        app = FastAPI()
        for module in (upload, placeholders, sessions, tailor, cover_letter, replace_file):
            app.include_router(module.router, prefix="/api")
        self.client = TestClient(app)

    # helpers ------------------------------------------------------------
    def ok(self, res, code=200):
        self.assertEqual(res.status_code, code, res.text)
        return res.json()

    def upload_txt(self, text=RESUME, name="Jane"):
        return self.ok(self.client.post("/api/upload", data={"name": name},
                                        files={"file": ("resume.txt", text.encode(), "text/plain")}))

    def mark(self, sid, raw, key, text, ptype="tailor", doc="resume"):
        start = raw.index(text)
        return self.ok(self.client.post("/api/placeholder", json={
            "session_id": sid, "key": key, "type": ptype, "selected_text": text,
            "start_offset": start, "end_offset": start + len(text), "doc": doc,
        }))

    def replace(self, sid, content: bytes, filename="resume.txt", doc="resume", code=200):
        res = self.client.post(f"/api/sessions/{sid}/replace-file", params={"doc": doc},
                               files={"file": (filename, content, "application/octet-stream")})
        self.assertEqual(res.status_code, code, res.text)
        return res.json()

    def detail(self, sid):
        return self.ok(self.client.get(f"/api/sessions/{sid}"))

    def seeded(self):
        up = self.upload_txt()
        sid, raw = up["session_id"], up["raw_text"]
        self.mark(sid, raw, "name", "Jane Example", "sensitive")
        self.mark(sid, raw, "phone", "555-0100", "sensitive")
        self.mark(sid, raw, "b1", "Built a data pipeline in Python that cut report time by half")
        self.mark(sid, raw, "b2", "Led a team of four engineers on the billing rewrite")
        self.mark(sid, raw, "skills", "Python, SQL, Airflow")
        return sid

    def assert_offsets_valid(self, view):
        for ph in view["placeholders"].values():
            self.assertEqual(view["raw_text"][ph["start_offset"]:ph["end_offset"]], ph["selected_text"])

    # checks -------------------------------------------------------------
    def test_replace_carries_and_reports(self):
        sid = self.seeded()
        report = self.replace(sid, EDITED.encode())
        self.assertEqual(report["revision"], 2)
        self.assertEqual(report["counts"], {"exact": 2, "edited": 2, "relocated": 0, "detached": 1})
        statuses = {i["key"]: i["status"] for i in report["items"]}
        self.assertEqual(statuses, {"name": "exact", "phone": "edited", "b1": "edited",
                                    "b2": "detached", "skills": "exact"})
        d = self.detail(sid)
        self.assert_offsets_valid(d)
        self.assertEqual(list(d["placeholders"]), ["name", "phone", "b1", "skills"])
        self.assertEqual(d["placeholders"]["phone"]["selected_text"], "555-0199")
        self.assertEqual([(x["key"], x["after"]) for x in d["detached_placeholders"]], [("b2", "b1")])
        self.assertEqual(d["revision"], 2)
        self.assertEqual(d["last_replace"]["counts"]["detached"], 1)
        archive = session_store.revision_dir(sid, "resume", 1)
        self.assertEqual((archive / "original.txt").read_text(encoding="utf-8"), RESUME)
        self.assertTrue((archive / "state.json").exists())
        sdir = session_store.SESSIONS_DIR / sid
        self.assertEqual((sdir / "original.txt").read_text(encoding="utf-8"), EDITED)
        self.assertFalse((sdir / "revisions" / "resume" / "incoming.txt").exists())

    def test_detached_sensitive_blocks_runs_until_resolved(self):
        up = self.upload_txt()
        sid, raw = up["session_id"], up["raw_text"]
        self.mark(sid, raw, "phone", "555-0100", "sensitive")
        self.mark(sid, raw, "skills", "Python, SQL, Airflow")
        # The phone line is rewritten so its placeholder detaches.
        self.replace(sid, RESUME.replace("jane@example.com | 555-0100", "Contact via portfolio").encode())
        self.assertEqual([x["key"] for x in self.detail(sid)["detached_placeholders"]], ["phone"])
        for path, body in (("/api/tailor", {"session_id": sid, "job_posting": "x", "acc": ""}),
                           ("/api/generate-template", {"session_id": sid})):
            res = self.client.post(path, json=body)
            self.assertEqual(res.status_code, 400, res.text)
            self.assertIn("phone", res.json()["detail"])
        # Its key stays reserved while detached.
        new_raw = self.detail(sid)["raw_text"]
        start = new_raw.index("portfolio")
        res = self.client.post("/api/placeholder", json={
            "session_id": sid, "key": "phone", "type": "tailor", "selected_text": "portfolio",
            "start_offset": start, "end_offset": start + 9})
        self.assertEqual(res.status_code, 409, res.text)
        # Re-attach: back in its old place (first), value follows (it was an unedited copy).
        ph = self.ok(self.client.post(f"/api/placeholder/{sid}/phone/reattach", json={
            "selected_text": "portfolio", "start_offset": start, "end_offset": start + 9}))
        self.assertEqual((ph["key"], ph["type"]), ("phone", "sensitive"))
        d = self.detail(sid)
        self.assertEqual(list(d["placeholders"]), ["phone", "skills"])
        self.assertEqual(d["detached_placeholders"], [])
        self.assert_offsets_valid(d)
        self.ok(self.client.post("/api/generate-template", json={"session_id": sid}))

    def test_reattach_validation_and_discard(self):
        sid = self.seeded()
        self.replace(sid, EDITED.encode())
        raw = self.detail(sid)["raw_text"]
        start = raw.index("Python, SQL")  # overlaps 'skills'
        res = self.client.post(f"/api/placeholder/{sid}/b2/reattach", json={
            "selected_text": "Python, SQL", "start_offset": start, "end_offset": start + 11})
        self.assertEqual(res.status_code, 409, res.text)
        res = self.client.post(f"/api/placeholder/{sid}/b2/reattach", json={
            "selected_text": "wrong", "start_offset": 0, "end_offset": 5})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertEqual(self.client.post(f"/api/placeholder/{sid}/nope/reattach", json={
            "selected_text": "Jane", "start_offset": 0, "end_offset": 4}).status_code, 404)
        self.ok(self.client.delete(f"/api/placeholder/{sid}/b2/detached"))
        self.assertEqual(self.detail(sid)["detached_placeholders"], [])
        self.assertEqual(self.client.delete(f"/api/placeholder/{sid}/b2/detached").status_code, 404)

    def test_undo_restores_previous_version(self):
        sid = self.seeded()
        before = self.detail(sid)
        self.replace(sid, EDITED.encode())
        self.assertEqual(self.ok(self.client.post(f"/api/sessions/{sid}/replace-file/undo")),
                         {"ok": True, "revision": 1})
        after = self.detail(sid)
        for key in ("raw_text", "placeholders", "rendered_html", "original_filename"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["detached_placeholders"], [])
        self.assertIsNone(after["last_replace"])
        self.assertEqual((session_store.SESSIONS_DIR / sid / "original.txt").read_text(encoding="utf-8"), RESUME)
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/replace-file/undo").status_code, 400)
        # Replace again after an undo works and numbers the version 2 again.
        self.assertEqual(self.replace(sid, EDITED.encode())["revision"], 2)

    def test_rejections(self):
        sid = self.seeded()
        self.replace(sid, docx_bytes(["x"]), filename="resume.docx", code=400)  # format change
        self.replace(sid, EDITED.encode(), doc="cover_letter", code=404)       # no letter
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/replace-file/undo").status_code, 400)
        self.assertEqual(self.detail(sid)["revision"], 1)
        self.replace(sid, EDITED.encode())
        with patch.object(runs, "active_kind", lambda _sid: "tailor"):  # a run is going
            self.replace(sid, RESUME.encode(), code=409)
            self.assertEqual(self.client.post(f"/api/sessions/{sid}/replace-file/undo").status_code, 409)
        self.assertEqual(self.detail(sid)["revision"], 2)

    def test_dismiss_report(self):
        sid = self.seeded()
        self.replace(sid, EDITED.encode())
        self.ok(self.client.delete(f"/api/sessions/{sid}/replace-file/report"))
        self.assertIsNone(self.detail(sid)["last_replace"])

    def test_legacy_outputs_are_frozen(self):
        sid = self.seeded()
        with session_store.session_lock(sid):
            data = session_store.get_session(sid)
            data["outputs"] = [
                {"output_id": "legacy01", "mod_fields": {}},  # made before runs existed
                {"output_id": "run00001", "template_path": "elsewhere/template.txt.j2",
                 "placeholders_snapshot": {"kept": True}},
            ]
            session_store._save(sid, data)
        pre = self.detail(sid)["placeholders"]
        report = self.replace(sid, EDITED.encode())
        self.assertEqual((report["frozen_outputs"], report["freeze_failed"]), (1, 0))
        outs = {o["output_id"]: o for o in session_store.get_session(sid)["outputs"]}
        frozen = Path(outs["legacy01"]["template_path"])
        self.assertTrue(frozen.exists())
        self.assertIn("{{ b1 }}", frozen.read_text(encoding="utf-8"))
        self.assertEqual(outs["legacy01"]["placeholders_snapshot"], pre)
        self.assertEqual(outs["run00001"]["template_path"], "elsewhere/template.txt.j2")

    def test_tex_resume(self):
        tex = ("\\documentclass{article}\n\\begin{document}\n"
               "\\textbf{Jane Example}\n\n"
               "Built a data pipeline in Python that cut report time by half\n"
               "\\end{document}\n")
        up = self.ok(self.client.post("/api/upload", data={"name": "TeX"},
                                      files={"file": ("resume.tex", tex.encode(), "text/plain")}))
        sid = up["session_id"]
        self.mark(sid, up["raw_text"], "b1", "Built a data pipeline in Python that cut report time by half")
        report = self.replace(sid, tex.replace("by half", "by 60%").encode(), filename="resume.tex")
        self.assertEqual(report["counts"]["edited"], 1)
        d = self.detail(sid)
        self.assert_offsets_valid(d)
        # The preview PDF is rebuilt like on upload (None only when pdflatex is missing or fails).
        if up["tex_pdf_url"]:
            self.assertEqual(d["tex_pdf_url"], up["tex_pdf_url"])

    def test_cover_letter_docx(self):
        up = self.upload_txt()
        sid = up["session_id"]
        lines = ["Dear Hiring Team,", "I am excited to apply for the Data Engineer role.",
                 "My pipeline work cut report time by half.", "Sincerely, Jane Example"]
        cl = self.ok(self.client.post("/api/cover-letter/upload", data={"session_id": sid},
                                      files={"file": ("letter.docx", docx_bytes(lines))}))["cover_letter"]
        self.mark(sid, cl["raw_text"], "role_line", "I am excited to apply for the Data Engineer role.", doc="cover_letter")
        self.mark(sid, cl["raw_text"], "closing_name", "Jane Example", "sensitive", doc="cover_letter")
        edited = ["Dear Hiring Team,", "Thank you for reading.",
                  "I am excited to apply for the Data Engineer role.",
                  "My pipeline work cut report time by half.", "Sincerely, Jane Example"]
        report = self.replace(sid, docx_bytes(edited), filename="letter v2.docx", doc="cover_letter")
        self.assertEqual(report["counts"]["exact"], 2)
        letter = self.detail(sid)["cover_letter"]
        self.assertEqual(letter["revision"], 2)
        self.assertEqual(letter["original_filename"], "letter v2.docx")
        self.assert_offsets_valid(letter)
        self.ok(self.client.post(f"/api/sessions/{sid}/replace-file/undo", params={"doc": "cover_letter"}))
        self.assertEqual(self.detail(sid)["cover_letter"]["raw_text"], cl["raw_text"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
