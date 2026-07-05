"""Table-action protocol: schema, docx application, and pure simulation.

The three pieces MUST stay in lockstep — that's the whole experiment:

- ACTIONS_SCHEMA   what the LLM is forced to emit (strict-mode compatible:
                   every property required, additionalProperties false, no
                   anyOf/oneOf unions — a single flat action object with
                   sentinel values for unused fields, because provider
                   support for schema unions is uneven across our MODELS).
- apply_actions()  mutates a real docx via python-docx / XML.
- simulate_actions() applies the same semantics to the pure state dicts from
                   table_state.py. Verification = simulate(pre_state) ==
                   extract(modified docx).

Action semantics (sequential: each action sees the state left by the
previous one; row/col indices are 0-based):

- add_row    insert a new row so it lands at ``row_index`` (0..rows allowed;
             rows == append). ``cell_texts`` must have exactly one string per
             column. Formatting policy: the new row clones the formatting
             (bold, alignment, cell properties) of a template row — the row
             currently at ``row_index`` (or the last row when appending),
             EXCEPT when that template would be row 0 of a multi-row table,
             where row 1 is used instead so header styling (bold/centered
             first row) is not copied onto data rows.
- delete_row remove the row at ``row_index``. SAFETY ECHO: ``row_text_hint``
             must contain the row's current text — cell texts joined by
             " | " — as the LLM believes it to be. The applier verifies the
             hint against the actual row and REJECTS on mismatch, so index
             confusion can never silently delete the wrong row (the worst
             realistic failure for a resume document).
- edit_cell  replace the text of cell (``row_index``, ``col_index``) with
             ``new_text``, preserving the cell's formatting.

Sentinel conventions for unused fields: col_index = -1, cell_texts = [],
new_text = "", row_text_hint = "".
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from docx.table import Table

ACTION_TYPES = ["add_row", "delete_row", "edit_cell"]

# Separator for delete_row's row_text_hint (cell texts joined left-to-right).
ROW_HINT_SEP = " | "

ACTIONS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "actions": {
            "type": "array",
            "items": {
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
            },
        },
        "commentary": {"type": "string"},
    },
    "required": ["actions", "commentary"],
    "additionalProperties": False,
}


@dataclass
class ValidationResult:
    valid: list[dict] = field(default_factory=list)
    rejected: list[tuple[dict, str]] = field(default_factory=list)  # (action, reason)


def row_hint_text(state_row: list[dict]) -> str:
    """The canonical row echo the LLM must supply for delete_row."""
    return ROW_HINT_SEP.join(cell["text"] for cell in state_row)


# ── shared single-action simulation (pure state) ───────────────────


def _template_row_index(row_index: int, rows: int) -> int:
    """Formatting-clone source for add_row (see module docstring)."""
    src = min(row_index, rows - 1)
    if src == 0 and rows > 1:
        src = 1
    return src


def _sim_apply(state: list[dict], action: dict) -> None:
    """Apply one action to pure state IN PLACE — the semantics oracle.

    Used both by validate_actions (to track the evolving state that
    sequential bounds/hints are checked against) and simulate_actions
    (to compute the expected final document state).
    """
    t = state[action["table_index"]]
    kind = action["action"]

    if kind == "add_row":
        ri = action["row_index"]
        src = t["cells"][_template_row_index(ri, t["rows"])]
        new_row = []
        for src_cell, text in zip(src, action["cell_texts"]):
            new_row.append({
                "text": text,
                # empty text -> no runs -> extractor reports bold False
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


def simulate_actions(pre_state: list[dict], actions: list[dict]) -> list[dict]:
    """Expected post-state: same semantics as apply_actions, on plain dicts."""
    state = copy.deepcopy(pre_state)
    for action in actions:
        _sim_apply(state, action)
    return state


# ── validation ─────────────────────────────────────────────────────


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
        return None

    if kind == "delete_row":
        if not isinstance(ri, int) or not (0 <= ri < rows):
            return f"delete_row row_index {ri!r} out of range 0..{rows - 1} for T{ti}"
        if rows == 1:
            return f"delete_row would leave T{ti} with zero rows"
        actual = row_hint_text(state[ti]["cells"][ri])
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
        return None

    return f"unknown action {kind!r}"


def validate_actions(actions: list[dict], pre_state: list[dict]) -> ValidationResult:
    """Split actions into valid/rejected under sequential semantics.

    Bounds AND delete-row safety echoes are checked against a working state
    that evolves as valid actions are (virtually) applied — so an action's
    indices/hint must be correct for the table as modified by the actions
    before it. Rejected actions are skipped entirely (not applied, not
    simulated), so a bad action doesn't desync apply vs simulate for the
    ones after it.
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
