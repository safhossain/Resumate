"""LLM-driven table-action protocol for DOCX documents (webapp).

Ported from the validated prototype (``prototyping/table_actions``): schema,
state extraction, sequential validation with a delete-row safety echo, and
docx application. Used by the cover-letter pipeline; designed so the resume
pipeline can adopt it later.

The three pieces stay in lockstep:

- ``ACTIONS_SCHEMA_ITEMS``  what the LLM is forced to emit (strict-mode
  compatible: every property required, additionalProperties false, no
  anyOf/oneOf unions — a single flat action object with sentinel values for
  unused fields, because provider support for schema unions is uneven).
- ``apply_actions()``       mutates a real docx via python-docx / XML.
- ``validate_actions()``    sequential bounds + safety-echo checks against a
  working state that evolves as valid actions are applied. Invalid actions
  are skipped loudly (returned with a reason), never applied.

Action semantics (sequential; row/col indices 0-based; each action sees the
state left by the previous one):

- add_row     insert a new row so it lands at ``row_index`` (0..rows; rows ==
              append). ``cell_texts`` must have exactly one string per column.
              The new row clones formatting from the row currently at
              ``row_index`` (or the last row when appending), EXCEPT when that
              template would be row 0 of a multi-row table, where row 1 is
              used instead so header styling isn't copied onto data rows.
- delete_row  remove the row at ``row_index``. SAFETY ECHO: ``row_text_hint``
              must contain the row's current text (cell texts joined by
              " | "); mismatches are rejected so index confusion can never
              silently delete the wrong row.
- edit_cell   replace the text of cell (``row_index``, ``col_index``) with
              ``new_text``, preserving the cell's formatting.

Sentinels for unused fields: col_index = -1, cell_texts = [], new_text = "",
row_text_hint = "".

PLACEHOLDER-CELL GUARD (webapp-specific): table state is extracted from the
*template* docx, where user-marked placeholders appear as ``{{ key }}``
tokens. Actions are applied AFTER docxtpl rendering (render order proven in
the prototype), so an action that targets a token-bearing row/cell would
either desync the safety echo or fight the placeholder pipeline. Such actions
are rejected: token-bearing content must be modified via its placeholder.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.table import Table

ACTION_TYPES = ["add_row", "delete_row", "edit_cell"]

# Separator for delete_row's row_text_hint (cell texts joined left-to-right).
ROW_HINT_SEP = " | "

# Jinja tokens as they appear in generated docx templates.
# KNOB-MIRROR delimiters: table cells holding a {{ token }} are protected from table actions
_TOKEN_RE = re.compile(r"\{\{.*?\}\}|\{\{|\}\}", re.S)

# Schema fragment for one action object; embedded by the cover-letter call
# into its combined response schema (placeholders + actions).
ACTION_ITEM_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ACTION_TYPES},
        "table_index": {"type": "integer"},
        "row_index": {"type": "integer"},
        "col_index": {"type": "integer"},
        "cell_texts": {"type": "array", "items": {"type": "string"}},
        "new_text": {"type": "string"},
        "row_text_hint": {"type": "string"},
    },
    "required": [
        "action",
        "table_index",
        "row_index",
        "col_index",
        "cell_texts",
        "new_text",
        "row_text_hint",
    ],
    "additionalProperties": False,
}


# ── table-state extraction ──────────────────────────────────────────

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
    from docx import Document

    doc = Document(str(doc_path))
    return [table_state(t, i) for i, t in enumerate(doc.tables)]


# ── validation ──────────────────────────────────────────────────────


@dataclass
class ValidationResult:
    valid: list[dict] = field(default_factory=list)
    rejected: list[tuple[dict, str]] = field(default_factory=list)  # (action, reason)


def row_hint_text(state_row: list[dict]) -> str:
    """The canonical row echo the LLM must supply for delete_row."""
    return ROW_HINT_SEP.join(cell["text"] for cell in state_row)


def _has_token(text: str) -> bool:
    return bool(_TOKEN_RE.search(text or ""))


def _template_row_index(row_index: int, rows: int) -> int:
    """Formatting-clone source for add_row (see module docstring)."""
    src = min(row_index, rows - 1)
    if src == 0 and rows > 1:
        src = 1
    return src


def _sim_apply(state: list[dict], action: dict) -> None:
    """Apply one action to pure state IN PLACE — the semantics oracle used to
    track the evolving state that sequential bounds/hints are checked against."""
    t = state[action["table_index"]]
    kind = action["action"]

    if kind == "add_row":
        ri = action["row_index"]
        src = t["cells"][_template_row_index(ri, t["rows"])]
        new_row = []
        for src_cell, text in zip(src, action["cell_texts"]):
            new_row.append({
                "text": text,
                "bold": src_cell["bold"] and text != "",
                "align": src_cell["align"],
            })
        t["cells"].insert(ri, new_row)
        t["rows"] += 1

    elif kind == "delete_row":
        t["cells"].pop(action["row_index"])
        t["rows"] -= 1

    elif kind == "edit_cell":
        cell = t["cells"][action["row_index"]][action["col_index"]]
        text = action["new_text"]
        cell["bold"] = cell["bold"] and text != ""
        cell["text"] = text


def _check_action(action: dict, state: list[dict]) -> str | None:
    """Return a rejection reason, or None if valid against the current *state*."""
    kind = action.get("action")
    ti = action.get("table_index")
    if not isinstance(ti, int) or not (0 <= ti < len(state)):
        return f"table_index {ti!r} out of range (document has {len(state)} tables)"
    rows, cols = state[ti]["rows"], state[ti]["cols"]
    ri = action.get("row_index")

    if kind == "add_row":
        if not isinstance(ri, int) or not (0 <= ri <= rows):
            return f"add_row row_index {ri!r} out of range 0..{rows} for T{ti}"
        texts = action.get("cell_texts")
        if not isinstance(texts, list) or len(texts) != cols:
            got = len(texts) if isinstance(texts, list) else texts
            return f"add_row cell_texts must have exactly {cols} entries for T{ti}, got {got!r}"
        if any(_has_token(t) for t in texts):
            return f"add_row cell_texts for T{ti} contain template tokens — plain text only"
        return None

    if kind == "delete_row":
        if not isinstance(ri, int) or not (0 <= ri < rows):
            return f"delete_row row_index {ri!r} out of range 0..{rows - 1} for T{ti}"
        if rows == 1:
            return f"delete_row would leave T{ti} with zero rows"
        row_cells = state[ti]["cells"][ri]
        if any(_has_token(c["text"]) for c in row_cells):
            return (
                f"delete_row T{ti} row {ri} contains placeholder token(s) — "
                "modify that content via its placeholder instead"
            )
        actual = row_hint_text(row_cells)
        hint = action.get("row_text_hint", "")
        if not isinstance(hint, str) or hint.strip() != actual.strip():
            return (
                f"delete_row safety echo mismatch on T{ti} row {ri}: "
                f"hint {hint!r} != actual {actual!r} — refusing to delete"
            )
        return None

    if kind == "edit_cell":
        ci = action.get("col_index")
        if not isinstance(ri, int) or not (0 <= ri < rows):
            return f"edit_cell row_index {ri!r} out of range 0..{rows - 1} for T{ti}"
        if not isinstance(ci, int) or not (0 <= ci < cols):
            return f"edit_cell col_index {ci!r} out of range 0..{cols - 1} for T{ti}"
        if _has_token(state[ti]["cells"][ri][ci]["text"]):
            return (
                f"edit_cell T{ti}[{ri}][{ci}] contains placeholder token(s) — "
                "modify that content via its placeholder instead"
            )
        if _has_token(action.get("new_text", "")):
            return f"edit_cell new_text for T{ti}[{ri}][{ci}] contains template tokens — plain text only"
        return None

    return f"unknown action {kind!r}"


def validate_actions(actions: list[dict], pre_state: list[dict]) -> ValidationResult:
    """Split actions into valid/rejected under sequential semantics.

    Bounds AND delete-row safety echoes are checked against a working state
    that evolves as valid actions are (virtually) applied — so an action's
    indices/hint must be correct for the table as modified by the actions
    before it. Rejected actions are skipped entirely, so a bad action doesn't
    desync application for the ones after it.
    """
    working = copy.deepcopy(pre_state)
    result = ValidationResult()
    for action in actions:
        reason = _check_action(action, working)
        if reason is None:
            _sim_apply(working, action)
            result.valid.append(action)
        else:
            result.rejected.append((action, reason))
    return result


# ── docx application ───────────────────────────────────────────────


def _set_cell_text_keep_format(cell, text: str) -> None:
    """Replace a cell's content with *text*, preserving run/paragraph format.

    Keeps the first paragraph (its pPr carries alignment), drops any extra
    paragraphs, and writes one run whose rPr is cloned from the first
    existing text run (bold etc. survive). Empty text leaves no runs.
    """
    first_para = cell.paragraphs[0]
    template_rpr = None
    for para in cell.paragraphs:
        for run in para.runs:
            if run.text:
                template_rpr = run._r.find(
                    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rPr"
                )
                break
        if template_rpr is not None:
            break

    for para in cell.paragraphs[1:]:
        para._p.getparent().remove(para._p)
    for run in list(first_para.runs):
        run._r.getparent().remove(run._r)

    if text:
        run = first_para.add_run(text)
        if template_rpr is not None:
            run._r.insert(0, copy.deepcopy(template_rpr))


def _add_row(table: Table, row_index: int, cell_texts: list[str]) -> None:
    src_idx = _template_row_index(row_index, len(table.rows))
    src_tr = table.rows[src_idx]._tr
    new_tr = copy.deepcopy(src_tr)

    if row_index >= len(table.rows):
        table.rows[-1]._tr.addnext(new_tr)
    else:
        table.rows[row_index]._tr.addprevious(new_tr)

    # Re-wrap through python-docx to get cell objects for the new tr.
    new_row = table.rows[row_index if row_index < len(table.rows) else -1]
    for cell, text in zip(new_row.cells, cell_texts):
        _set_cell_text_keep_format(cell, text)


def _delete_row(table: Table, row_index: int) -> None:
    tr = table.rows[row_index]._tr
    tr.getparent().remove(tr)


def apply_actions(doc, actions: list[dict]) -> None:
    """Apply pre-validated actions to a python-docx Document, in order."""
    for action in actions:
        table = doc.tables[action["table_index"]]
        kind = action["action"]
        if kind == "add_row":
            _add_row(table, action["row_index"], action["cell_texts"])
        elif kind == "delete_row":
            _delete_row(table, action["row_index"])
        elif kind == "edit_cell":
            cell = table.cell(action["row_index"], action["col_index"])
            _set_cell_text_keep_format(cell, action["new_text"])


def apply_actions_to_file(doc_path: Path, actions: list[dict]) -> None:
    """Open *doc_path*, apply actions, save in place."""
    if not actions:
        return
    from docx import Document

    doc = Document(str(doc_path))
    apply_actions(doc, actions)
    doc.save(str(doc_path))


def describe_action(action: dict) -> str:
    """One-line human-readable summary of an action (for logs / UI)."""
    kind = action.get("action")
    ti = action.get("table_index")
    ri = action.get("row_index")
    if kind == "add_row":
        cells = " | ".join(action.get("cell_texts") or [])
        return f"add_row T{ti} at row {ri}: {cells}"
    if kind == "delete_row":
        return f"delete_row T{ti} row {ri} (\"{action.get('row_text_hint', '')}\")"
    if kind == "edit_cell":
        return f"edit_cell T{ti}[{ri}][{action.get('col_index')}] -> \"{action.get('new_text', '')}\""
    return f"unknown action {kind!r}"


# ── requirement ("list") tables ─────────────────────────────────────
#
# A docx table whose data rows consist ONLY of tailor-placeholder cells (one
# {{ key }} token per cell, every cell) is a requirement table: the cover-
# letter LLM writes its rows as a free-length list instead of filling a fixed
# grid. The router fills the existing placeholder rows through the normal
# render (tokens), then this module adds rows (cloned from the last block row,
# so formatting carries over) or deletes surplus ones. An empty list removes
# the whole table.

# KNOB-MIRROR delimiters: a requirement-table cell is exactly one {{ key }} token
_SINGLE_TOKEN_RE = re.compile(r"^\s*\{\{\s*([A-Za-z0-9_]+)\s*\}\}\s*$")


def find_list_tables(state: list[dict], tailor_keys: set[str]) -> list[dict]:
    """Detect requirement tables in a template's table *state*.

    Returns ``[{id, table_index, first_row, last_row, cols, header,
    cell_keys}]`` where rows first_row..last_row (inclusive) form the first
    contiguous block of all-placeholder rows, ``cell_keys[r][c]`` is the key in
    that block cell and ``header`` holds the text of the rows above the block.
    """
    found: list[dict] = []
    for t in state:
        block: list[int] = []
        keys: list[list[str]] = []
        for ri, row in enumerate(t["cells"]):
            row_keys = []
            for cell in row:
                m = _SINGLE_TOKEN_RE.match(cell["text"] or "")
                if not m or m.group(1) not in tailor_keys:
                    row_keys = []
                    break
                row_keys.append(m.group(1))
            if row_keys and len(set(row_keys)) == len(row_keys):
                if block and ri != block[-1] + 1:
                    break  # only the first contiguous block
                block.append(ri)
                keys.append(row_keys)
            elif block:
                break
        if not block:
            continue
        ti = t["table_index"]
        found.append({
            "id": f"T{ti}",
            "table_index": ti,
            "first_row": block[0],
            "last_row": block[-1],
            "cols": t["cols"],
            "header": [[c["text"] for c in t["cells"][ri]] for ri in range(block[0])],
            "cell_keys": keys,
        })
    return found


def list_table_context(lt: dict, rows: list[list[str]]) -> dict:
    """Template context for *lt*'s placeholder cells: the first rows fill the
    existing block; block rows without a matching list row render empty (they
    are deleted afterwards by ``apply_list_tables``)."""
    ctx: dict = {}
    for ri, row_keys in enumerate(lt["cell_keys"]):
        row = rows[ri] if ri < len(rows) else None
        for ci, key in enumerate(row_keys):
            ctx[key] = (row[ci] if row and ci < len(row) else "") if row else ""
    return ctx


def apply_list_tables(doc_path: Path, list_tables: list[dict], rows: dict[str, list[list[str]]]) -> None:
    """After render: add / delete rows (or the whole table) so each requirement
    table holds exactly its list rows. Tables are processed last to first so a
    removed table never shifts the index of one still to do."""
    from docx import Document

    todo = [lt for lt in list_tables if lt["id"] in rows]
    if not todo:
        return
    doc = Document(str(doc_path))
    changed = False
    for lt in sorted(todo, key=lambda x: x["table_index"], reverse=True):
        want = rows[lt["id"]]
        table = doc.tables[lt["table_index"]]
        block_len = lt["last_row"] - lt["first_row"] + 1
        if not want:
            tbl = table._tbl
            tbl.getparent().remove(tbl)
            changed = True
            continue
        if len(want) < block_len:
            for ri in range(lt["last_row"], lt["first_row"] + len(want) - 1, -1):
                _delete_row(table, ri)
            changed = True
        elif len(want) > block_len:
            anchor = table.rows[lt["last_row"]]._tr
            for extra in want[block_len:]:
                new_tr = copy.deepcopy(anchor)
                anchor.addnext(new_tr)
                anchor = new_tr
                new_row = next(r for r in table.rows if r._tr is new_tr)
                for cell, text in zip(new_row.cells, extra):
                    _set_cell_text_keep_format(cell, text)
            changed = True
    if changed:
        doc.save(str(doc_path))
