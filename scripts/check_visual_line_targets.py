"""Focused synthetic PDF checks for conservative one-fewer-line targets.

Run with the project venv: python scripts/check_visual_line_targets.py
No LLM calls or personal documents are used. One check renders a synthetic
docx through LibreOffice and is skipped when LibreOffice is not on PATH.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz

from backend.parsers_and_generators.visual_lines import (
    LogicalElement,
    MbpAnalysis,
    MbpDetail,
    VisualLine,
    _is_bullet_start,
    _one_fewer_line_estimate,
    analyze_mbps,
    strip_marker,
)


class VisualLineTargetChecks(unittest.TestCase):
    def test_pdf_targets_preserve_extra_lines_and_prioritize_short_tails(self):
        fixtures = {
            "two_line_bullet": [
                "Built Python release tooling with reliable automated tests", "for teams",
            ],
            "three_line_bullet": [
                "Delivered reliable release tooling with focused regression tests",
                "and documented reproducible workflows for collaborating engineers",
                "across teams",
            ],
            "wide_single_word_tail": [
                "Built a platform that supported multilingual product releases",
                "internationalization_and_accessibility_support",
            ],
            "single_line": ["Kept a concise engineering result"],
            "project_role": ["Worked as the responsible lead software engineer", "for teams"],
        }
        with tempfile.TemporaryDirectory(prefix="resumate-line-targets-") as temp:
            pdf = Path(temp) / "synthetic.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=612, height=792)
                y = 60
                for lines in fixtures.values():
                    for index, text in enumerate(lines):
                        page.insert_text((40 if index == 0 else 49, y),
                            "- " + text if index == 0 else text, fontsize=9, fontname="cour")
                        y += 12
                    y += 24
                doc.save(pdf)
            values = {key: " ".join(lines) for key, lines in fixtures.items()}
            analysis = analyze_mbps(pdf, values)

        details = {detail.key: detail for detail in analysis.mbp_details}
        self.assertEqual(set(details), {"two_line_bullet", "three_line_bullet", "wide_single_word_tail"})
        two = details["two_line_bullet"]
        self.assertEqual((two.visual_line_count, two.target_line_count), (2, 1))
        self.assertEqual(two.last_line_word_count, 2)

        three = details["three_line_bullet"]
        self.assertEqual((three.visual_line_count, three.target_line_count), (3, 2))
        self.assertGreater(three.estimated_target_chars, three.one_line_cap)
        self.assertLess(three.estimated_chars_to_cut, three.chars_over)
        self.assertLessEqual(three.estimated_chars_to_cut, len("across teams") + 1)
        self.assertEqual(three.estimated_target_chars + three.estimated_chars_to_cut, three.total_chars)

        wide_tail = details["wide_single_word_tail"]
        self.assertEqual(wide_tail.tier, "C")
        self.assertTrue(wide_tail.is_short_tail)
        self.assertEqual(wide_tail.last_line_word_count, 1)
        self.assertIsNotNone(wide_tail.estimated_target_chars)
        self.assertEqual([d.key for d in analysis.short_tail_targets],
            ["two_line_bullet", "three_line_bullet", "wide_single_word_tail"])

    def test_empty_pdf_does_not_invent_targets(self):
        with tempfile.TemporaryDirectory(prefix="resumate-line-targets-") as temp:
            pdf = Path(temp) / "empty.pdf"
            with fitz.open() as doc:
                doc.new_page()
                doc.save(pdf)
            analysis = analyze_mbps(pdf, {"bullet": "A source value without any rendered text."})
        self.assertEqual(analysis.total_visual_lines, 0)
        self.assertEqual(analysis.mbp_details, [])
        self.assertEqual(analysis.short_tail_targets, [])

    def test_unusable_tail_does_not_invent_a_one_character_capacity(self):
        for tail in ("", "---"):
            lines = [VisualLine(10, 40, 200, "- A useful engineering result", 29, 1),
                     VisualLine(22, 49, 70, tail, len(tail), 1)]
            elem = LogicalElement(kind="bullet", lines=lines, page_num=1)
            self.assertEqual(_one_fewer_line_estimate(elem, "A useful engineering result"), (None, None))

    def test_marker_detection_covers_symbol_font_bullets(self):
        for text in (" Built tooling", "• Built tooling", "- Built tooling",
                     " Built tooling", "▪ Built tooling", "* Built tooling"):
            self.assertTrue(_is_bullet_start(text), text)
            self.assertEqual(strip_marker(text), "Built tooling")
        for text in ("+1 (555) 010-0000", "A.I. Engineer", "(Co-op) at Example", "ORMs", ""):
            self.assertFalse(_is_bullet_start(text), text)

    @unittest.skipUnless(shutil.which("soffice") or shutil.which("libreoffice"),
                         "LibreOffice is needed to render the docx fixture")
    def test_docx_symbol_bullets_at_one_and_a_half_spacing(self):
        """Word's default bullets (Symbol font, rendered as U+F0B7) at 1.5 line
        spacing: every wrapped bullet is one element with its own short tail,
        and adjacent single-line bullets are not merged."""
        from docx import Document
        from docx.shared import Pt

        from backend.parsers_and_generators.page_count_docx import analyze_mbps_from_docx

        filler = ("Built synthetic release tooling with automated regression checks, "
                  "documented reproducible workflows for collaborating engineers and "
                  "reviewed every change with the team before shipping it to customers")
        long_values = {
            "wrap_a": filler + " safely.",
            "wrap_b": filler + " on schedule today.",
            "wrap_c": "Migrated legacy spreadsheets into a relational database with tests, " + filler + ".",
        }
        short_values = {"skills_a": "Python, TypeScript, Vue", "skills_b": "Docker, Kubernetes"}
        with tempfile.TemporaryDirectory(prefix="resumate-docx-lines-") as temp:
            path = Path(temp) / "fixture.docx"
            doc = Document()
            doc.add_paragraph("Work History")
            for value in long_values.values():
                para = doc.add_paragraph(value, style="List Bullet")
                para.paragraph_format.line_spacing = 1.5
                para.paragraph_format.space_after = Pt(0)
            doc.add_paragraph("Technical Skills")
            for value in short_values.values():
                para = doc.add_paragraph(value, style="List Bullet")
                para.paragraph_format.space_after = Pt(0)
            doc.save(path)
            analysis = analyze_mbps_from_docx(path, {**long_values, **short_values})

        self.assertIsNotNone(analysis, "LibreOffice conversion failed")
        details = {d.key: d for d in analysis.mbp_details}
        self.assertEqual(set(details), set(long_values), "each wrapped bullet is one matched element")
        for detail in details.values():
            self.assertGreaterEqual(detail.visual_line_count, 2)
            self.assertNotIn("", detail.last_line_text)
            self.assertGreater(detail.line_pitch_pt, 14)
        self.assertGreater(analysis.line_pitch, 14)
        self.assertEqual(analysis.overflow_pt(1), 0)

    def test_overflow_counts_only_pages_past_the_target(self):
        analysis = MbpAnalysis([], 0, 0, 0, 0, 0, line_pitch=18.0,
                               page_extents=[(30.0, 700.0), (30.0, 120.0)])
        self.assertAlmostEqual(analysis.overflow_pt(1), 108.0)
        self.assertEqual(analysis.overflow_pt(2), 0)
        self.assertIsNone(MbpAnalysis([], 0, 0, 0, 0, 0).overflow_pt(1))

    def test_legacy_detail_construction_remains_supported(self):
        detail = MbpDetail("bullet", "Value", "bullet", 2, 0.2, 4, "tail", 5, 3, 2, "A")
        self.assertIsNone(detail.estimated_target_chars)
        self.assertIsNone(detail.target_line_count)
        self.assertFalse(detail.is_short_tail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
