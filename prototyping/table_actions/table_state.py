"""Canonical table-state extraction from a docx.

One representation serves three purposes:
1. LLM context — serialized as JSON into the prompt.
2. Verification baseline — `simulate_actions` (actions.py) transforms this
   pure-python state; the transformed state must equal the state re-extracted
   from the modified docx.
3. Future backend port — mirrors backend/api/docx_structure.py conventions
   (merged-cell dedupe caveats noted there; this prototype assumes simple
   unmerged grids, which is what make_test_doc.py produces).

Cell state:
- text  — paragraphs joined by "\\n" (same convention as docx_structure.cell_text)
- bold  — True iff the cell has at least one run and every text-bearing run is bold
- align — "left" | "center" | "right", from the first paragraph's alignment
          (None/inherited reported as "left", the docx default)
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

_ALIGN_NAME = {
    WD_ALIGN_PARAGRAPH.LEFT: "left",
    WD_ALIGN_PARAGRAPH.CENTER: "center",
    WD_ALIGN_PARAGRAPH.RIGHT: "right",
}


def cell_state(cell) -> dict:
    text = "\n".join(p.text for p in cell.paragraphs)
    runs = [r for p in cell.paragraphs for r in p.runs if r.text]
    bold = bool(runs) and all(bool(r.bold) for r in runs)
    align = _ALIGN_NAME.get(cell.paragraphs[0].alignment, "left")
    return {"text": text, "bold": bold, "align": align}


def table_state(table, table_index: int) -> dict:
    n_rows = len(table.rows)
    n_cols = len(table.columns)
    cells = [
        [cell_state(table.cell(ri, ci)) for ci in range(n_cols)]
        for ri in range(n_rows)
    ]
    return {"table_index": table_index, "rows": n_rows, "cols": n_cols, "cells": cells}


def extract_state(doc_path: Path | str) -> list[dict]:
    """State of every table in the document, in document order."""
    doc = Document(str(doc_path))
    return [table_state(t, i) for i, t in enumerate(doc.tables)]


def states_equal(expected: list[dict], actual: list[dict]) -> list[str]:
    """Compare two document states; return a list of human-readable diffs (empty = match)."""
    diffs: list[str] = []
    if len(expected) != len(actual):
        diffs.append(f"table count: expected {len(expected)}, got {len(actual)}")
        return diffs
    for exp, act in zip(expected, actual):
        ti = exp["table_index"]
        if (exp["rows"], exp["cols"]) != (act["rows"], act["cols"]):
            diffs.append(
                f"T{ti} dims: expected {exp['rows']}x{exp['cols']}, got {act['rows']}x{act['cols']}"
            )
            continue
        for ri in range(exp["rows"]):
            for ci in range(exp["cols"]):
                e, a = exp["cells"][ri][ci], act["cells"][ri][ci]
                for prop in ("text", "bold", "align"):
                    if e[prop] != a[prop]:
                        diffs.append(
                            f"T{ti}[{ri}][{ci}].{prop}: expected {e[prop]!r}, got {a[prop]!r}"
                        )
    return diffs
