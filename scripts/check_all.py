"""Run every check in one go and print a summary table.

    python scripts/check_all.py            # everything offline (about 2 minutes)
    python scripts/check_all.py --quick    # Python checks only: no frontend, no sandbox run
    python scripts/check_all.py --live     # also real DeepSeek calls (costs a few cents)
    python scripts/check_all.py -k parsee  # only checks whose name contains "parsee"

Any python can start it; it re-runs itself with the project venv
(scripts/_venv.py). Exit code 1 when any check fails; the failing check's
last output lines are printed under the table.

The "sandbox e2e" check seeds the fixtures into a temporary data folder, runs
a fake-LLM tailor (DOCX with page fitting, Parsee pair, TeX, TXT) plus a cover
letter through the real API, and scans every recorded prompt for the
sessions' sensitive values.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _venv import ROOT, reexec_in_venv  # noqa: E402

FRONTEND = ROOT / "frontend" / "resumate-webapp"

SCRIPTS = [
    "check_placeholder_rebase", "check_resume_entries", "check_session_names",
    "check_page_fit_policy", "check_visual_line_targets", "check_replace_file",
    "check_cover_letter_library", "check_parsee_session", "pipeline_smoke",
]


def _run(cmd: list[str], cwd: Path = ROOT, timeout: int = 900) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    except OSError as exc:
        return 127, str(exc)


def _py_compile() -> tuple[int, str]:
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    files += [str(p.relative_to(ROOT)) for p in (ROOT / "scripts").glob("*.py")]
    files += [str(p.relative_to(ROOT)) for p in (ROOT / "backend").rglob("*.py")
              if "__pycache__" not in p.parts]
    files = sorted({f for f in files if not f.startswith("prototyping")})
    return _run([sys.executable, "-m", "py_compile", *files])


def _sandbox_e2e(live: bool = False) -> tuple[int, str]:
    data = Path(tempfile.mkdtemp(prefix="resumate-sandbox-check-"))
    log: list[str] = []
    try:
        sandbox = [sys.executable, "scripts/sandbox.py", "--data", str(data)]
        steps = [sandbox + ["seed"]]
        if live:
            steps.append(sandbox + ["tailor", "DOCX", "--llm", "deepseek", "--cover-letter"])
        else:
            steps += [
                sandbox + ["tailor", "DOCX", "--cover-letter"],
                sandbox + ["tailor", "Parsee"],
                sandbox + ["tailor", "TeX"],
                sandbox + ["tailor", "TXT", "--pages", "0"],
            ]
        for step in steps:
            code, out = _run(step)
            log.append("$ " + " ".join(step[1:]) + "\n" + out)
            if code != 0:
                return code, "\n".join(log)
            if "Run failed" in out or "render_error=True" in out:
                return 1, "\n".join(log)
        traces = sorted((data / "sessions").glob("*/traces/*.jsonl"))
        if not traces:
            return 1, "\n".join(log) + "\nno traces were written"
        for t in traces:
            code, out = _run([sys.executable, "scripts/trace.py", str(t), "--scan"])
            log.append(out)
            if code != 0:
                return code, "\n".join(log)
        log.append(f"{len(traces)} trace(s) scanned clean")
        return 0, "\n".join(log)
    finally:
        shutil.rmtree(data, ignore_errors=True)


def main() -> int:
    reexec_in_venv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("-k", default="", help="only checks whose name contains this text")
    args = ap.parse_args()

    checks: list[tuple[str, callable]] = [
        ("py_compile", _py_compile),
        ("knobs --check", lambda: _run([sys.executable, "scripts/knobs.py", "--check"])),
    ]
    checks += [(name, (lambda n=name: _run([sys.executable, f"scripts/{n}.py"]))) for name in SCRIPTS]
    if not args.quick:
        npx = shutil.which("npx") or shutil.which("npx.cmd")
        node = shutil.which("node")
        checks.append(("vue-tsc", lambda: _run([npx, "vue-tsc", "-b"], cwd=FRONTEND) if npx
                       else (127, "npx not found")))
        checks.append(("frontend persistence", lambda: _run([node, "--test", "scripts/check_frontend_persistence.cjs"])
                       if node else (127, "node not found")))
        checks.append(("sandbox e2e (fake LLM)", _sandbox_e2e))
    if args.live:
        checks.append(("pipeline_smoke --live (DeepSeek)",
                       lambda: _run([sys.executable, "scripts/pipeline_smoke.py", "--live"])))
        checks.append(("sandbox e2e (DeepSeek)", lambda: _sandbox_e2e(live=True)))
    if args.k:
        checks = [c for c in checks if args.k.lower() in c[0].lower()]

    results = []
    for name, fn in checks:
        print(f"... {name}", flush=True)
        start = time.time()
        code, out = fn()
        results.append((name, code, time.time() - start, out))
        print(f"{'ok  ' if code == 0 else 'FAIL'} {name} ({time.time() - start:.0f}s)", flush=True)

    print("\n" + "-" * 60)
    for name, code, secs, _ in results:
        print(f"{'ok  ' if code == 0 else 'FAIL'}  {name:<36} {secs:>5.0f}s")
    failed = [r for r in results if r[1] != 0]
    for name, code, _, out in failed:
        tail = "\n".join(out.strip().splitlines()[-25:])
        print(f"\n===== {name} (exit {code}) =====\n{tail}")
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
