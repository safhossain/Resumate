"""CLI experiment: LLM-driven docx table manipulation with verification.

Flow per model:
1. Build (or reuse) test_tables.docx and extract its table state.
2. Send the state to the LLM with instructions to pick RANDOM actions
   (add_row / delete_row / edit_cell) — we don't tell it which; we only
   force the structured-output shape (ACTIONS_SCHEMA, strict-compatible).
3. Validate the returned actions against sequential-semantics bounds.
4. Apply valid actions to a copy of the docx; simulate them on the pure
   state; re-extract from the modified docx and diff against the simulation.
   Match = the action protocol round-trips through real docx XML.

Usage (from repo root):
    python prototyping/table_actions/run_proto.py --dry-run
    python prototyping/table_actions/run_proto.py -m deepseek/chat
    python prototyping/table_actions/run_proto.py --all-models [--repeat 3]
    python prototyping/table_actions/run_proto.py --all-models --tailor posting_1.txt
    python prototyping/table_actions/run_proto.py -m openai/gpt-5.4 --seed-doc  # rebuild docx first

Modes:
- default (random): the LLM is told to pick RANDOM actions — protocol test.
- --tailor POSTING: goal-directed — the LLM tailors the tables to a real job
  posting (the production use case). Same schema, different instructions;
  outputs get a `_tailored` tag so both modes' artifacts coexist.
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import shutil
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from docx import Document  # noqa: E402

from prototyping.table_actions.actions import (  # noqa: E402
    ACTIONS_SCHEMA,
    _sim_apply,
    apply_actions,
    row_hint_text,
    simulate_actions,
    validate_actions,
)
from prototyping.table_actions.make_test_doc import DEFAULT_DOC, build  # noqa: E402
from prototyping.table_actions.table_state import extract_state, states_equal  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "outputs"

# Shared protocol sections (identical in both modes — this IS the contract
# the backend port will reuse).
_PROTOCOL_RULES = """\
ACTIONS (indices are 0-based)
- add_row:    insert a row at row_index (0 <= row_index <= rows; rows means
              append at the end). cell_texts MUST contain exactly one string
              per column of that table (empty strings allowed). Formatting is
              inherited automatically — do not try to control it.
- delete_row: remove the row at row_index (0 <= row_index < rows). Never
              delete the only row of a 1-row table. SAFETY ECHO REQUIRED:
              set row_text_hint to the EXACT current text of the row you are
              deleting — the text of each of its cells, left to right, joined
              with " | " (space, pipe, space; empty cells contribute empty
              strings). The system verifies this echo against the real row
              and refuses to delete on any mismatch.
- edit_cell:  replace the text of the cell at (row_index, col_index) with
              new_text, keeping the cell's formatting.

SEQUENTIAL SEMANTICS (critical)
Actions are applied strictly in the order you list them. Every row_index —
and every delete_row row_text_hint — must be valid for the table AS MODIFIED
by your earlier actions. Example: a 5-row table becomes 6 rows after your
add_row, so a later delete_row on it may use row_index 0..5.

FIELD CONVENTIONS
Every action object carries all fields. For unused fields use: col_index -1,
cell_texts [], new_text "", row_text_hint "". (add_row uses cell_texts;
delete_row uses row_text_hint; edit_cell uses col_index + new_text.)
"""

SYSTEM_PROMPT = f"""\
You are a table-manipulation test agent. You will receive a JSON description of
every table in a Word document: dimensions and, per cell, its text, whether it
is bold, and its justification ("left"/"center"/"right").

TASK
Pick 3 to 6 RANDOM actions to perform on these tables. Randomness matters:
vary which tables you touch, the action kinds, and the row positions between
calls. Spread actions across at least 2 different tables.

{_PROTOCOL_RULES}
Invent plausible short resume-flavored text for any new content. In
"commentary", state in one or two sentences what you chose and why (it's for
the experiment log only).
"""

TAILOR_SYSTEM_PROMPT = f"""\
You are tailoring a candidate's application document to a specific job
posting. You will receive the posting text and a JSON description of every
table in the document: dimensions and, per cell, its text, whether it is
bold, and its justification ("left"/"center"/"right").

TASK
Modify the tables so they speak directly to this posting, using ONLY the
actions below. Typical moves:
- edit_cell to rewrite requirement/evidence text so it matches the posting's
  language and priorities;
- add_row for an important posting requirement the tables don't cover yet
  (requirement in the left column, matching candidate evidence on the right);
- delete_row for rows irrelevant to this posting (prefer deleting weak rows
  over letting tables grow — resumes have page limits).

Do NOT touch header rows (bold first rows that label the columns). Do not
invent obviously false credentials; keep new text short, concrete, and in the
same style as the existing rows. Not every table needs changing — leave
tables alone when they don't relate to the posting.

