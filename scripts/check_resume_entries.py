"""Offline regression checks for conservative resume deletion boundaries.

Run with the project venv: python scripts/check_resume_entries.py
Fixtures are generated in a temporary directory; no personal files are read.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from backend.constants import REMOVE_SENTINEL as REMOVE
from backend.parsers_and_generators.resume_entries import (
    RemovalPolicy, build_removal_policy, guard_removals,
)


class ResumeEntryChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resumate-entry-check-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def docx(self, paragraphs, *, fixed=False, inherited=False):
        document = Document()
        document.add_paragraph("Synthetic employer heading")
        style = "List Bullet"
        if inherited:
            custom = document.styles.add_style("Synthetic inherited bullet", WD_STYLE_TYPE.PARAGRAPH)
            custom.base_style = document.styles[style]
            style = custom.name
        for text in paragraphs:
            document.add_paragraph(text, style=style)
        if fixed:
            document.add_paragraph("A fixed accomplishment remains.", style=style)
        path = self.root / "fixture.docx"
        document.save(path)
        return path

    def tex(self, body, *, document=True):
        path = self.root / "fixture.tex.j2"
        if document:
            body = "\\newcommand{\\resumeItem}[1]{\\item #1}\n\\begin{document}\n" + body + "\n\\end{document}"
        path.write_text(body, encoding="utf-8")
        return path

    def test_docx_styled_group_cannot_lose_every_bullet(self):
        policy = build_removal_policy(self.docx(["{{ alpha }}", "{{ beta }}"]), "docx", {"alpha", "beta"})
        self.assertEqual(policy.removable_keys, {"alpha", "beta"})
        self.assertEqual(len(policy.groups), 1)
        before = {"alpha": "First achievement", "beta": "Second achievement"}
        after, blocked = guard_removals(before, {"alpha": REMOVE, "beta": "  "}, policy)
        self.assertEqual(after, before)
        self.assertEqual(blocked, ["alpha", "beta"])
        after, blocked = guard_removals(before, {"alpha": REMOVE}, policy)
        self.assertEqual(after["alpha"], REMOVE)
        self.assertFalse(blocked)

    def test_fixed_bullet_and_inherited_style_allow_last_editable_slot_to_go(self):
        policy = build_removal_policy(self.docx(["{{ alpha }}"], fixed=True, inherited=True), "docx", {"alpha"})
        self.assertEqual(policy.groups[0].fixed_bullet_count, 1)
        after, blocked = guard_removals({"alpha": "An achievement"}, {"alpha": ""}, policy)
        self.assertEqual(after["alpha"], REMOVE)
        self.assertFalse(blocked)

    def test_partial_unknown_and_reused_docx_slots_are_protected(self):
        document = Document()
        document.add_paragraph("{{ unknown }}")
        document.add_paragraph("Fixed words {{ partial }}", style="List Bullet")
        document.add_paragraph("{{ reused }}", style="List Bullet")
        document.add_paragraph("A fixed achievement", style="List Bullet")
        document.sections[0].header.paragraphs[0].text = "{{ reused }}"
        path = self.root / "partial.docx"
        document.save(path)
        keys = {"unknown", "partial", "reused"}
        policy = build_removal_policy(path, "docx", keys)
        self.assertFalse(policy.removable_keys)
        before = {key: "Keep this" for key in sorted(keys)}
        after, blocked = guard_removals(before, {key: "prefix " + REMOVE for key in keys}, policy)
        self.assertEqual(after, before)
        self.assertEqual(set(blocked), keys)

    def test_docx_entries_and_table_cells_are_never_combined(self):
        document = Document()
        for key in ("job_one", "job_two"):
            document.add_paragraph("Synthetic heading")
            document.add_paragraph("{{ " + key + " }}", style="List Bullet")
        table = document.add_table(rows=1, cols=2)
        for key, cell in zip(("cell_one", "cell_two"), table.rows[0].cells):
            cell.paragraphs[0].style = "List Bullet"
            cell.paragraphs[0].text = "{{ " + key + " }}"
        path = self.root / "separate.docx"
        document.save(path)
        before = {key: "An achievement" for key in ("job_one", "job_two", "cell_one", "cell_two")}
        policy = build_removal_policy(path, "docx", before)
        self.assertEqual(len(policy.groups), 4)
        after, blocked = guard_removals(before, {key: REMOVE for key in before}, policy)
        self.assertEqual(after, before)
        self.assertEqual(set(blocked), set(before))

    def test_unknown_placeholder_is_not_assumed_to_be_a_fixed_survivor(self):
        policy = build_removal_policy(self.docx(["{{ alpha }}", "{{ locked }}"]), "docx", {"alpha"})
        self.assertEqual(policy.groups[0].fixed_bullet_count, 0)
        after, blocked = guard_removals({"alpha": "An achievement"}, {"alpha": REMOVE}, policy)
        self.assertEqual(after["alpha"], "An achievement")
        self.assertEqual(blocked, ["alpha"])

    def test_literal_docx_bullets(self):
        document = Document()
        document.add_paragraph("• {{ alpha }}")
        document.add_paragraph("• A fixed achievement")
        path = self.root / "literal.docx"
        document.save(path)
        policy = build_removal_policy(path, "docx", {"alpha"})
        self.assertEqual(policy.removable_keys, {"alpha"})
        self.assertEqual(policy.groups[0].fixed_bullet_count, 1)

    def test_tex_balanced_macro_and_standard_lists(self):
        path = self.tex(r"""
