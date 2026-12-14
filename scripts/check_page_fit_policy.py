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
from backend.llm_integration.output_checks import keyword_coverage
from backend.api.routers import tailor
from backend.parsers_and_generators.page_fit_plan import CUT_MARGIN_CHARS, plan_fit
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


def _detail(key, value, *, lines=2, words=1, cut=6, pitch=18.0):
    return MbpDetail(key, value, "bullet", lines, .1, 6, "tail.", len(value), 80, 0, "A",
                     words, lines - 1, len(value) - cut, cut, pitch)


def _analysis(details, *, overflow_lines, pitch=18.0):
    """Synthetic analysis whose overflow is *overflow_lines* lines past page 1."""
    extents = [(30.0, 700.0)]
    if overflow_lines > 0:
        extents.append((30.0, 30.0 + pitch * (overflow_lines - 1)))
    return MbpAnalysis(details, 80, 95, 40, max(0, overflow_lines), 450,
                       line_pitch=pitch, page_extents=extents)


class PlannerChecks(unittest.TestCase):
    def test_plans_fewest_cheapest_edits_and_holds_back_expensive_rewrites(self):
        details = [
            _detail("big_rewrite", "x" * 300, words=16, cut=90),
            _detail("tail_a", "x" * 200, cut=6),
            _detail("tail_b", "x" * 200, cut=8),
            _detail("skills", "x" * 100, cut=5, pitch=12.0),
            _detail("tail_c", "x" * 200, cut=20),
        ]
        plan = plan_fit(_analysis(details, overflow_lines=2), pages_now=2, target_pages=1)
        self.assertEqual(plan.keys, ["tail_a", "tail_b"])
        self.assertEqual(plan.selected[0].suggested_cut, 6 + CUT_MARGIN_CHARS)
        self.assertIn("big_rewrite", [e.key for e in plan.reserve])
        # Cheap candidates run out before the overflow is covered: still no
        # expensive rewrite in this pass; the next render decides.
        plan = plan_fit(_analysis(details, overflow_lines=9), pages_now=2, target_pages=1)
        self.assertNotIn("big_rewrite", plan.keys)
        self.assertEqual(set(plan.keys), {"tail_a", "tail_b", "skills", "tail_c"})
        self.assertFalse(plan.reachable)
        # Only expensive candidates left: they are planned.
        plan = plan_fit(_analysis(details, overflow_lines=1), pages_now=2, target_pages=1,
                        exclude={"tail_a", "tail_b", "skills", "tail_c"})
        self.assertEqual(plan.keys, ["big_rewrite"])

    def test_fitting_or_unmeasured_pages(self):
        details = [_detail("tail_a", "x" * 200), _detail("long_tail", "x" * 200, words=5, cut=30)]
        fitting = plan_fit(_analysis(details, overflow_lines=0), pages_now=1, target_pages=1)
        self.assertEqual(fitting.keys, [])
        unknown = plan_fit(_analysis(details, overflow_lines=2), pages_now=None, target_pages=1)
        self.assertIsNone(unknown.required_pt)
        self.assertEqual(unknown.keys, ["tail_a"])
        self.assertIsNone(plan_fit(None, pages_now=2, target_pages=1))


class PlannedRetryChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="resumate-fit-plan-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.template = self.root / "resume.tex.j2"
        self.template.write_text(TEMPLATE, encoding="utf-8")
        self.policy = build_removal_policy(self.template, "tex", VALUES)

    def test_retry_edits_only_planned_keys(self):
        analysis = _analysis([_detail("first", VALUES["first"]), _detail("second", VALUES["second"])],
                             overflow_lines=1)
        response = {"edits": [{"key": "first", "value": "Built Python release tooling."},
                              {"key": "third", "value": "Unplanned rewrite."},
                              {"key": "second", "value": REMOVE_SENTINEL}],
                    "changes_summary": "Shortened one bullet."}
        with patch.object(llm, "ask_json", return_value=response) as ask:
            result = llm.RETRY(
                placeholders=VALUES, resume_skeleton=TEMPLATE, actual_pages=2, target_pages=1,
                last_page_fill_pct=.2, mbp_analysis=analysis, removal_policy=self.policy,
                attempt=2, allow_removals=True, file_format="tex",
            )
        self.assertEqual(result["planned_keys"], ["first"])
        enum = ask.call_args.args[2]["properties"]["edits"]["items"]["properties"]["key"]["enum"]
        self.assertEqual(enum[0], "first")
        self.assertNotIn("job_role", enum)
        body, _ = json.JSONDecoder().raw_decode(ask.call_args.args[1])
        self.assertEqual(list(body["placeholders"]), ["first"])
        self.assertIn("second", body["read_only"])
        self.assertIn("EDIT PLAN", ask.call_args.args[1])
        # Planned key shortened; unplanned rewrite ignored; a removal-only key
        # may take the sentinel (deletion allowed in this pass).
        self.assertEqual(result["placeholders"]["first"], "Built Python release tooling.")
        self.assertEqual(result["placeholders"]["third"], VALUES["third"])
        self.assertEqual(result["placeholders"]["second"], REMOVE_SENTINEL)

    def _run_fit(self, *, needed_lines, reported_lines, replies):
        """Run _page_fit_edit against a synthetic layout: a value wraps to two
        lines above 40 characters, and the page fits once *needed_lines*
        values are one line. The analysis reports *reported_lines* of overflow."""
        contexts, prompts = {}, []

        def saved(values):
            return sum(len(values[k]) <= 40 for k in ("first", "second", "third"))

        class Handler:
            def post_llm_process(inner, context, metadata):
                path = self.root / ("out" + metadata.get("suffix", "") + ".pdf")
                contexts[path] = dict(context)
                return path

        def pages(path, _fmt):
            return {"page_count": 1 if saved(contexts[path]) >= needed_lines else 2,
                    "last_page_fill_pct": .3}

        def analyze(_cls, path, fields):
            values = contexts.get(path, fields)
            remaining = max(0, reported_lines - saved(values))
            details = [_detail(k, values[k]) for k in ("first", "second", "third") if len(values[k]) > 40]
            return _analysis(details, overflow_lines=remaining)

        def ask_json(model, prompt, schema, system=None, effort=None):
            prompts.append(prompt)
            return replies.pop(0)

        class Context:
            def checkpoint(inner, *args, **kwargs):
                pass

        with ExitStack() as stack:
            stack.enter_context(patch.object(tailor, "analyze_for", side_effect=analyze))
            stack.enter_context(patch.object(tailor, "_handler_for", return_value=Handler()))
            stack.enter_context(patch.object(tailor, "_check_pages", side_effect=pages))
            stack.enter_context(patch.object(llm, "ask_json", side_effect=ask_json))
            before = self.root / "before.pdf"
            contexts[before] = dict(VALUES)
            result = tailor._page_fit_edit(
                Context(), label="synthetic", rendered_path=before,
                fields_before=VALUES, original_fields=VALUES, sensitive_fields={},
                full_resume=TEMPLATE, fmt="tex", template_path=self.template,
                out_dir=self.root, metadata={"suffix": "_retry"},
                pi={"page_count": 2, "last_page_fill_pct": .2}, pages=1, attempt=1,
                target="Engineer", content_brief="Release tooling", keywords=[],
                mod_deg="low", model=llm.DEFAULT_MODEL,
                additional_instructions="", final_instructions="",
            )
        return result, prompts

    def test_second_pass_replans_an_edit_that_did_not_drop_a_line(self):
        result, prompts = self._run_fit(needed_lines=2, reported_lines=2, replies=[
            {"edits": [{"key": "first", "value": "Built Python release tooling."},
                       {"key": "second", "value": "Documented release procedures for engineering."}],
             "changes_summary": "Shortened two bullets."},
            {"edits": [{"key": "second", "value": "Documented release procedures."}],
             "changes_summary": "Shortened the second bullet further."},
        ])
        self.assertEqual(result["passes"], 2)
        self.assertEqual(result["pi"]["page_count"], 1)
        self.assertIn("Note: An earlier edit shortened it", prompts[1])
        body, _ = json.JSONDecoder().raw_decode(prompts[1])
        self.assertEqual(list(body["placeholders"]), ["second"], "first already lost its line")
        self.assertEqual(result["fields"]["third"], VALUES["third"])

    def test_unneeded_edits_are_undone_biggest_cut_first(self):
        result, _ = self._run_fit(needed_lines=1, reported_lines=2, replies=[
            {"edits": [{"key": "first", "value": "Built release tooling."},
                       {"key": "second", "value": "Documented release procedures."}],
             "changes_summary": "Shortened two bullets."},
        ])
        self.assertEqual(result["passes"], 1)
        self.assertEqual(result["pi"]["page_count"], 1)
        self.assertEqual(result["fields"]["first"], VALUES["first"], "bigger cut undone")
        self.assertEqual(result["fields"]["second"], "Documented release procedures.")
        self.assertIn("Kept the original text for first", result["summary"])


class KeywordMatchChecks(unittest.TestCase):
    def found(self, keyword, text):
        return keyword_coverage([keyword], {"a": text})[0] == [keyword]

    def test_spellings_of_one_term_match(self):
        for keyword, text in [
            ("React.js", "Built React apps."), ("React", "Built ReactJS apps."),
            ("Node.js", "NodeJS services"), ("REST APIs", "a REST API"),
            ("microservice", "split into microservices"), ("front-end", "frontend work"),
            ("Express.js", "Node, Express, SQL"), ("Amazon Web Services (AWS)", "on AWS"),
            ("CI/CD", "CI/CD pipelines"), ("C++", "C++ and Rust"),
        ]:
            self.assertTrue(self.found(keyword, text), (keyword, text))

    def test_different_terms_do_not_match(self):
        for keyword, text in [
            ("Java", "JavaScript"), ("Next.js", "planned the next release"),
            ("React.js", "reactive streams"), ("JS", "TypeScript"), ("C++", "C and Go"),
        ]:
            self.assertFalse(self.found(keyword, text), (keyword, text))


if __name__ == "__main__":
    unittest.main(verbosity=2)
