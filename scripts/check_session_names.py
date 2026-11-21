"""Offline regression checks for unique session names.

Run with the project venv: python scripts/check_session_names.py
Sessions are created in a temporary directory; the real backend/sessions/
folder is never read or written.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import session_store
from backend.api.routers import sessions as sessions_router
from backend.api.routers import upload as upload_router


class SessionNameChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resumate-name-check-")
        self.addCleanup(self.temp.cleanup)
        self.real_dir, real_docs = session_store.SESSIONS_DIR, session_store.DOCUMENTS_DIR
        session_store.SESSIONS_DIR = Path(self.temp.name)
        session_store.DOCUMENTS_DIR = Path(self.temp.name + "-documents")
        self.addCleanup(setattr, session_store, "SESSIONS_DIR", self.real_dir)
        self.addCleanup(setattr, session_store, "DOCUMENTS_DIR", real_docs)
        app = FastAPI()
        app.include_router(upload_router.router, prefix="/api")
        app.include_router(sessions_router.router, prefix="/api")
        self.client = TestClient(app)

    # helpers ------------------------------------------------------------
    def upload(self, filename="Jane_Resume.txt", name=None):
        data = {"name": name} if name is not None else {}
        files = {"file": (filename, b"Jane Example\nSynthetic resume line\n", "text/plain")}
        return self.client.post("/api/upload", files=files, data=data)

    def session_dirs(self):
        return sorted(p.name for p in session_store.SESSIONS_DIR.iterdir())

    def legacy_session(self, sid, filename, updated_at, starred=False):
        """A session saved before names existed (name: null)."""
        d = session_store.SESSIONS_DIR / sid
        d.mkdir(parents=True)
        (d / "session.json").write_text(json.dumps({
            "session_id": sid, "name": None, "file_format": "docx",
            "original_filename": filename, "created_at": updated_at,
            "updated_at": updated_at, "placeholders": {}, "starred": starred,
        }), encoding="utf-8")

    def names(self):
        return [s["name"] for s in self.client.get("/api/sessions").json()]

    # checks -------------------------------------------------------------
    def test_auto_name_drops_extension(self):
        res = self.upload("Jane_Resume.txt")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["name"], "Jane_Resume")
        sid = res.json()["session_id"]
        self.assertEqual(self.client.get(f"/api/sessions/{sid}").json()["name"], "Jane_Resume")

    def test_duplicate_upload_refused_without_leftovers(self):
        self.assertEqual(self.upload().status_code, 200)
        before = self.session_dirs()
        for name in (None, "jane_resume", "  Jane_Resume  ", "JANE_RESUME"):
            res = self.upload(name=name)
            self.assertEqual(res.status_code, 409, (name, res.text))
            self.assertIn("already exists", res.json()["detail"])
        self.assertEqual(self.session_dirs(), before, "a refused upload left a folder behind")

    def test_explicit_name_and_bad_names(self):
        self.assertEqual(self.upload().status_code, 200)
        ok = self.upload(name="Jane_Resume_2026-11-17_0930")
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["name"], "Jane_Resume_2026-11-17_0930")
        self.assertEqual(self.upload(name="   ").status_code, 400)
        self.assertEqual(self.upload(name="x" * (session_store.SESSION_NAME_MAX + 1)).status_code, 400)
        spaced = self.upload(name="  Two   spaces\there ")
        self.assertEqual(spaced.json()["name"], "Two spaces here")

    def test_rename_rules(self):
        a = self.upload("A.txt").json()["session_id"]
        b = self.upload("B.txt").json()["session_id"]
        updated = self.client.get(f"/api/sessions/{a}").json()["updated_at"]

        res = self.client.patch(f"/api/sessions/{a}/name", json={"name": " b "})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(self.client.patch(f"/api/sessions/{a}/name", json={"name": ""}).status_code, 400)
        self.assertEqual(self.client.patch("/api/sessions/nope/name", json={"name": "Z"}).status_code, 404)

        # A session may re-case its own name; renaming keeps updated_at.
        res = self.client.patch(f"/api/sessions/{a}/name", json={"name": "a"})
        self.assertEqual(res.json(), {"ok": True, "name": "a"})
        detail = self.client.get(f"/api/sessions/{a}").json()
        self.assertEqual(detail["name"], "a")
        self.assertEqual(detail["updated_at"], updated)

        res = self.client.patch(f"/api/sessions/{b}/name", json={"name": "Fresh name"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.upload("B.txt").status_code, 200, "old name should be free again")

    def test_legacy_names_and_order(self):
        self.legacy_session("old000000001", "Resume.docx", "2026-10-01T00:00:00+00:00")
        self.legacy_session("old000000002", "Resume.docx", "2026-11-01T00:00:00+00:00")
        self.legacy_session("old000000003", "Other.docx", "2026-09-01T00:00:00+00:00", starred=True)
        # Starred first, then most recently updated; legacy names drop the extension.
        self.assertEqual(self.names(), ["Other", "Resume", "Resume"])
        listing = self.client.get("/api/sessions").json()
        self.assertEqual([s["session_id"] for s in listing], ["old000000003", "old000000002", "old000000001"])
        # A legacy auto-name counts as taken.
        self.assertEqual(self.upload("Resume.txt").status_code, 409)
        # Renaming one legacy duplicate resolves the clash for the other.
        res = self.client.patch("/api/sessions/old000000001/name", json={"name": "Resume (Oct)"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(sorted(self.names()), ["Other", "Resume", "Resume (Oct)"])

    def test_concurrent_renames_claim_once(self):
        ids = [self.upload(f"S{i}.txt").json()["session_id"] for i in range(6)]
        results: list[str] = []

        def claim(sid):
            try:
                session_store.set_name(sid, "Shared")
                results.append("ok")
            except session_store.SessionNameTaken:
                results.append("taken")

        threads = [threading.Thread(target=claim, args=(sid,)) for sid in ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(self.names().count("Shared"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