\resumeItemListStart
  \resumeItem{((( alpha )))}
  \resumeItem{A fixed {balanced} accomplishment.}
\resumeItemListEnd
\begin{itemize}
  \resumeItem{((( beta )))}
  \resumeItem{((( gamma )))}
\end{itemize}
""")
        policy = build_removal_policy(path, "tex", {"alpha", "beta", "gamma"})
        self.assertEqual(policy.removable_keys, {"alpha", "beta", "gamma"})
        self.assertEqual(len(policy.groups), 2)
        before = {"alpha": "First", "beta": "Second", "gamma": "Third"}
        after, blocked = guard_removals(before, {key: REMOVE for key in before}, policy)
        self.assertEqual(after, {**before, "alpha": REMOVE})
        self.assertEqual(blocked, ["beta", "gamma"])

    def test_tex_plain_fixed_item_can_keep_group_alive(self):
        path = self.tex(r"\begin{itemize}\resumeItem{((( alpha )))}\item Fixed achievement\end{itemize}")
        policy = build_removal_policy(path, "tex", {"alpha"})
        self.assertEqual(policy.groups[0].fixed_bullet_count, 1)
        after, blocked = guard_removals({"alpha": "First"}, {"alpha": "prefix " + REMOVE}, policy)
        self.assertEqual(after["alpha"], REMOVE)
        self.assertFalse(blocked)

    def test_tex_unknown_partial_and_renderer_unsupported_items_are_protected(self):
        path = self.tex(r"""
\resumeItem{((( outside )))}
\begin{itemize}
\item ((( standard )))
\resumeItem{Fixed words ((( partial )))}
\resumeItem{ ((( spaced ))) }
\resumeItem{A fixed achievement}
\end{itemize}
""")
        keys = {"outside", "standard", "partial", "spaced"}
        policy = build_removal_policy(path, "tex", keys)
        self.assertFalse(policy.removable_keys)

    def test_unknown_tex_heading_splits_groups_and_comments_do_not(self):
        path = self.tex(r"""