{_PROTOCOL_RULES}
In "commentary", briefly justify your choices against the posting (for the
experiment log only).
"""


def _load_gateway():
    from backend.llm_integration.AI_API.api_scripts.api_gateway import MODELS, ask_json
    return MODELS, ask_json


def _random_local_actions(pre_state: list[dict], rng: random.Random) -> dict:
    """Offline stand-in for the LLM: random valid actions (for --dry-run).

    Tracks a working state so sequential indices — and delete_row safety
    echoes — are always correct at apply time.
    """
    state = copy.deepcopy(pre_state)
    actions: list[dict] = []
    for _ in range(rng.randint(3, 6)):
        ti = rng.randrange(len(state))
        rows, cols = state[ti]["rows"], state[ti]["cols"]
        kind = rng.choice(["add_row", "delete_row", "edit_cell"])
        if kind == "delete_row" and rows <= 1:
            kind = "add_row"
        if kind == "add_row":
            action = {"action": "add_row", "table_index": ti, "row_index": rng.randint(0, rows),
                      "col_index": -1, "cell_texts": [f"cell {rng.randint(0, 99)}" for _ in range(cols)],
                      "new_text": "", "row_text_hint": ""}
        elif kind == "delete_row":
            ri = rng.randrange(rows)
            action = {"action": "delete_row", "table_index": ti, "row_index": ri,
                      "col_index": -1, "cell_texts": [], "new_text": "",
                      "row_text_hint": row_hint_text(state[ti]["cells"][ri])}
        else:
            action = {"action": "edit_cell", "table_index": ti,
                      "row_index": rng.randrange(rows), "col_index": rng.randrange(cols),
                      "cell_texts": [], "new_text": f"edited {rng.randint(0, 99)}",
                      "row_text_hint": ""}
        _sim_apply(state, action)
        actions.append(action)
    return {"actions": actions, "commentary": "local dry-run generator"}


def _resolve_posting(name: str) -> Path:
    """Bare names resolve against backend/postings_new (same as main.py -p)."""
    p = Path(name)
    if p.exists():
        return p
    candidate = REPO_ROOT / "backend" / "postings_new" / name
    if candidate.exists():
        return candidate
    raise FileNotFoundError(f"posting not found: {name}")


def run_once(
    model: str,
    src_doc: Path,
    *,
    dry_run: bool = False,
    seed: int | None = None,
    posting: Path | None = None,
) -> dict:
    pre_state = extract_state(src_doc)
    posting_text = posting.read_text(encoding="utf-8") if posting else None

    if dry_run:
        response = _random_local_actions(pre_state, random.Random(seed))
    else:
        _models, ask_json = _load_gateway()
        tables_json = json.dumps({"tables": pre_state}, indent=1)
        if posting_text is not None:
            prompt = f"JOB POSTING:\n{posting_text}\n\nDOCUMENT TABLES:\n{tables_json}"
            system = TAILOR_SYSTEM_PROMPT
        else:
            prompt = tables_json
            system = SYSTEM_PROMPT
        # One retry on malformed JSON: providers occasionally emit trailing
        # garbage after the object even under structured output (seen once on
        # openai). The backend port should do the same.
        try:
            response = ask_json(model, prompt, ACTIONS_SCHEMA, system=system)
        except json.JSONDecodeError as exc:
            print(f"  (retrying after malformed JSON response: {exc})")
            response = ask_json(model, prompt, ACTIONS_SCHEMA, system=system)

    proposed = response.get("actions", [])
    validation = validate_actions(proposed, pre_state)

    OUT_DIR.mkdir(exist_ok=True)
    tag = "dry-run" if dry_run else model.replace("/", "_")
    if posting is not None:
        tag += "_tailored"
    out_doc = OUT_DIR / f"modified_{tag}.docx"
    shutil.copy2(src_doc, out_doc)

    doc = Document(str(out_doc))
    apply_actions(doc, validation.valid)
    doc.save(str(out_doc))

    expected = simulate_actions(pre_state, validation.valid)
    actual = extract_state(out_doc)
    diffs = states_equal(expected, actual)

    result = {
        "model": "(dry-run)" if dry_run else model,
        "mode": "tailor" if posting is not None else "random",
        "posting": posting.name if posting is not None else None,
        "commentary": response.get("commentary", ""),
        "proposed": len(proposed),
        "valid": validation.valid,
        "rejected": validation.rejected,
        "diffs": diffs,
        "out_doc": out_doc,
    }
    log_path = OUT_DIR / f"{tag}_actions.txt"
    log_path.write_text(
        _format_actions_log(result, src_doc, pre_state, actual), encoding="utf-8"
    )
    result["log"] = log_path
    return result


def _format_actions_log(
    result: dict, src_doc: Path, pre_state: list[dict], post_state: list[dict]
) -> str:
    """Human-readable record of what the LLM claimed vs what was applied."""
    lines = [
        f"model:    {result['model']}",
        f"mode:     {result['mode']}"
        + (f" (posting: {result['posting']})" if result["posting"] else ""),
        f"run at:   {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"base doc: {src_doc.name}",
        f"output:   {result['out_doc'].name}",
        "",
        f"commentary (LLM): {result['commentary'] or '(none)'}",
        "",
        f"proposed {result['proposed']} action(s); "
        f"{len(result['valid'])} applied, {len(result['rejected'])} rejected",
        "",
        "APPLIED (in order):",
    ]
    if result["valid"]:
        lines += [f"  {i}. {_describe_action(a)}" for i, a in enumerate(result["valid"], 1)]
    else:
        lines.append("  (none)")

    lines += ["", "REJECTED (invalid, skipped):"]
    if result["rejected"]:
        lines += [f"  - {_describe_action(a)}  -- {reason}" for a, reason in result["rejected"]]
    else:
        lines.append("  (none)")

    touched = sorted({a["table_index"] for a in result["valid"]})
    lines += ["", "TABLE DIMENSIONS (rows x cols, before -> after):"]
    for t_pre, t_post in zip(pre_state, post_state):
        ti = t_pre["table_index"]
        mark = "  *" if ti in touched else "   "
        lines.append(
            f"{mark} T{ti}: {t_pre['rows']}x{t_pre['cols']} -> {t_post['rows']}x{t_post['cols']}"
        )

    lines.append("")
    if result["diffs"]:
        lines.append("VERIFY: MISMATCH — final document does not match the simulated actions:")
        lines += [f"  ! {d}" for d in result["diffs"]]
    else:
        lines.append("VERIFY: OK — final document matches the simulated actions exactly")
    lines.append("")
    return "\n".join(lines)


def _describe_action(a: dict) -> str:
    kind = a["action"]
    if kind == "add_row":
        return f"add_row    T{a['table_index']} @row {a['row_index']}  {a['cell_texts']!r}"
    if kind == "delete_row":
        return (f"delete_row T{a['table_index']} @row {a['row_index']}"
                f"  (echo: {a.get('row_text_hint', '')!r})")
    return f"edit_cell  T{a['table_index']} [{a['row_index']}][{a['col_index']}] -> {a['new_text']!r}"


def _report(result: dict) -> bool:
    print(f"\n=== {result['model']} ===")
    if result["commentary"]:
        print(f"commentary: {result['commentary']}")
    print(f"proposed {result['proposed']} action(s), {len(result['valid'])} valid, "
          f"{len(result['rejected'])} rejected")
    for a in result["valid"]:
        print(f"  APPLY  {_describe_action(a)}")
    for a, reason in result["rejected"]:
        print(f"  REJECT {_describe_action(a)}  -- {reason}")
    if result["diffs"]:
        print("VERIFY: MISMATCH between proposed actions and final document:")
        for d in result["diffs"]:
            print(f"  ! {d}")
    else:
        print(f"VERIFY: OK — document matches simulated actions exactly ({result['out_doc'].name})")
    return not result["diffs"] and len(result["valid"]) > 0


def main() -> None:
    parser = argparse.ArgumentParser(description="LLM docx-table manipulation prototype")
    parser.add_argument("-m", "--model", default="deepseek/chat", help="AI_API model key")
    parser.add_argument("--all-models", action="store_true", help="run every model in MODELS")
    parser.add_argument("--tailor", metavar="POSTING", default=None,
                        help="goal-directed mode: tailor tables to this job posting "
                             "(path, or bare name under backend/postings_new)")
    parser.add_argument("--repeat", type=int, default=1,
                        help="with --all-models: runs per model (invalid-rate stats)")
    parser.add_argument("--dry-run", action="store_true",
                        help="no LLM: locally generated random actions (pipeline self-test)")
    parser.add_argument("--seed-doc", action="store_true", help="rebuild test_tables.docx first")
    parser.add_argument("--seed", type=int, default=None, help="rng seed for --dry-run")
    args = parser.parse_args()

    if args.seed_doc or not DEFAULT_DOC.exists():
        build(DEFAULT_DOC)
        print(f"built {DEFAULT_DOC.name}")

    posting = _resolve_posting(args.tailor) if args.tailor else None

    if args.dry_run:
        ok = _report(run_once("(dry-run)", DEFAULT_DOC, dry_run=True, seed=args.seed))
        sys.exit(0 if ok else 1)

    if args.all_models:
        models, _ = _load_gateway()
        outcomes: dict[str, str] = {}
        for model in models:
            passes, proposed, rejected = 0, 0, 0
            error = None
            for _ in range(args.repeat):
                try:
                    result = run_once(model, DEFAULT_DOC, posting=posting)
                    if _report(result):
                        passes += 1
                    proposed += result["proposed"]
                    rejected += len(result["rejected"])
                except Exception as exc:  # keep going: one provider outage shouldn't kill the sweep
                    print(f"\n=== {model} ===\nERROR: {exc}")
                    error = exc
            if error is not None and passes == 0:
                outcomes[model] = f"ERROR: {error}"
            else:
                verdict = "PASS" if passes == args.repeat else "FAIL"
                outcomes[model] = (f"{verdict}  ({passes}/{args.repeat} runs verified, "
                                   f"{rejected}/{proposed} actions rejected)")
        print("\n=== SUMMARY ===")
        for model, outcome in outcomes.items():
            print(f"{model:24} {outcome}")
        sys.exit(0 if all(v.startswith("PASS") for v in outcomes.values()) else 1)

    ok = _report(run_once(args.model, DEFAULT_DOC, posting=posting))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
