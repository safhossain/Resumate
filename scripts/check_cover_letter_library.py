"""Offline API checks for the cover-letter library (saved, shareable letters).

Run with the project venv: python scripts/check_cover_letter_library.py
Sessions and documents live in a temporary directory; the real
backend/sessions/ and backend/documents/ folders are never touched.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import runs, session_store
from backend.api.routers import cover_letter, documents, placeholders, replace_file, sessions, upload

LETTER = (
    "Dear Hiring Team,\n"
    "I am excited to apply for the Data Engineer role.\n"
    "My pipeline work cut report time by half.\n"
    "Sincerely, Jane Example\n"
)


class LibraryChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resumate-library-check-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        real = (session_store.SESSIONS_DIR, session_store.DOCUMENTS_DIR)
        session_store.SESSIONS_DIR, session_store.DOCUMENTS_DIR = root / "sessions", root / "documents"
        self.addCleanup(setattr, session_store, "SESSIONS_DIR", real[0])
        self.addCleanup(setattr, session_store, "DOCUMENTS_DIR", real[1])
        app = FastAPI()
        for module in (upload, placeholders, sessions, cover_letter, documents, replace_file):
            app.include_router(module.router, prefix="/api")
        self.client = TestClient(app)

    # helpers ------------------------------------------------------------
    def ok(self, res, code=200):
        self.assertEqual(res.status_code, code, res.text)
        return res.json()

    def session(self, name):
        return self.ok(self.client.post("/api/upload", data={"name": name},
                                        files={"file": ("r.txt", b"Jane Example\nResume line\n", "text/plain")}))["session_id"]

    def upload_letter(self, sid, filename="letter.txt", text=LETTER, name=None):
        data = {"session_id": sid, **({"name": name} if name else {})}
        return self.client.post("/api/cover-letter/upload", data=data,
                                files={"file": (filename, text.encode(), "text/plain")})

    def link(self, sid, doc_id):
        return self.client.post(f"/api/sessions/{sid}/cover-letter/link", json={"document_id": doc_id})

    def letter(self, sid):
        return self.ok(self.client.get(f"/api/sessions/{sid}"))["cover_letter"]

    def library(self):
        return self.ok(self.client.get("/api/documents"))

    def raw_session(self, sid):
        return json.loads((session_store.SESSIONS_DIR / sid / "session.json").read_text(encoding="utf-8"))

    def mark(self, sid, key, text, ptype="tailor"):
        raw = self.letter(sid)["raw_text"]
        start = raw.index(text)
        return self.ok(self.client.post("/api/placeholder", json={
            "session_id": sid, "key": key, "type": ptype, "selected_text": text,
            "start_offset": start, "end_offset": start + len(text), "doc": "cover_letter"}))

    def add_fake_output(self, sid):
        """A generated letter with its own run folder (as a CL run leaves)."""
        run_dir = session_store.SESSIONS_DIR / sid / "runs" / "fake01"
        run_dir.mkdir(parents=True)
        (run_dir / "letter.txt").write_text("generated", encoding="utf-8")
        session_store.add_cl_output(sid, {"output_id": "out01", "run_dir": str(run_dir)})
        return run_dir

    # checks -------------------------------------------------------------
    def test_upload_saves_to_library_and_links(self):
        sid = self.session("A")
        cl = self.ok(self.upload_letter(sid))["cover_letter"]
        doc_id = cl["document_id"]
        self.assertEqual((cl["document_name"], cl["shared_session_count"]), ("letter", 0))
        self.assertTrue((session_store.document_dir(doc_id) / "cl_original.txt").exists())
        # session.json keeps only the link and this session's letters.
        self.assertEqual(set(self.raw_session(sid)["cover_letter"]), {"document_id", "outputs", "stale"})
        self.assertFalse(list((session_store.SESSIONS_DIR / sid).glob("cl_original.*")))
        lib = self.library()
        self.assertEqual([(d["name"], d["placeholder_count"], [s["name"] for s in d["sessions"]]) for d in lib],
                         [("letter", 0, ["A"])])

    def test_shared_letter_edits_show_everywhere(self):
        a, b = self.session("A"), self.session("B")
        doc_id = self.ok(self.upload_letter(a))["cover_letter"]["document_id"]
        self.ok(self.link(b, doc_id))
        self.assertEqual(self.letter(a)["shared_session_count"], 1)
        self.assertEqual(self.letter(b)["shared_session_count"], 1)
        self.mark(b, "role_line", "I am excited to apply for the Data Engineer role.")
        self.mark(a, "closing", "Jane Example", "sensitive")
        self.ok(self.client.patch(f"/api/placeholder/{b}/closing/value", params={"doc": "cover_letter"},
                                  json={"value": "J. Example"}))
        for sid in (a, b):
            phs = self.letter(sid)["placeholders"]
            self.assertEqual(list(phs), ["role_line", "closing"])
            self.assertEqual(phs["closing"]["value"], "J. Example")
        self.assertEqual(self.library()[0]["placeholder_count"], 2)

    def test_generated_letters_stay_per_session(self):
        a, b = self.session("A"), self.session("B")
        doc_id = self.ok(self.upload_letter(a))["cover_letter"]["document_id"]
        self.ok(self.link(b, doc_id))
        run_dir = self.add_fake_output(a)
        self.assertEqual(len(self.letter(a)["outputs"]), 1)
        self.assertEqual(self.letter(b)["outputs"], [])
        # Removing the letter from A deletes A's generated letters, not the document.
        self.ok(self.client.delete(f"/api/cover-letter/{a}"))
        self.assertIsNone(self.ok(self.client.get(f"/api/sessions/{a}"))["cover_letter"])
        self.assertFalse(run_dir.exists())
        self.assertEqual(self.letter(b)["document_id"], doc_id)
        self.assertTrue(session_store.document_dir(doc_id).exists())

    def test_linking_another_letter_clears_this_sessions_letters(self):
        a = self.session("A")
        first = self.ok(self.upload_letter(a))["cover_letter"]["document_id"]
        run_dir = self.add_fake_output(a)
        second = self.ok(self.upload_letter(a, "other.txt", LETTER.replace("Data Engineer", "Analyst")))["cover_letter"]
        self.assertNotEqual(second["document_id"], first)
        self.assertEqual(second["outputs"], [])
        self.assertFalse(run_dir.exists())
        self.assertEqual(sorted(d["name"] for d in self.library()), ["letter", "other"])
        self.ok(self.link(a, first))
        self.assertEqual(self.letter(a)["document_name"], "letter")

    def test_names_rename_and_delete(self):
        a = self.session("A")
        self.ok(self.upload_letter(a))
        second = self.ok(self.upload_letter(a))["cover_letter"]
        self.assertEqual(second["document_name"], "letter (2)")       # auto-numbered
        self.assertEqual(self.upload_letter(a, name=" LETTER ").status_code, 409)  # explicit, taken
        first_id = next(d["document_id"] for d in self.library() if d["name"] == "letter")
        res = self.client.patch(f"/api/documents/{first_id}/name", json={"name": "letter (2)"})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(self.client.patch(f"/api/documents/{first_id}/name", json={"name": " "}).status_code, 400)
        self.assertEqual(self.ok(self.client.patch(f"/api/documents/{first_id}/name", json={"name": "Generic"}))["name"], "Generic")
        # Delete: refused while used, allowed once unused.
        in_use = second["document_id"]
        res = self.client.delete(f"/api/documents/{in_use}")
        self.assertEqual(res.status_code, 409, res.text)
        self.assertIn("A", res.json()["detail"])
        self.ok(self.client.delete(f"/api/documents/{first_id}"))
        self.assertFalse(session_store.document_dir(first_id).exists())
        self.assertEqual(self.client.delete(f"/api/documents/{first_id}").status_code, 404)
        self.assertEqual([d["name"] for d in self.library()], ["letter (2)"])

    def test_replace_on_shared_letter(self):
        a, b = self.session("A"), self.session("B")
        doc_id = self.ok(self.upload_letter(a))["cover_letter"]["document_id"]
        self.ok(self.link(b, doc_id))
        self.mark(a, "role_line", "I am excited to apply for the Data Engineer role.")
        res = self.client.post(f"/api/sessions/{b}/replace-file", params={"doc": "cover_letter"},
                               files={"file": ("letter v2.txt", LETTER.replace("Dear Hiring Team,", "Dear Ms. Rivera,").encode())})
        self.assertEqual(res.json()["counts"]["exact"], 1, res.text)
        self.assertEqual(self.letter(a)["revision"], 2)
        self.assertIn("Ms. Rivera", self.letter(a)["raw_text"])
        self.assertTrue((session_store.document_dir(doc_id) / "revisions" / "r1" / "state.json").exists())
        self.assertFalse((session_store.SESSIONS_DIR / a / "revisions").exists())
        self.ok(self.client.post(f"/api/sessions/{a}/replace-file/undo", params={"doc": "cover_letter"}))
        self.assertEqual(self.letter(b)["revision"], 1)
        self.assertEqual(self.letter(b)["raw_text"], LETTER)

    def test_embedded_letters_keep_working(self):
        """Sessions from before the library keep their letter inside session.json."""
        sid = self.session("Old")
        sdir = session_store.SESSIONS_DIR / sid
        (sdir / "cl_original.txt").write_text(LETTER, encoding="utf-8")
        with session_store.session_lock(sid):
            data = session_store.get_session(sid)
            data["cover_letter"] = {
                "uploaded": True, "file_format": "txt", "original_filename": "old.txt",
                "rendered_html": "", "raw_text": LETTER, "document_structure": [], "placeholders": {},
                "template_generated": False, "outputs": [], "jinja_hazards": [], "hidden_hazard_count": 0,
                "stale": False, "docx_structure": "v2",
            }
            session_store._save(sid, data)
        self.mark(sid, "role_line", "I am excited to apply for the Data Engineer role.")
        raw_cl = self.raw_session(sid)["cover_letter"]
        self.assertIn("role_line", raw_cl["placeholders"])
        self.assertIsNone(self.letter(sid)["document_id"])
        self.assertEqual(session_store.original_file_path(sid, "cover_letter"), sdir / "cl_original.txt")
        self.assertEqual(self.library(), [])

    def embed_letter(self, sid, text, keys, updated_at, outputs=0):
        """Make *sid* look like a pre-library session with an embedded letter."""
        sdir = session_store.SESSIONS_DIR / sid
        (sdir / "cl_original.txt").write_text(text, encoding="utf-8")
        data = self.raw_session(sid)
        phs = {}
        for key in keys:
            start = text.index(key)
            phs[key] = {"key": key, "type": "tailor", "selected_text": key,
                        "start_offset": start, "end_offset": start + len(key), "value": None}
        data["cover_letter"] = {
            "uploaded": True, "file_format": "txt", "original_filename": "generic.txt",
            "rendered_html": "", "raw_text": text, "document_structure": [], "placeholders": phs,
            "template_generated": False, "jinja_hazards": [], "hidden_hazard_count": 0,
            "stale": False, "outputs": [{"output_id": f"o{i}"} for i in range(outputs)],
        }
        data["updated_at"] = updated_at
        (sdir / "session.json").write_text(json.dumps(data), encoding="utf-8")

    def test_migration_apply_and_restore(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import migrate_cover_letters as migrate

        old, new, other = self.session("Old"), self.session("New"), self.session("Other")
        self.embed_letter(old, LETTER, ["Data Engineer"], "2026-01-01T00:00:00+00:00", outputs=3)
        self.embed_letter(new, LETTER, ["Data Engineer", "pipeline"], "2026-02-01T00:00:00+00:00", outputs=1)
        self.embed_letter(other, LETTER.replace("half", "60%"), ["pipeline"], "2026-03-01T00:00:00+00:00")
        before = {sid: self.raw_session(sid) for sid in (old, new, other)}

        groups = migrate.plan()
        self.assertEqual(sorted(len(g) for g in groups), [1, 2])
        migrate.apply(groups)
        lib = {d["name"]: d for d in self.library()}
        self.assertEqual(sorted(lib), ["generic", "generic (2)"])
        shared = self.letter(old)
        self.assertEqual(shared["document_id"], self.letter(new)["document_id"])
        self.assertEqual(sorted(shared["placeholders"]), ["Data Engineer", "pipeline"])  # newest mapping
        self.assertEqual(len(shared["outputs"]), 3)                                        # own letters kept
        self.assertEqual(len(self.letter(new)["outputs"]), 1)
        self.assertNotEqual(self.letter(other)["document_id"], shared["document_id"])
        self.assertTrue((session_store.SESSIONS_DIR / old / migrate.BACKUP / "cl_original.txt").exists())
        self.assertEqual(migrate.plan(), [])  # nothing left to migrate

        # A letter created after the migration survives a restore.
        mine = self.ok(self.upload_letter(other, "mine.txt"))["cover_letter"]["document_id"]
        migrate.restore()
        for sid, raw in before.items():
            if sid != other:
                self.assertEqual(self.raw_session(sid), raw)
        self.assertTrue(session_store.document_dir(mine).exists())
        self.assertEqual([d["name"] for d in self.library()], ["mine"])

    def test_missing_document_falls_back(self):
        sid = self.session("A")
        doc_id = self.ok(self.upload_letter(sid))["cover_letter"]["document_id"]
        self.add_fake_output(sid)
        shutil.rmtree(session_store.document_dir(doc_id))  # deleted outside the app
        cl = self.letter(sid)
        self.assertEqual((cl["uploaded"], cl["document_id"], len(cl["outputs"])), (False, None, 1))

    def test_rejections(self):
        a = self.session("A")
        self.assertEqual(self.link(a, "doesnotexist").status_code, 404)
        doc_id = self.ok(self.upload_letter(a))["cover_letter"]["document_id"]
        with patch.object(runs, "active_kind", lambda _sid: "cover_letter"):
            self.assertEqual(self.link(a, doc_id).status_code, 409)
            self.assertEqual(self.upload_letter(a).status_code, 409)
        self.assertEqual(self.client.get("/api/documents", params={"kind": "resume"}).status_code, 400)

    def test_concurrent_edits_from_two_sessions(self):
        a, b = self.session("A"), self.session("B")
        doc_id = self.ok(self.upload_letter(a))["cover_letter"]["document_id"]
        self.ok(self.link(b, doc_id))
        raw = self.letter(a)["raw_text"]
        words = ["Dear", "Hiring", "Team", "excited", "apply", "Data", "Engineer", "pipeline", "report", "Sincerely"]

        def add(sid, word):
            start = raw.index(word)
            session_store.add_placeholder(sid, f"k_{word.lower()}", "tailor", word, start, start + len(word),
                                          doc="cover_letter")

        threads = [threading.Thread(target=add, args=(a if i % 2 else b, w)) for i, w in enumerate(words)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.letter(a)["placeholders"]), len(words), "an edit from one session was lost")


if __name__ == "__main__":
    unittest.main(verbosity=2)