\begin{itemize}
\resumeItem{((( alpha )))}
% \resumeItem{((( ignored )))}
\customJobHeading{Another entry}
\resumeItem{((( beta )))}
\end{itemize}
""")
        policy = build_removal_policy(path, "tex", {"alpha", "beta", "ignored"})
        self.assertEqual(len(policy.groups), 2)
        before = {"alpha": "First", "beta": "Second"}
        after, blocked = guard_removals(before, {key: REMOVE for key in before}, policy)
        self.assertEqual(after, before)
        self.assertEqual(blocked, ["alpha", "beta"])

    def test_unreadable_unsupported_or_unbalanced_templates_fail_closed(self):
        self.assertEqual(build_removal_policy(self.root / "missing.docx", "docx", {"alpha"}), RemovalPolicy())
        self.assertEqual(build_removal_policy(self.tex("plain"), "txt", {"alpha"}), RemovalPolicy())
        for source in (r"\begin{itemize}\resumeItem{((( alpha )))", r"\resumeItemListStart\resumeItem{((( alpha )))}"):
            self.assertEqual(build_removal_policy(self.tex(source), "tex", {"alpha"}), RemovalPolicy())

    def test_guard_defaults_caps_and_existing_removals(self):
        policy = build_removal_policy(self.docx(["{{ alpha }}", "{{ beta }}"], fixed=True), "docx", {"alpha", "beta"})
        before = {"alpha": "First", "beta": "Second", "already_gone": REMOVE}
        proposed = {"alpha": "", "beta": "prefix " + REMOVE, "already_gone": ""}
        self.assertEqual(guard_removals(before, proposed)[0], before)
        self.assertEqual(guard_removals(before, proposed, policy, allow_removals=False)[0], before)
        after, blocked = guard_removals(before, proposed, policy, max_removals=1)
        self.assertEqual(after, {**before, "alpha": REMOVE})
        self.assertEqual(blocked, ["beta"])
        self.assertEqual(guard_removals(before, proposed, policy, max_removals=0)[0], before)

    def test_previously_removed_bullet_does_not_count_as_a_survivor(self):
        policy = build_removal_policy(self.docx(["{{ alpha }}", "{{ beta }}"]), "docx", {"alpha", "beta"})
        before = {"alpha": REMOVE, "beta": "Last remaining achievement"}
        after, blocked = guard_removals(before, {"alpha": "", "beta": REMOVE}, policy, max_removals=1)
        self.assertEqual(after, before)
        self.assertEqual(blocked, ["beta"])

    def test_previous_sentinel_cannot_be_resurrected_but_initial_blank_can_fill(self):
        before = {"removed": REMOVE, "initially_empty": ""}
        after, blocked = guard_removals(before, {"removed": "New achievement", "initially_empty": "First draft"})
        self.assertEqual(after, {"removed": REMOVE, "initially_empty": "First draft"})
        self.assertEqual(blocked, ["removed"])

    def test_partial_token_bullet_is_not_a_fixed_survivor_after_legacy_removal(self):
        policy = build_removal_policy(self.docx(["Fixed label {{ earlier }}", "{{ last }}"]), "docx", {"earlier", "last"})
        self.assertEqual(policy.groups[0].fixed_bullet_count, 0)
        before = {"earlier": REMOVE, "last": "Last achievement"}
        after, blocked = guard_removals(before, {"last": REMOVE}, policy)
        self.assertEqual(after, before)
        self.assertEqual(blocked, ["last"])

    def test_nested_docx_tables_are_unknown_and_reused_keys_stay_protected(self):
        document = Document()
        document.add_paragraph("{{ reused }}", style="List Bullet")
        document.add_paragraph("Fixed body achievement", style="List Bullet")
        outer = document.add_table(rows=1, cols=1).cell(0, 0)
        outer.paragraphs[0].text = "{{ immediate }}"
        outer.paragraphs[0].style = "List Bullet"
        outer.add_paragraph("Fixed immediate-cell achievement", style="List Bullet")
        nested = outer.add_table(rows=1, cols=1).cell(0, 0)
        nested.paragraphs[0].text = "{{ nested }}"
        nested.paragraphs[0].style = "List Bullet"
        nested.add_paragraph("{{ reused }}", style="List Bullet")
        nested.add_paragraph("Fixed nested achievement", style="List Bullet")
        path = self.root / "nested.docx"
        document.save(path)
        before = {"reused": "Shared achievement", "immediate": "Immediate achievement", "nested": "Nested achievement"}
        policy = build_removal_policy(path, "docx", before)
        self.assertEqual(policy.removable_keys, {"immediate"})
        after, blocked = guard_removals(before, {key: REMOVE for key in before}, policy)
        self.assertEqual(after, {**before, "immediate": REMOVE})
        self.assertEqual(blocked, ["reused", "nested"])

    def test_tex_nested_lists_and_reused_heading_key(self):
        path = self.tex(r"""
\begin{itemize}
\item[] Entry heading ((( reused )))
\resumeItemListStart
\resumeItem{((( reused )))}
\resumeItem{((( alpha )))}
\resumeItemListEnd
\item[] Another heading
\resumeItemListStart
\resumeItem{((( beta )))}
\resumeItemListEnd
\end{itemize}
""")
        policy = build_removal_policy(path, "tex", {"alpha", "beta", "reused"})
        self.assertEqual(policy.removable_keys, {"alpha", "beta"})
        self.assertEqual(len(policy.groups), 2)
        before = {"alpha": "First", "beta": "Second", "reused": "Heading and achievement"}
        after, blocked = guard_removals(before, {key: REMOVE for key in before}, policy)
        self.assertEqual(after, before)
        self.assertEqual(set(blocked), set(before))

    def test_policy_descriptor_contains_no_template_text(self):
        policy = build_removal_policy(self.docx(["{{ alpha }}"], fixed=True), "docx", {"alpha"})
        descriptor = json.dumps(policy.as_dict())
        self.assertIn("alpha", descriptor)
        self.assertNotIn("Synthetic", descriptor)
        self.assertNotIn("accomplishment", descriptor)


if __name__ == "__main__":
    unittest.main(verbosity=2)
