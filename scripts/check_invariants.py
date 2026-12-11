"""Mechanical checks for rules that used to live only as prose in AGENTS.md.

    python scripts/check_invariants.py        # exit 1 and one line per violation

Each rule below names the bug it prevents. Static rules parse the tracked
Python (prototyping/ excluded); the cold-start rule imports the app in the
project venv. Runtime rules that need a real call shape (strict JSON schemas,
unfilled @@SLOT@@ markers) are enforced in ``api_gateway._call`` instead, and
the sandbox e2e in check_all.py fails on an unclassified LLM stage.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _venv import ROOT, reexec_in_venv  # noqa: E402

PROVIDER_SDKS = ("anthropic", "openai", "google.genai", "google.generativeai")
GATEWAY = "backend/llm_integration/AI_API/api_scripts/api_gateway.py"
SESSION_STORE = "backend/api/session_store.py"
MOD_DEG = "backend/llm_integration/mod_deg_examples.py"
RUNS = "backend/api/runs.py"
# Routes that do no disk or subprocess work and may stay async.
ASYNC_ROUTE_ALLOWLIST = {"health", "list_models"}
ROUTE_DECORATOR_OWNERS = {"router", "app"}
ROUTE_METHODS = {"get", "post", "put", "patch", "delete"}


def _py_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    return [ROOT / f for f in out if not f.startswith("prototyping/")]


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def _const_str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def check_utf8_io(path: Path, tree: ast.AST) -> list[str]:
    """Text I/O must name encoding="utf-8": Windows defaults to cp1252 and
    breaks on curly quotes and dashes."""
    bad = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        kw = {k.arg for k in n.keywords}
        if "encoding" in kw:
            continue
        fn = n.func
        mode = None
        if isinstance(fn, ast.Name) and fn.id == "open":
            mode = _const_str(n.args[1]) if len(n.args) > 1 else None
            mode = next((_const_str(k.value) for k in n.keywords if k.arg == "mode"), mode)
            if not (mode and "b" in mode):
                bad.append(f"{_rel(path)}:{n.lineno}: open() in text mode without encoding=")
        elif isinstance(fn, ast.Attribute) and fn.attr in ("read_text", "write_text"):
            positional_encoding = len(n.args) >= (1 if fn.attr == "read_text" else 2)
            if not positional_encoding:
                bad.append(f"{_rel(path)}:{n.lineno}: .{fn.attr}() without encoding=")
        elif isinstance(fn, ast.Attribute) and fn.attr == "open":
            owner = fn.value.id if isinstance(fn.value, ast.Name) else ""
            if owner in ("fitz", "zipfile", "Image", "tarfile", "os"):
                continue
            mode = _const_str(n.args[0]) if n.args else None
            mode = next((_const_str(k.value) for k in n.keywords if k.arg == "mode"), mode)
            if mode is None and n.args:  # first arg is not a mode string: not Path.open
                continue
            if not (mode and "b" in mode):
                bad.append(f"{_rel(path)}:{n.lineno}: Path.open() in text mode without encoding=")
    return bad


def _imported_modules(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        mods = [node.module]
        if node.module == "google":  # from google import genai
            mods += [f"google.{a.name}" for a in node.names]
        return mods
    return []


def check_provider_sdks(path: Path, tree: ast.AST) -> list[str]:
    """Provider SDKs are imported only inside api_gateway.py handler functions:
    every call must go through ask/ask_json (fake/replay mode, provider
    allowlist, run trace), and module-level imports triple cold start."""
    bad = []
    rel = _rel(path)
    module_level = {id(n) for n in tree.body} if isinstance(tree, ast.Module) else set()
    for n in ast.walk(tree):
        for mod in _imported_modules(n):
            if not any(mod == s or mod.startswith(s + ".") for s in PROVIDER_SDKS):
                continue
            if rel != GATEWAY:
                bad.append(f"{rel}:{n.lineno}: imports provider SDK {mod!r}; call api_gateway.ask/ask_json instead")
            elif id(n) in module_level:
                bad.append(f"{rel}:{n.lineno}: module-level import of {mod!r}; import it inside the handler")
    return bad


def check_async_routes(path: Path, tree: ast.AST) -> list[str]:
    """FastAPI runs plain-def routes on a worker thread; an async route that
    touches disk or a subprocess freezes every other request."""
    bad = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.AsyncFunctionDef) or n.name in ASYNC_ROUTE_ALLOWLIST:
            continue
        for d in n.decorator_list:
            f = d.func if isinstance(d, ast.Call) else d
            if (isinstance(f, ast.Attribute) and f.attr in ROUTE_METHODS
                    and isinstance(f.value, ast.Name) and f.value.id in ROUTE_DECORATOR_OWNERS):
                bad.append(f"{_rel(path)}:{n.lineno}: route {n.name!r} is async def; use plain def "
                           f"(or add it to ASYNC_ROUTE_ALLOWLIST if it never blocks)")
    return bad


def check_session_store_only(path: Path, tree: ast.AST) -> list[str]:
    """session.json is read and written only by session_store.py (per-session
    lock, atomic writes, cover-letter merge/split)."""
    if _rel(path) == SESSION_STORE or not _rel(path).startswith("backend/"):
        return []
    docstrings = {id(b.body[0].value) for b in ast.walk(tree)
                  if isinstance(b, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and b.body and isinstance(b.body[0], ast.Expr)}
    return [f"{_rel(path)}:{n.lineno}: names 'session.json'; go through backend/api/session_store.py"
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings
            and "session.json" in n.value]


def check_mod_deg_braces(path: Path, tree: ast.AST) -> list[str]:
    """The mod_deg rubric text is spliced into prompts; keep it brace-free."""
    if _rel(path) != MOD_DEG:
        return []
    return [f"{_rel(path)}:{n.lineno}: string contains a brace"
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and ("{" in n.value or "}" in n.value)
            and n.lineno > 26]  # the module docstring explains the rule


def check_run_cancelled(path: Path, tree: ast.AST) -> list[str]:
    """RunCancelled must be a BaseException so `except Exception` never
    swallows a cancel."""
    if _rel(path) != RUNS:
        return []
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and n.name == "RunCancelled":
            bases = [b.id for b in n.bases if isinstance(b, ast.Name)]
            return [] if bases == ["BaseException"] else [
                f"{_rel(path)}:{n.lineno}: RunCancelled must subclass BaseException only"]
    return [f"{_rel(path)}: class RunCancelled not found"]


def check_payload_repr(path: Path, tree: ast.AST) -> list[str]:
    """LLM user prompts are real JSON (LLM_CALL.payload_json), never a Python
    repr of the payload."""
    if not _rel(path).startswith("backend/llm_integration/"):
        return []
    bad = []
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("str", "repr")
                and n.args and isinstance(n.args[0], ast.Name) and "payload" in n.args[0].id):
            bad.append(f"{_rel(path)}:{n.lineno}: {n.func.id}({n.args[0].id}); use payload_json()")
    return bad


STATIC_CHECKS = [check_utf8_io, check_provider_sdks, check_async_routes, check_session_store_only,
                 check_mod_deg_braces, check_run_cancelled, check_payload_repr]


DOC_LINK_SUFFIXES = (".py", ".ts", ".vue", ".cjs", ".md", ".mdc", ".json", ".txt")
DOCS_REF = re.compile(r"(?<![\w./-])docs/[\w.-]+\.md\b")
MD_LINK = re.compile(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)")


def check_doc_pointers() -> list[str]:
    """A pointer to a doc that no longer exists sends the next reader (or
    agent) looking for text that is gone. Historical records under evals/ and
    prototyping/ may name removed files."""
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    bad = []
    for rel in out:
        if not rel.endswith(DOC_LINK_SUFFIXES) or rel.startswith(("evals/", "prototyping/")):
            continue
        path = ROOT / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for m in DOCS_REF.finditer(line):
                if not (ROOT / m.group(0)).exists() and m.group(0) != "docs/KNOBS.md":
                    bad.append(f"{rel}:{n}: points at missing {m.group(0)}")
            if rel.endswith((".md", ".mdc")):
                for m in MD_LINK.finditer(line):
                    if "://" not in m.group(1) and not (path.parent / m.group(1)).exists():
                        bad.append(f"{rel}:{n}: link to missing {m.group(1)}")
    return bad


def check_cold_start() -> list[str]:
    """Importing the API must not import any provider SDK."""
    code = ("import sys; import backend.api.main; "
            f"print(','.join(m for m in {PROVIDER_SDKS!r} if m in sys.modules))")
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        return [f"importing backend.api.main failed: {proc.stderr.strip().splitlines()[-1:]}"]
    loaded = proc.stdout.strip()
    return [f"importing backend.api.main loads provider SDK(s): {loaded}"] if loaded else []


def main() -> int:
    reexec_in_venv()
    problems: list[str] = []
    files = _py_files()
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            problems.append(f"{_rel(path)}:{exc.lineno}: syntax error")
            continue
        for check in STATIC_CHECKS:
            problems += check(path, tree)
    problems += check_doc_pointers()
    problems += check_cold_start()
    if problems:
        print("Invariant check FAILED:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(f"Invariant check OK: {len(STATIC_CHECKS)} static rules over {len(files)} files, doc pointers, cold start clean.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
