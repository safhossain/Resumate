"""Focused synthetic PDF checks for conservative one-fewer-line targets.

Run with the project venv: python scripts/check_visual_line_targets.py
No LLM calls, personal documents, or rendering subprocesses are used.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz

from backend.parsers_and_generators.visual_lines import (
    LogicalElement,
    MbpDetail,
    VisualLine,
    _one_fewer_line_estimate,
    analyze_mbps,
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

    def test_legacy_detail_construction_remains_supported(self):
        detail = MbpDetail("bullet", "Value", "bullet", 2, 0.2, 4, "tail", 5, 3, 2, "A")
        self.assertIsNone(detail.estimated_target_chars)
        self.assertIsNone(detail.target_line_count)
        self.assertFalse(detail.is_short_tail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
