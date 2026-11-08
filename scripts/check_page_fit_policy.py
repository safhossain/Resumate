"""Synthetic regression checks for resume retry prompts and local acceptance.

Run with the project venv. No provider calls or personal documents are used.
"""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.constants import REMOVE_SENTINEL
from backend.llm_integration import LLM_CALL as llm
from backend.api.routers import tailor
from backend.parsers_and_generators.resume_entries import build_removal_policy
from backend.parsers_and_generators.visual_lines import MbpAnalysis, MbpDetail


TEMPLATE = r"""\begin{document}
\textbf{((( job_role )))}
\resumeItemListStart
\resumeItem{((( first )))}
\resumeItem{((( second )))}
\resumeItem{((( third )))}
\resumeItemListEnd
\end{document}
"""
VALUES = {
    "job_role": "Software Engineer",
    "first": "Built Python release tooling with automated regression checks.",
    "second": "Documented reliable release procedures for engineering teams.",
    "third": "Reviewed release changes with teammates and explained risks.",
}


class PageFitChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resumate-fit-policy-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.template = self.root / "resume.tex.j2"
        self.template.write_text(TEMPLATE, encoding="utf-8")
        self.policy = build_removal_policy(self.template, "tex", VALUES)

    def retry(self, edits, *, attempt=1, values=None, pages_now=2):
        response = {"edits": edits, "changes_summary": "Proposed page-fit edits."}
        with patch.object(llm, "ask_json", return_value=response) as ask:
            result = llm.RETRY(
                placeholders=values or VALUES, resume_skeleton=TEMPLATE,
                actual_pages=pages_now, target_pages=1, last_page_fill_pct=0.2,
                attempt=attempt, removal_policy=self.policy, file_format="tex",
            )
        return result, ask.call_args

    def test_first_pass_blocks_deletions_but_keeps_shortening(self):
        result, call = self.retry([
            {"key": "first", "value": REMOVE_SENTINEL},
            {"key": "second", "value": "Documented release procedures."},
            {"key": "job_role", "value": "Wrong title"},
        ])
        self.assertEqual(result["placeholders"]["first"], VALUES["first"])
        self.assertEqual(result["placeholders"]["second"], "Documented release procedures.")
        self.assertEqual(result["placeholders"]["job_role"], VALUES["job_role"])
        self.assertEqual([e["key"] for e in result["edits"]], ["second"])
        body, _ = json.JSONDecoder().raw_decode(call.args[1])
        self.assertFalse(body["page_status"]["allow_removals"])
        self.assertEqual(body["page_status"]["max_bullet_removals"], 0)
        self.assertIn("proposed removals were not applied", result["changes_summary"])

    def test_later_pass_allows_only_one_deletion_and_never_last_bullet(self):
        result, _ = self.retry([
            {"key": "first", "value": REMOVE_SENTINEL},
            {"key": "second", "value": REMOVE_SENTINEL},
        ], attempt=2)
        self.assertEqual(sum(v == REMOVE_SENTINEL for v in result["placeholders"].values()), 1)
        previous = {**VALUES, "first": REMOVE_SENTINEL, "second": REMOVE_SENTINEL}
        result, _ = self.retry([{"key": "third", "value": REMOVE_SENTINEL}], attempt=3, values=previous)
        self.assertEqual(result["placeholders"], previous)
        result, _ = self.retry([{"key": "first", "value": REMOVE_SENTINEL}], attempt=2, pages_now=1)
        self.assertEqual(result["placeholders"], VALUES)
        result, call = self.retry([{"key": "first", "value": REMOVE_SENTINEL}], attempt=2, pages_now=None)
        self.assertEqual(result["placeholders"], VALUES)
        body, _ = json.JSONDecoder().raw_decode(call.args[1])
        self.assertIsNone(body["page_status"]["pages_now"])
        self.assertFalse(body["page_status"]["allow_removals"])

    def test_initial_tailoring_cannot_leave_an_empty_entry(self):
        proposed = {k: REMOVE_SENTINEL for k in VALUES}
        proposed["third"] = " "
        with patch.object(llm, "ask_json", return_value={"placeholders": proposed}):
            result = llm.CALL({"placeholders": VALUES, "full_resume": TEMPLATE},
                              removal_policy=self.policy)
        self.assertEqual(result["placeholders"], VALUES)

    def test_keyword_repair_cannot_delete_a_value(self):
        with patch.object(llm, "ask_json", return_value={
            "edits": [{"key": "first", "value": REMOVE_SENTINEL}],
        }):
            result = llm.KEYWORD_REPAIR(placeholders=VALUES, missing_keywords=["Python"],
                                       previous_mentions={"first": VALUES["first"]})
        self.assertEqual(result["placeholders"], VALUES)
        self.assertEqual(result["edits"], [])

    def test_removed_values_cannot_be_rewritten_by_retry_or_keyword_repair(self):
        previous = {**VALUES, "first": REMOVE_SENTINEL}
        edits = [{"key": "first", "value": "Python tooling"}]
        result, call = self.retry(edits, attempt=2, values=previous)
        self.assertEqual(result["placeholders"], previous)
        self.assertNotIn("first", call.args[2]["properties"]["edits"]["items"]["properties"]["key"]["enum"])
        with patch.object(llm, "ask_json", return_value={"edits": edits}) as ask:
            result = llm.KEYWORD_REPAIR(placeholders=previous, missing_keywords=["Python"],
                                       previous_mentions={"first": VALUES["first"]})
        self.assertEqual(result["placeholders"], previous)
        body = json.loads(ask.call_args.args[1])
        self.assertNotIn("first", body["placeholders"])

    def test_prompt_prioritizes_short_paragraph_tail_and_keeps_three_to_two(self):
        short = MbpDetail("paragraph", "x" * 190, "paragraph", 3, .12, 14,
                          "release checks", 190, 80, 110, "A", 2, 2, 175, 15)
        full = MbpDetail("bullet", "x" * 160, "bullet", 2, .8, 70,
                         "the team validated every release before deployment", 160, 80, 80,
                         "C", 8, 1, 90, 70)
        analysis = MbpAnalysis([full, short], 80, 95, 55, 5, 450)
        result = llm._format_mbp_analysis(analysis, actual_pages=2, target_pages=1)
        self.assertLess(result.index("- paragraph"), result.index("- bullet"))
        self.assertIn("3 -> 2 lines", result)
        self.assertIn("Estimated target ~175 chars", result)
        self.assertIn("all tiers can sometimes lose a line", result)
        self.assertNotIn("1-line capacity", result)
        self.assertNotIn("remove at least", result)
        self.assertNotIn("REMOVE_BULLETPOINT", llm._format_mbp_analysis(None))
        multiple = llm._format_mbp_analysis(analysis, actual_pages=4, target_pages=1)
        self.assertIn("do not measure total overflow", multiple)

    def test_fitting_retry_restores_deleted_evidence_only_when_render_fits(self):
        for restoration in ("fits", "overflows", "fails", "unknown"):
            with self.subTest(restoration=restoration):
                renders = []
                contexts = {}

                class Handler:
                    def post_llm_process(inner, context, metadata):
                        path = self.root / ("output" + metadata.get("suffix", "") + ".pdf")
                        if "restore" in path.name and restoration == "fails":
                            raise RuntimeError("Synthetic render failure")
                        renders.append(path)
                        contexts[path] = dict(context)
                        return path

                def pages(path, _fmt):
                    restored = contexts[path]["first"] != REMOVE_SENTINEL
                    if restored and restoration == "unknown":
                        return None
                    return {"page_count": 2 if restored and restoration == "overflows" else 1,
                            "last_page_fill_pct": .8 if restored else .6}

                class Context:
                    def checkpoint(inner, *args, **kwargs):
                        pass

                with ExitStack() as stack:
                    stack.enter_context(patch.object(tailor, "analyze_for", return_value=None))
                    stack.enter_context(patch.object(tailor, "_handler_for", return_value=Handler()))
                    stack.enter_context(patch.object(tailor, "_check_pages", side_effect=pages))
                    stack.enter_context(patch.object(llm, "ask_json", return_value={
                        "edits": [{"key": "first", "value": REMOVE_SENTINEL}],
                        "changes_summary": "Removed one bullet.",
                    }))
                    result = tailor._page_fit_edit(
                        Context(), label="synthetic", rendered_path=self.root / "before.pdf",
                        fields_before=VALUES, original_fields=VALUES, sensitive_fields={},
                        full_resume=TEMPLATE, fmt="tex", template_path=self.template,
                        out_dir=self.root, metadata={"suffix": "_retry2"},
                        pi={"page_count": 2, "last_page_fill_pct": .2}, pages=1, attempt=2,
                        target="Engineer", content_brief="Release tooling", keywords=[],
                        mod_deg="low", model=llm.DEFAULT_MODEL,
                        additional_instructions="", final_instructions="",
                    )
                expected = VALUES["first"] if restoration == "fits" else REMOVE_SENTINEL
                self.assertEqual(result["fields"]["first"], expected)
                self.assertEqual(contexts[result["output_path"]]["first"], expected)
                self.assertEqual(result["pi"]["page_count"], 1)
                self.assertEqual(len(renders), len(set(renders)), "Trial render overwrote accepted file")


if __name__ == "__main__":
    unittest.main(verbosity=2)
