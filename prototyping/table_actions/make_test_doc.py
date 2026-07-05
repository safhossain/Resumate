"""Build test_tables.docx — fixed pre-LLM table variations.

Mostly 2-column tables (the resume/cover-letter shape), with a few
column-count outliers for edge coverage. Variations: row count, full vs
sparse vs empty text, left/center justification, bold headers, bold data
cells. Table 0 is the "standard" shape this app cares about most:
2 columns, bold + centered header row, centered data rows.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

HERE = Path(__file__).resolve().parent
DEFAULT_DOC = HERE / "test_tables.docx"

_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
}


def _set_cell(cell, text: str, *, bold: bool = False, align: str | None = None) -> None:
    para = cell.paragraphs[0]
    if align is not None:
        para.alignment = _ALIGN[align]
    if text:
        run = para.add_run(text)
        if bold:
            run.bold = True


def _fill(table, rows: list[list[tuple]], style: str = "Table Grid") -> None:
    """rows: matrix of (text, bold, align) tuples; None entry = leave cell empty."""
    table.style = style
    for ri, row in enumerate(rows):
        for ci, spec in enumerate(row):
            if spec is None:
                continue
            text, bold, align = spec
            _set_cell(table.cell(ri, ci), text, bold=bold, align=align)


def build(path: Path = DEFAULT_DOC) -> Path:
    doc = Document()
    doc.add_paragraph("Table-action prototype document", style="Heading 1")

    # T0 — THE standard shape: 2 cols, bold+centered header, centered data.
    doc.add_paragraph("T0: standard 2-col, bold centered header, centered data (5 rows)")
    t = doc.add_table(rows=5, cols=2)
    _fill(t, [
        [("What you require", True, "center"), ("My relevant experience", True, "center")],
        [("Python development", False, "center"), ("5 years building backend services", False, "center")],
        [("REST API design", False, "center"), ("Designed FastAPI services in production", False, "center")],
        [("SQL databases", False, "center"), ("PostgreSQL schema design and tuning", False, "center")],
        [("Team collaboration", False, "center"), ("Led a 4-person feature team", False, "center")],
    ])

    # T1 — 2 cols, all plain left-justified text, small.
    doc.add_paragraph("T1: 2-col, all left-justified plain text (3 rows)")
    t = doc.add_table(rows=3, cols=2)
    _fill(t, [
        [("Certification", False, "left"), ("Year", False, "left")],
        [("AWS Solutions Architect", False, "left"), ("2024", False, "left")],
        [("Azure Fundamentals", False, "left"), ("2023", False, "left")],
    ])

    # T2 — 2 cols, sparse: only rows 0, 2, 4 contain text.
    doc.add_paragraph("T2: 2-col sparse — only some rows contain text (6 rows)")
    t = doc.add_table(rows=6, cols=2)
    _fill(t, [
        [("Project", True, "left"), ("Outcome", True, "left")],
        [None, None],
        [("Migration tool", False, "left"), ("Cut deploy time by 40%", False, "left")],
        [None, None],
        [("Billing revamp", False, "left"), ("Recovered $200k ARR", False, "left")],
        [None, None],
    ])

    # T3 — 2 cols, completely empty.
    doc.add_paragraph("T3: 2-col, completely empty (2 rows)")
    doc.add_table(rows=2, cols=2).style = "Table Grid"

    # T4 — 1 col (low outlier), bold centered header, left data.
    doc.add_paragraph("T4: 1-col, bold centered header, left data (4 rows)")
    t = doc.add_table(rows=4, cols=1)
    _fill(t, [
        [("Highlights", True, "center")],
        [("Shipped v2 platform ahead of schedule", False, "left")],
        [("Mentored two junior developers", False, "left")],
        [("Introduced CI gates that halved regressions", False, "left")],
    ])

    # T5 — 3 cols, bold centered header, centered data.
    doc.add_paragraph("T5: 3-col, bold centered header, centered data (4 rows)")
    t = doc.add_table(rows=4, cols=3)
    _fill(t, [
        [("Skill", True, "center"), ("Level", True, "center"), ("Years", True, "center")],
        [("Python", False, "center"), ("Expert", False, "center"), ("6", False, "center")],
        [("TypeScript", False, "center"), ("Advanced", False, "center"), ("4", False, "center")],
        [("Go", False, "center"), ("Intermediate", False, "center"), ("2", False, "center")],
    ])

    # T6 — 4 cols (high outlier), all plain left text.
    doc.add_paragraph("T6: 4-col, all left-justified plain text (3 rows)")
    t = doc.add_table(rows=3, cols=4)
    _fill(t, [
        [("Role", False, "left"), ("Company", False, "left"), ("From", False, "left"), ("To", False, "left")],
        [("Backend Dev", False, "left"), ("Acme", False, "left"), ("2020", False, "left"), ("2023", False, "left")],
        [("Senior Dev", False, "left"), ("Globex", False, "left"), ("2023", False, "left"), ("2026", False, "left")],
    ])

    # T7 — 2 cols, high row count, header bold+centered, one bold data cell.
    doc.add_paragraph("T7: 2-col, 8 rows, bold centered header, one bold data cell (row 3)")
    t = doc.add_table(rows=8, cols=2)
    _fill(t, [
        [("Requirement", True, "center"), ("Evidence", True, "center")],
        [("Cloud experience", False, "center"), ("3 years on AWS", False, "center")],
        [("Containers", False, "center"), ("Docker + Kubernetes in prod", False, "center")],
        [("Security mindset", True, "center"), ("Led SOC2 remediation", False, "center")],
        [("Testing culture", False, "center"), ("90% coverage on core services", False, "center")],
        [("Documentation", False, "center"), ("Maintained internal wiki", False, "center")],
        [("On-call", False, "center"), ("2 years in rotation", False, "center")],
        [("Communication", False, "center"), ("Weekly stakeholder demos", False, "center")],
    ])

    doc.add_paragraph("End of document.")
    doc.save(str(path))
    return path


if __name__ == "__main__":
    out = build()
    print(f"wrote {out}")
