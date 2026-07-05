"""Offline (no LLM) test: how table actions interact with docxtpl templating.

Backend integration question: the webapp inserts {{ tokens }} into table
cells (v2 table mapping), and a tailor run renders them via docxtpl. Where do
table actions fit?

ANSWER THIS SCRIPT PROVES — apply actions POST-render:
    template ({{ tokens }} in cells) -> docxtpl render -> apply_actions -> verify
- The LLM only ever sees resolved values (that's what the pipeline sends it),
  so its row indices/cell texts refer to the RENDERED table. Rendering never
  changes row count, so indices stay valid.
- Post-render there are no tokens left in the doc, so actions can't corrupt
  the template engine's input.

ALSO DEMONSTRATED — why PRE-render application is a trap:
- edit_cell on a token-bearing template cell destroys the token; the
  placeholder value then silently never appears in the output.
- (add_row is incidentally safe pre-render: the cloned row's text is fully
  rewritten, so tokens don't duplicate — but there's no reason to rely on it.)

Usage: python prototyping/table_actions/render_order_test.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from docx import Document  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docxtpl import DocxTemplate  # noqa: E402

from prototyping.table_actions.actions import (  # noqa: E402
    apply_actions,
    row_hint_text,
    simulate_actions,
    validate_actions,
)
from prototyping.table_actions.table_state import extract_state, states_equal  # noqa: E402

passed = 0


def check(label: str, cond: bool) -> None:
    global passed
    if not cond:
        raise AssertionError(f"FAIL: {label}")
    passed += 1
    print(f"  ok: {label}")


def build_template(path: Path) -> None:
    """Cover-letter-style template: 2-col table, bold centered header,
    {{ tokens }} in the data cells (as the webapp's template generator makes)."""
    doc = Document()
    doc.add_paragraph("Dear {{ hiring_manager }},")
    t = doc.add_table(rows=3, cols=2)
    t.style = "Table Grid"
    spec = [
        [("What you require", True), ("My relevant experience", True)],
        [("{{ req_1 }}", False), ("{{ ev_1 }}", False)],
        [("{{ req_2 }}", False), ("{{ ev_2 }}", False)],
    ]
    for ri, row in enumerate(spec):
        for ci, (text, bold) in enumerate(row):
            para = t.cell(ri, ci).paragraphs[0]
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = para.add_run(text)
            run.bold = bold
    doc.add_paragraph("Sincerely, {{ name }}")
    doc.save(str(path))


CONTEXT = {
    "hiring_manager": "Ms. Vance",
    "req_1": "Python development",
    "ev_1": "5 years building backend services",
    "req_2": "SQL databases",
    "ev_2": "PostgreSQL schema design and tuning",
    "name": "Safwan",
}


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        template = tmp / "template.docx"
        rendered = tmp / "rendered.docx"
        build_template(template)

        # ── Recommended order: render, THEN apply actions ──
        print("Post-render application (recommended backend order):")
        dt = DocxTemplate(str(template))
        dt.render(CONTEXT)
        dt.save(str(rendered))

        pre_state = extract_state(rendered)
        check("rendered table has resolved values (no tokens)",
              pre_state[0]["cells"][1][0]["text"] == "Python development"
              and "{{" not in str(pre_state))

        # Actions as the LLM would emit them — against the RENDERED state.
        actions = [
            {"action": "edit_cell", "table_index": 0, "row_index": 1, "col_index": 1,
             "cell_texts": [], "new_text": "5 years of Python, incl. AWS Lambda services",
             "row_text_hint": ""},
            {"action": "add_row", "table_index": 0, "row_index": 3,
             "col_index": -1, "cell_texts": ["Terraform / IaC", "Provisioned staging envs with Terraform"],
             "new_text": "", "row_text_hint": ""},
            {"action": "delete_row", "table_index": 0, "row_index": 2,
             "col_index": -1, "cell_texts": [], "new_text": "",
             "row_text_hint": row_hint_text(pre_state[0]["cells"][2])},
        ]
        validation = validate_actions(actions, pre_state)
        check("all 3 actions valid against rendered state", len(validation.valid) == 3)

        doc = Document(str(rendered))
        apply_actions(doc, validation.valid)
        doc.save(str(rendered))

        expected = simulate_actions(pre_state, validation.valid)
        diffs = states_equal(expected, extract_state(rendered))
        check("post-render apply matches simulation exactly", not diffs)

        final = extract_state(rendered)[0]
        check("edited cell carries new text, not bold",
              final["cells"][1][1]["text"].startswith("5 years of Python")
              and final["cells"][1][1]["bold"] is False)
        check("added row inherited centered non-bold data formatting",
              final["cells"][2][0]["align"] == "center" and final["cells"][2][0]["bold"] is False)
        check("header row untouched (bold centered)",
              final["cells"][0][0]["bold"] is True)

        # ── The pre-render trap, demonstrated ──
        print("Pre-render application (the trap the backend must avoid):")
        trap = tmp / "trap.docx"
        doc = Document(str(template))
        # LLM-style edit lands on a template cell that holds a token:
        apply_actions(doc, [{"action": "edit_cell", "table_index": 0, "row_index": 1,
                             "col_index": 1, "cell_texts": [],
                             "new_text": "overwritten evidence", "row_text_hint": ""}])
        doc.save(str(trap))
        dt = DocxTemplate(str(trap))
        dt.render(CONTEXT)
        dt.save(str(trap))
        trap_state = extract_state(trap)
        check("pre-render edit destroyed the {{ ev_1 }} token: value never rendered",
              trap_state[0]["cells"][1][1]["text"] == "overwritten evidence"
              and CONTEXT["ev_1"] not in str(trap_state))

    print(f"\nALL {passed} CHECKS PASSED")


if __name__ == "__main__":
    main()
