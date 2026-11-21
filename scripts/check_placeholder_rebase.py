"""Offline checks for carrying placeholders over to an edited document.

Run: python scripts/check_placeholder_rebase.py
     python scripts/check_placeholder_rebase.py --sessions OLD_ID NEW_ID [resume|cover_letter]

The default run uses synthetic text only. ``--sessions`` maps the
placeholders of one local session onto another session's text and prints
counts only (never document text), to see how a real revision would carry.
Standard library only, so it runs without the project venv.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.parsers_and_generators.placeholder_rebase import rebase_placeholders


def ph(raw: str, key: str, text: str, ptype: str = "tailor", value=None, occurrence: int = 0) -> dict:
    start = -1
    for _ in range(occurrence + 1):
        start = raw.index(text, start + 1)
    return {"key": key, "type": ptype, "selected_text": text,
            "start_offset": start, "end_offset": start + len(text), "value": value}


def phs(*items: dict) -> dict:
    return {p["key"]: p for p in items}


OLD = (
    "Jane Example\n"
    "jane@example.com | 555-0100\n"
    "Built a data pipeline in Python that cut report time by half\n"
    "Led a team of four engineers on the billing rewrite\n"
    "Skills: Python, SQL, Airflow"
)


class RebaseChecks(unittest.TestCase):
    def carried(self, result, key):
        p = result.placeholders[key]
        return p["start_offset"], p["end_offset"], p["selected_text"]

    def status(self, result, key):
        return next(i.status for i in result.items if i.key == key)

    def test_unchanged_document(self):
        before = phs(ph(OLD, "name", "Jane Example", "sensitive", "Jane Example"),
                     ph(OLD, "b1", "Built a data pipeline in Python that cut report time by half"))
        r = rebase_placeholders(OLD, OLD, before)
        self.assertEqual(r.counts["exact"], 2)
        self.assertEqual(r.placeholders, before)

    def test_edit_outside_shifts_offsets(self):
        new = OLD.replace("Led a team of four", "Led a team of five")
        before = phs(ph(OLD, "skills", "Python, SQL, Airflow"), ph(OLD, "b1", "Built a data pipeline in Python that cut report time by half"))
        r = rebase_placeholders(OLD, new, before)
        self.assertEqual(r.counts["exact"], 2)
        s, e, text = self.carried(r, "skills")
        self.assertEqual(new[s:e], "Python, SQL, Airflow")
        self.assertEqual(text, "Python, SQL, Airflow")

    def test_insertion_before_shifts(self):
        new = "Senior Data Engineer\n" + OLD
        r = rebase_placeholders(OLD, new, phs(ph(OLD, "b2", "Led a team of four engineers on the billing rewrite")))
        s, e, _ = self.carried(r, "b2")
        self.assertEqual(new[s:e], "Led a team of four engineers on the billing rewrite")

    def test_edit_inside_placeholder(self):
        new = OLD.replace("cut report time by half", "cut report time by 60%")
        r = rebase_placeholders(OLD, new, phs(ph(OLD, "b1", "Built a data pipeline in Python that cut report time by half")))
        self.assertEqual(self.status(r, "b1"), "edited")
        s, e, text = self.carried(r, "b1")
        self.assertEqual(text, "Built a data pipeline in Python that cut report time by 60%")
        self.assertEqual(new[s:e], text)

    def test_insertion_at_edge_stays_outside(self):
        new = OLD.replace("Skills: Python, SQL, Airflow", "Skills: Python, SQL, Airflow, dbt")
        r = rebase_placeholders(OLD, new, phs(ph(OLD, "skills", "Python, SQL, Airflow")))
        self.assertEqual(self.status(r, "skills"), "exact")
        self.assertEqual(self.carried(r, "skills")[2], "Python, SQL, Airflow")

    def test_deleted_text_detaches(self):
        new = OLD.replace("Led a team of four engineers on the billing rewrite\n", "")
        r = rebase_placeholders(OLD, new, phs(ph(OLD, "b2", "Led a team of four engineers on the billing rewrite"),
                                              ph(OLD, "skills", "Python, SQL, Airflow")))
        self.assertEqual(self.status(r, "b2"), "detached")
        self.assertEqual([d["key"] for d in r.detached], ["b2"])
        self.assertEqual(r.detached[0]["position"], 0)
        self.assertIsNone(r.detached[0]["after"])
        self.assertEqual(list(r.placeholders), ["skills"])

    def test_detached_remembers_its_place(self):
        new = OLD.replace("Led a team of four engineers on the billing rewrite", "Something else entirely here")
        before = phs(ph(OLD, "name", "Jane Example"),
                     ph(OLD, "b2", "Led a team of four engineers on the billing rewrite"),
                     ph(OLD, "skills", "Python, SQL, Airflow"))
        r = rebase_placeholders(OLD, new, before)
        self.assertEqual([(d["key"], d["after"]) for d in r.detached], [("b2", "name")])

    def test_rewritten_text_detaches(self):
        new = OLD.replace("Led a team of four engineers on the billing rewrite",
                          "Owned vendor negotiations for cloud contracts")
        r = rebase_placeholders(OLD, new, phs(ph(OLD, "b2", "Led a team of four engineers on the billing rewrite")))
        self.assertEqual(self.status(r, "b2"), "detached")

    def test_moved_text_relocates(self):
        lines = OLD.split("\n")
        new = "\n".join([lines[0], lines[1], lines[3], lines[2], lines[4]])
        r = rebase_placeholders(OLD, new, phs(ph(OLD, "b1", lines[2]), ph(OLD, "b2", lines[3])))
        for key, text in (("b1", lines[2]), ("b2", lines[3])):
            s, e, carried = self.carried(r, key)
            self.assertEqual((new[s:e], carried), (text, text))
        self.assertIn("relocated", {i.status for i in r.items})

    def test_repeated_text_is_not_guessed(self):
        old = "Python\nfiller one\nPython\n"
        new = "Go\nfiller two\nPython and Python\n"
        r = rebase_placeholders(old, new, phs(ph(old, "lang", "Python")))
        self.assertEqual(self.status(r, "lang"), "detached")

    def test_paragraph_split_detaches(self):
        old = "Built a pipeline and led a team of four\nNext"
        new = "Built a pipeline\nand led a team of four\nNext"
        r = rebase_placeholders(old, new, phs(ph(old, "b", "Built a pipeline and led a team of four")))
        self.assertEqual(self.status(r, "b"), "detached")

    def test_sensitive_values(self):
        new = OLD.replace("555-0100", "555-0199").replace("jane@example.com", "jane.e@example.com")
        before = phs(
            ph(OLD, "phone", "555-0100", "sensitive", value="555-0100"),       # unedited copy
            ph(OLD, "email", "jane@example.com", "sensitive", value="jane@work.test"),  # typed by user
        )
        r = rebase_placeholders(OLD, new, before)
        self.assertEqual(r.placeholders["phone"]["value"], "555-0199")
        self.assertEqual(r.placeholders["email"]["value"], "jane@work.test")
        self.assertEqual(r.placeholders["email"]["selected_text"], "jane.e@example.com")

    def test_overlap_keeps_better_anchor(self):
        old = "alpha beta gamma\nzeta"
        new = "beta gamma alpha\nzeta"
        before = phs(ph(old, "ab", "alpha beta"), ph(old, "bg", "beta gamma"))
        r = rebase_placeholders(old, new, before)
        spans = sorted((p["start_offset"], p["end_offset"]) for p in r.placeholders.values())
        for (s1, e1), (s2, _e2) in zip(spans, spans[1:]):
            self.assertLessEqual(e1, s2)
        self.assertEqual(len(r.placeholders) + len(r.detached), 2)

    def test_order_preserved(self):
        before = phs(ph(OLD, "skills", "Python, SQL, Airflow"), ph(OLD, "name", "Jane Example"))
        r = rebase_placeholders(OLD, OLD + "\nMore", before)
        self.assertEqual(list(r.placeholders), ["skills", "name"])


def probe_sessions(old_id: str, new_id: str, doc: str) -> None:
    def view(sid):
        data = json.loads((ROOT / "backend" / "sessions" / sid / "session.json").read_text(encoding="utf-8"))
        return data if doc == "resume" else data["cover_letter"]
    old, new = view(old_id), view(new_id)
    r = rebase_placeholders(old["raw_text"], new["raw_text"], old["placeholders"])
    print(f"[{doc}] {old_id} -> {new_id}: {len(old['placeholders'])} placeholders -> {r.counts}")


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--sessions":
        probe_sessions(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "resume")
    else:
        unittest.main(verbosity=2)
