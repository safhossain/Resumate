"""Find the project venv's python (stdlib only, so any python can run it).

Order: $RESUMATE_PYTHON, the first line of .resumate-python at the repo root
(gitignored; each machine writes its own), .venv/ or venv/ in the repo, then
the running interpreter if it can import the backend's dependencies.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POINTER = ROOT / ".resumate-python"


def _candidates() -> list[Path]:
    out: list[Path] = []
    if os.environ.get("RESUMATE_PYTHON"):
        out.append(Path(os.environ["RESUMATE_PYTHON"]))
    if POINTER.exists():
        line = POINTER.read_text(encoding="utf-8").strip().splitlines()
        if line:
            out.append(Path(line[0].strip()))
    for venv in (".venv", "venv"):
        out += [ROOT / venv / "Scripts" / "python.exe", ROOT / venv / "bin" / "python"]
    return out


def _has_deps(python: str) -> bool:
    try:
        return subprocess.run([python, "-c", "import fastapi, docx, fitz"], capture_output=True,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def venv_python() -> str:
    for path in _candidates():
        if path.exists():
            return str(path)
    if _has_deps(sys.executable):
        return sys.executable
    sys.exit(
        "Could not find the project venv's python. Set RESUMATE_PYTHON, or write its path to "
        f"{POINTER} (one line), e.g. C:\\path\\to\\resumate_env\\Scripts\\python.exe"
    )


def in_venv() -> bool:
    """True when the running interpreter is the venv one (or has the deps)."""
    try:
        return Path(sys.executable).resolve() == Path(venv_python()).resolve()
    except SystemExit:
        return False


def reexec_in_venv() -> None:
    """Re-run this script with the venv python unless already running in it."""
    if os.environ.get("_RESUMATE_IN_VENV") == "1" or in_venv():
        return
    env = {**os.environ, "_RESUMATE_IN_VENV": "1"}
    sys.exit(subprocess.call([venv_python(), *sys.argv], env=env))
