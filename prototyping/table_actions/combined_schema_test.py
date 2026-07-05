"""Provider-compatibility check for the FUTURE backend response contract.

In production, table actions will ride on the SAME LLM call that returns
tailored placeholder values (LLM_CALL.build_response_schema: placeholders
object + changes_made). This script merges that shape with ACTIONS_SCHEMA's
actions array into one strict schema and fires a miniature tailoring prompt
at every model in AI_API MODELS, checking that:

1. the call succeeds under each provider's structured-output mechanism,
2. all placeholder keys come back as strings,
3. actions parse and validate against the table state.

Schema complexity is where providers diverge (DeepSeek uses the
schema-in-prompt fallback; OpenAI/xAI enforce strict json_schema), so this
must pass on all models BEFORE the backend port commits to a single-call
design.

Usage: python prototyping/table_actions/combined_schema_test.py [-m MODEL]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from prototyping.table_actions.actions import ACTIONS_SCHEMA, validate_actions  # noqa: E402
from prototyping.table_actions.run_proto import _PROTOCOL_RULES  # noqa: E402

# Miniature stand-ins for a real session's placeholders + one cover-letter table.
FAKE_PLACEHOLDERS = {
    "summary": "Backend developer with 5 years of Python experience.",
    "skills": "Python, FastAPI, PostgreSQL",
    "w1_b1": "Built internal REST services used by 3 teams.",
}

FAKE_TABLE_STATE = [{
    "table_index": 0,
    "rows": 3,
    "cols": 2,
    "cells": [
        [{"text": "What you require", "bold": True, "align": "center"},
         {"text": "My relevant experience", "bold": True, "align": "center"}],
        [{"text": "Python development", "bold": False, "align": "center"},
         {"text": "5 years building backend services", "bold": False, "align": "center"}],
        [{"text": "SQL databases", "bold": False, "align": "center"},
         {"text": "PostgreSQL schema design and tuning", "bold": False, "align": "center"}],
    ],
}]

FAKE_POSTING = """\
Junior Cloud Engineer — we need someone with hands-on AWS experience,
infrastructure-as-code (Terraform), and solid Python scripting. Kubernetes
exposure a plus. You will automate deployments and maintain CI/CD pipelines.
"""


def build_combined_schema(placeholders: dict) -> dict:
    """LLM_CALL.build_response_schema shape + the table-actions array."""
    return {
        "type": "object",
        "properties": {
            "placeholders": {
                "type": "object",
                "properties": {k: {"type": "string"} for k in placeholders},
                "required": list(placeholders.keys()),
                "additionalProperties": False,
            },
            "actions": ACTIONS_SCHEMA["properties"]["actions"],
            "changes_made": {"type": "string"},
        },
        "required": ["placeholders", "actions", "changes_made"],
        "additionalProperties": False,
    }


SYSTEM = f"""\
You are tailoring a resume to a job posting. You must do BOTH of the
following in a single response:

1. PLACEHOLDERS — rewrite each placeholder value to better match the posting
   (keep lengths similar; do not invent obviously false credentials).
2. TABLE ACTIONS — propose 1 to 3 actions on the document's tables to match
   the posting, following the protocol below. Do not touch header rows.

{_PROTOCOL_RULES}
Summarize everything you changed in "changes_made".
"""


def check_model(model: str, ask_json) -> tuple[bool, str]:
    schema = build_combined_schema(FAKE_PLACEHOLDERS)
    prompt = json.dumps({
        "placeholders": FAKE_PLACEHOLDERS,
        "tables": FAKE_TABLE_STATE,
        "job_posting": FAKE_POSTING,
    }, indent=1)

    response = ask_json(model, prompt, schema, system=SYSTEM)

    problems = []
    ph = response.get("placeholders")
    if not isinstance(ph, dict) or set(ph) != set(FAKE_PLACEHOLDERS):
        problems.append(f"placeholder keys wrong: {sorted(ph) if isinstance(ph, dict) else ph!r}")
    elif not all(isinstance(v, str) and v.strip() for v in ph.values()):
        problems.append("placeholder values not all non-empty strings")

    actions = response.get("actions")
    if not isinstance(actions, list) or not actions:
        problems.append(f"actions missing/empty: {actions!r}")
    else:
        validation = validate_actions(actions, FAKE_TABLE_STATE)
        detail = f"{len(validation.valid)} valid, {len(validation.rejected)} rejected action(s)"
        for a, reason in validation.rejected:
            detail += f"\n    REJECT {a.get('action')}: {reason}"
        problems += [] if validation.valid else [f"no valid actions ({detail})"]
        print(f"  actions: {detail}")

    if not isinstance(response.get("changes_made"), str):
        problems.append("changes_made missing")

    if problems:
        return False, "; ".join(problems)
    return True, f"{len(ph)} placeholders + {len(actions)} actions + changes_made"


def main() -> None:
    parser = argparse.ArgumentParser(description="combined placeholders+actions schema check")
    parser.add_argument("-m", "--model", default=None, help="single model (default: all)")
    args = parser.parse_args()

    from backend.llm_integration.AI_API.api_scripts.api_gateway import MODELS, ask_json

    targets = [args.model] if args.model else list(MODELS)
    outcomes: dict[str, str] = {}
    for model in targets:
        print(f"\n=== {model} ===")
        try:
            ok, detail = check_model(model, ask_json)
            outcomes[model] = ("PASS" if ok else "FAIL") + f"  ({detail})"
            print(("OK: " if ok else "FAIL: ") + detail)
        except Exception as exc:
            outcomes[model] = f"ERROR: {exc}"
            print(f"ERROR: {exc}")

    print("\n=== SUMMARY ===")
    for model, outcome in outcomes.items():
        print(f"{model:24} {outcome}")
    sys.exit(0 if all(v.startswith("PASS") for v in outcomes.values()) else 1)


if __name__ == "__main__":
    main()
