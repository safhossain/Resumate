"""Render a resume or letter to PNG pages, to look at the real layout.

    python scripts/render_pages.py <file.docx|file.pdf|file.tex|file.txt> [--out DIR] [--dpi 80]
    python scripts/render_pages.py --output <session_id> <output_id> [--data DIR | --real]

Any python can start it (it re-runs itself with the project venv). DOCX goes
through LibreOffice, TeX through pdflatex, then PyMuPDF draws each page. Prints
the page count, the last page's fill and one PNG path per page (default
folder: sandbox/renders/<name>/). Open the PNGs with an image viewer, or
with Claude Code's Read tool.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _venv import ROOT, reexec_in_venv  # noqa: E402


def _to_pdf(src: Path, work: Path) -> Path:
    from backend.parsers_and_generators.page_count_docx import _find_libreoffice, _libreoffice_to_pdf
    from backend.parsers_and_generators.tex_to_pdf import gen_pdf

    suffix = src.suffix.lower()
    if suffix == ".pdf":
        return src
    if suffix in (".docx", ".txt"):
        lo = _find_libreoffice()
        if not lo:
            sys.exit("LibreOffice (soffice) not found on PATH")
        pdf = _libreoffice_to_pdf(src, lo, str(work))
        if not pdf:
            sys.exit(f"LibreOffice could not convert {src}")
        return Path(pdf)
    if suffix == ".tex":
        copy = work / src.name
        shutil.copy2(src, copy)
        pdf = gen_pdf(copy)
        if not pdf:
            sys.exit(f"pdflatex could not build {src}")
        return Path(pdf)
    sys.exit(f"Unsupported file type: {suffix}")


def _output_file(session_id: str, output_id: str, sessions: Path) -> Path:
    data = json.loads((sessions / session_id / "session.json").read_text(encoding="utf-8"))
    for out in data.get("outputs") or []:
        if out.get("output_id") == output_id:
            return Path(out.get("pdf_path") or out["file_path"])
    sys.exit(f"No output {output_id} in session {session_id}")


def main() -> int:
    reexec_in_venv()
    sys.path.insert(0, str(ROOT))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?")
    ap.add_argument("--output", nargs=2, metavar=("SESSION_ID", "OUTPUT_ID"))
    ap.add_argument("--data", default=str(ROOT / "sandbox" / "data"))
    ap.add_argument("--real", action="store_true", help="--output from backend/sessions")
    ap.add_argument("--out", help="folder for the PNGs")
    ap.add_argument("--dpi", type=int, default=80)
    args = ap.parse_args()

    if args.output:
        sessions = ROOT / "backend" / "sessions" if args.real else Path(args.data) / "sessions"
        src = _output_file(*args.output, sessions)
    elif args.file:
        src = Path(args.file)
    else:
        ap.error("give a file or --output SESSION_ID OUTPUT_ID")
    if not src.exists():
        sys.exit(f"Not found: {src}")

    import fitz

    from backend.parsers_and_generators.page_info import get_pdf_page_info

    out_dir = Path(args.out) if args.out else ROOT / "sandbox" / "renders" / src.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = _to_pdf(src, Path(tmp))
        info = get_pdf_page_info(pdf) or {}
        doc = fitz.open(pdf)
        paths = []
        for i, page in enumerate(doc, start=1):
            path = out_dir / f"page-{i}.png"
            page.get_pixmap(dpi=args.dpi).save(path)
            paths.append(path)
        doc.close()
    print(f"{src.name}: pages={info.get('page_count')} "
          f"last_page_fill={round((info.get('last_page_fill_pct') or 0) * 100)}%")
    for p in paths:
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
