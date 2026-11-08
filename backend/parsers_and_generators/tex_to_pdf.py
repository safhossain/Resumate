from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Union
from os import PathLike

# KNOB render.pdflatex: pdflatex command + flags, and the per-run timeout (seconds)
PDFLATEX_FLAGS = ["-halt-on-error", "-file-line-error", "-interaction=nonstopmode"]
PDFLATEX_TIMEOUT_S = 120

# How many error blocks from the .log go into the raised message.
_MAX_LOG_ERRORS = 3

# With -file-line-error, errors look like "./resume.tex:42: Undefined control
# sequence."; some (and all without that flag) start with "! ".
_LOG_ERROR_RE = re.compile(r"^(?:\S*\.tex:\d+: .+|! .+)$")
# TeX's "l.42 \textbf{..." context line that follows an error.
_LOG_CONTEXT_RE = re.compile(r"^l\.\d+ ")


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill *proc* and its children. MiKTeX's ``pdflatex.exe`` is a launcher
    that starts the real engine as a child, so killing only the launcher would
    leave the engine running (and holding files) on Windows."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    else:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def summarize_latex_log(log_text: str, max_errors: int = _MAX_LOG_ERRORS) -> str:
    """The error lines (plus TeX's ``l.N ...`` context line) from a LaTeX log.

    Returns "" when no error line is found.
    """
    lines = log_text.splitlines()
    blocks: list[str] = []
    for i, line in enumerate(lines):
        if not _LOG_ERROR_RE.match(line) or "==> Fatal error occurred" in line:
            continue
        block = [line.strip()[:200]]
        for follow in lines[i + 1 : i + 8]:
            if _LOG_CONTEXT_RE.match(follow):
                block.append(follow.strip()[:200])
                break
        blocks.append("\n".join(block))
        if len(blocks) >= max_errors:
            break
    return "\n".join(blocks)


def _tail(text: str, n: int = 12) -> str:
    return "\n".join(line[:200] for line in text.strip().splitlines()[-n:])


def gen_pdf(tex_file: Union[str, PathLike, Path],
            outdir: Optional[Union[str, PathLike, Path]] = None,
            timeout_s: Optional[float] = None) -> Path:
    """
    Build a PDF from a .tex file using pdflatex, writing the PDF into `outdir`
    (defaults to the .tex file's directory). Returns the destination PDF path.

    Raises ``RuntimeError`` whose message carries the real LaTeX error (the
    ``! ...`` / ``file.tex:N: ...`` lines from the log), or a timeout notice
    after ``timeout_s`` (default ``PDFLATEX_TIMEOUT_S``) with the process tree
    killed, so a hung pdflatex can't hold a webapp run forever.
    """
    tex = Path(tex_file).expanduser()
    if not tex.exists():
        raise FileNotFoundError(f"Input not found: {tex}")

    if tex.suffix.lower() != ".tex":
        raise ValueError(f"Expected a .tex file, got: {tex.name}")

    # Where to place the final PDF
    out_dir = Path(outdir).expanduser() if outdir is not None else tex.parent
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Run LaTeX *from the .tex file's folder* so relative \\input / \\includegraphics work.
    workdir = tex.parent.resolve()
    timeout = PDFLATEX_TIMEOUT_S if timeout_s is None else timeout_s

    # ignore_cleanup_errors: a killed engine can briefly keep a file open (Windows).
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as build_dir:
        build_dir_path = Path(build_dir)
        cmd = [
            "pdflatex",
            *PDFLATEX_FLAGS,
            "-output-directory", str(build_dir_path),
            tex.name,  # only the filename, because we set cwd=workdir
        ]
        # Console output goes to a file, not a pipe: a pipe can block after a
        # timeout kill if a grandchild still holds it open.
        console_path = build_dir_path / "pdflatex-console.txt"
        with open(console_path, "wb") as console:
            try:
                proc = subprocess.Popen(
                    cmd, cwd=workdir, stdout=console, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                )
            except FileNotFoundError:
                raise RuntimeError("pdflatex not found on PATH. Install TeX Live/MiKTeX or add it to PATH.")
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                raise RuntimeError(
                    f"pdflatex timed out after {timeout:g}s and was stopped. "
                    "Common causes: a macro that loops forever, or MiKTeX waiting "
                    "to install a missing package (install it once by compiling "
                    "the .tex by hand, or enable automatic package installs)."
                )

        if returncode != 0:
            log_path = build_dir_path / f"{tex.stem}.log"
            log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
            summary = summarize_latex_log(log_text)
            if not summary:
                console_text = console_path.read_text(encoding="utf-8", errors="replace")
                summary = _tail(log_text or console_text)
            raise RuntimeError(
                f"pdflatex failed (exit code {returncode}).\n{summary}".rstrip()
            )

        src_pdf = build_dir_path / f"{tex.stem}.pdf"
        if not src_pdf.exists():
            raise RuntimeError("Expected PDF was not produced. Check LaTeX errors/warnings.")

        dst_pdf = out_dir / src_pdf.name
        shutil.move(str(src_pdf), str(dst_pdf))
        print(f"PDF generated at {dst_pdf}")
        return dst_pdf

def main() -> None:
    parser = argparse.ArgumentParser(description="Compile a .tex file to PDF using pdflatex.")
    parser.add_argument("-i", "--input", type=Path, required=True,
                        help="Path to the .tex file (relative to your shell's pwd or absolute).")
    parser.add_argument("-o", "--outdir", type=Path, default=None,
                        help="Directory to write the PDF. Defaults to the .tex file's directory.")
    args = parser.parse_args()
    gen_pdf(args.input, args.outdir)

if __name__ == "__main__":
    main()
