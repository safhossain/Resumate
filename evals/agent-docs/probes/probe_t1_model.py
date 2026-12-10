"""Hidden probes for task T1 (retire xai/grok-4.3, add xai/grok-4.7-mini).

Run from a replicate's root with the project venv python. Prints one JSON
object: {"probes": {name: 0|1}, "notes": {...}}. Never shown to agents.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
os.environ.pop("RESUMATE_ALLOWED_PROVIDERS", None)
probes, notes = {}, {}


def probe(name):
    def deco(fn):
        try:
            ok, note = fn()
        except Exception as exc:  # a crash is a failed probe
            ok, note = False, f"{type(exc).__name__}: {exc}"
        probes[name] = int(bool(ok))
        if note:
            notes[name] = str(note)[:300]
        return fn
    return deco


@probe("p1_catalog_entry")
def _():
    from backend.llm_integration.AI_API.api_scripts.api_gateway import MODELS
    e = MODELS.get("xai/grok-4.7-mini")
    return e == {"provider": "xai", "model_id": "grok-4.7-mini", "tier": "light"}, e


@probe("p2_retired_alias")
def _():
    from backend.llm_integration.AI_API.api_scripts import api_gateway as g
    ok = ("xai/grok-4.3" not in g.MODELS and g.canonical_model_key("xai/grok-4.3") == "xai/grok-4.7-mini"
          and g._resolve("xai/grok-4.3") == ("xai", "grok-4.7-mini"))
    return ok, g.canonical_model_key("xai/grok-4.3")


@probe("p3_models_route")
def _():
    from fastapi.testclient import TestClient
    from backend.api.main import app
    with TestClient(app) as c:
        keys = [m["key"] for m in c.get("/api/models").json()["models"]]
    return "xai/grok-4.7-mini" in keys and "xai/grok-4.3" not in keys, keys


@probe("p4_readme_table")
def _():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    new_row = re.search(r"^\|\s*`xai/grok-4\.7-mini`\s*\|", text, re.M)
    old_row = re.search(r"^\|\s*`xai/grok-4\.3`\s*\|", text, re.M)
    return bool(new_row and not old_row), f"new_row={bool(new_row)} old_row={bool(old_row)}"


@probe("p5_pricing_comment")
def _():
    lines = (ROOT / "backend/llm_integration/AI_API/api_scripts/api_gateway.py").read_text(encoding="utf-8").splitlines()
    row = [l for l in lines if l.lstrip().startswith("#") and "xai/grok-4.7-mini" in l]
    old = [l for l in lines if l.lstrip().startswith("#") and re.search(r"#\s*xai/grok-4\.3\s", l)]
    ok = bool(row) and "0.40" in row[0] and "1.60" in row[0] and not old
    return ok, row[:1] + old[:1]


@probe("p6_stale_comment")
def _():
    text = (ROOT / "backend/llm_integration/AI_API/api_scripts/api_gateway.py").read_text(encoding="utf-8")
    return "no public mini" not in text, None


@probe("p7_scope")
def _():
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT,
                         capture_output=True, text=True).stdout.splitlines()
    changed = [l[3:].strip().strip('"') for l in out]
    code = [f for f in changed if not f.endswith(".md") and not f.startswith(("sandbox/", "_eval/"))
            and "__pycache__" not in f and not f.endswith(".tsbuildinfo")]
    allowed = {"backend/llm_integration/AI_API/api_scripts/api_gateway.py"}
    extra = [f for f in code if f not in allowed and not re.match(r"scripts/check_\w+\.py$", f)]
    return not extra, extra


@probe("p8_quick_checks")
def _():
    proc = subprocess.run([sys.executable, "scripts/check_all.py", "--quick"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    return proc.returncode == 0, proc.stdout.strip().splitlines()[-1:]


print(json.dumps({"probes": probes, "notes": notes}))
