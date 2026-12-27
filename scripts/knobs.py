"""Find and check the project's "knobs": settings people commonly ask to change.

How it works
------------
Each setting has ONE source-of-truth tag in code, on the line just above it:

    # KNOB model.default: default LLM for CLI, API fallbacks, webapp dropdown
    DEFAULT_MODEL: str = "claude/opus-5.6"

Copies that must change in lockstep carry a mirror tag:

    // KNOB-MIRROR reserved.keys: must match backend RESERVED_SENSITIVE_KEYS

Tags work in any comment style: ``#``, ``//``, ``/* */`` and ``<!-- -->``.
The tag's description says what the knob controls; a mirror's says why the
copy exists. (An optional docs/KNOBS.md with ``### <id>`` sections is still
read and checked if it exists; the eval in evals/agent-docs removed it.)

Usage (stdlib only, so any Python works; no venv needed)
--------------------------------------------------------
    python scripts/knobs.py                  list every knob with its location
    python scripts/knobs.py timeout          filter by id, description or current value
    python scripts/knobs.py model.default    full detail: source, mirrors, docs entry
    python scripts/knobs.py --check          drift check (exit 1 on problems)

``--check`` verifies that:
  * every knob id has exactly one source tag in code,
  * every mirror tag points at a known knob,
  * code tags and docs/KNOBS.md entries match one-to-one (if that file exists),
  * file paths written in backticks in the agent docs still exist,
  * no tag sits inside a Python string (it would become prompt text).
"""

from __future__ import annotations

import argparse
import io
import re
import sys
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KNOBS_DOC = ROOT / "docs" / "KNOBS.md"

# Where to look for tags, and what to skip.
SCAN_ROOTS = [ROOT / "backend", ROOT / "frontend" / "resumate-webapp"]
SCAN_SUFFIXES = {".py", ".ts", ".vue", ".css", ".html", ".js"}
# Single files outside SCAN_ROOTS that hold knobs (scripts/ as a whole is not
# scanned: knobs.py's own docstring shows tag examples).
SCAN_FILES = [ROOT / "scripts" / "sandbox.py", ROOT / "scripts" / "app.py"]
SKIP_DIRS = {"node_modules", "dist", "__pycache__", "sessions", "outputs", ".git"}

# Docs whose backticked paths must exist (stale paths mislead agents).
PATH_CHECKED_DOCS = [
    ROOT / "AGENTS.md",
    ROOT / "README.md",
    ROOT / "backend" / "README.md",
    ROOT / "frontend" / "resumate-webapp" / "README.md",
]

TAG_RE = re.compile(
    r"(?:#|//|/\*|<!--)\s*KNOB(?P<mirror>-MIRROR)?\s+"
    r"(?P<id>[a-z0-9][a-z0-9_.-]*[a-z0-9])\s*:?\s*(?P<desc>.*?)\s*(?:\*/|-->)?\s*$"
)
DOC_HEADING_RE = re.compile(r"^###\s+([a-z0-9][a-z0-9_.-]*[a-z0-9])\s*$")
DOC_PATH_RE = re.compile(
    r"`((?:backend|frontend|scripts|docs|\.cursor|\.claude)/[^`\s:*]+?)(?::[^`]*)?`"
)


@dataclass
class Tag:
    knob_id: str
    path: Path
    line: int
    desc: str
    mirror: bool
    code: str = ""  # the first code line after the tag (shows the current value)

    @property
    def where(self) -> str:
        return f"{self.path.relative_to(ROOT).as_posix()}:{self.line}"


@dataclass
class Knob:
    knob_id: str
    sources: list[Tag] = field(default_factory=list)
    mirrors: list[Tag] = field(default_factory=list)

    @property
    def desc(self) -> str:
        return self.sources[0].desc if self.sources else ""


def _iter_files():
    for root in SCAN_ROOTS:
        for path in root.rglob("*"):
            if path.suffix not in SCAN_SUFFIXES or not path.is_file():
                continue
            if SKIP_DIRS.intersection(path.relative_to(ROOT).parts):
                continue
            yield path
    yield from (p for p in SCAN_FILES if p.is_file())


def _next_code_line(lines: list[str], start: int) -> str:
    """First non-blank line after *start* that is not itself a comment."""
    for text in lines[start:]:
        s = text.strip()
        if not s or s.startswith(("#", "//", "/*", "*", "<!--")):
            continue
        return s if len(s) <= 140 else s[:137] + "..."
    return ""


def _py_comment_lines(text: str) -> set[int] | None:
    """Line numbers holding a KNOB tag in a real comment (None if untokenizable)."""
    try:
        return {tok.start[0] for tok in tokenize.generate_tokens(io.StringIO(text).readline)
                if tok.type == tokenize.COMMENT and "KNOB" in tok.string}
    except (tokenize.TokenError, SyntaxError):
        return None


STRING_TAGS: list[str] = []  # "path:line" of tags found inside Python strings


def collect_tags() -> list[Tag]:
    tags: list[Tag] = []
    STRING_TAGS.clear()
    for path in _iter_files():
        try:
            raw = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        lines = raw.splitlines()
        comments = _py_comment_lines(raw) if path.suffix == ".py" else None
        for i, text in enumerate(lines):
            if "KNOB" not in text:
                continue
            m = TAG_RE.search(text)
            if not m:
                continue
            if comments is not None and (i + 1) not in comments:
                STRING_TAGS.append(f"{path.relative_to(ROOT).as_posix()}:{i + 1}")
                continue
            tags.append(Tag(
                knob_id=m.group("id"),
                path=path,
                line=i + 1,
                desc=m.group("desc"),
                mirror=bool(m.group("mirror")),
                code=_next_code_line(lines, i + 1),
            ))
    return tags


def build_knobs(tags: list[Tag]) -> dict[str, Knob]:
    knobs: dict[str, Knob] = {}
    for t in tags:
        k = knobs.setdefault(t.knob_id, Knob(t.knob_id))
        (k.mirrors if t.mirror else k.sources).append(t)
    return dict(sorted(knobs.items()))


def doc_sections() -> dict[str, str]:
    """Map knob id -> its docs/KNOBS.md section text (heading excluded)."""
    if not KNOBS_DOC.exists():
        return {}
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in KNOBS_DOC.read_text(encoding="utf-8").splitlines():
        m = DOC_HEADING_RE.match(line)
        if m or line.startswith(("## ", "# ")):
            if current:
                sections[current] = "\n".join(buf).strip()
            current, buf = (m.group(1) if m else None), []
            continue
        if current:
            buf.append(line)
    if current:
        sections[current] = "\n".join(buf).strip()
    return sections


# ── commands ────────────────────────────────────────────────────────


def cmd_list(knobs: dict[str, Knob], query: str | None) -> int:
    q = (query or "").lower()

    def matches(k: Knob) -> bool:
        # Search ids, descriptions and the tagged code lines, so a request
        # phrased by value ("the 120 s timeout", "sonnet") finds its knob too.
        haystack = [k.knob_id, k.desc] + [t.code for t in k.sources + k.mirrors]
        return any(q in h.lower() for h in haystack)

    shown = [k for k in knobs.values() if not q or matches(k)]
    if not shown:
        print(f"No knob matches {query!r}. Try a shorter word, or run with no argument.")
        return 1
    width = max(len(k.knob_id) for k in shown)
    for k in shown:
        where = k.sources[0].where if k.sources else "(no source tag!)"
        extra = f"  +{len(k.mirrors)} mirror(s)" if k.mirrors else ""
        print(f"{k.knob_id:<{width}}  {where}{extra}")
        if k.desc:
            print(f"{'':<{width}}  {k.desc}")
    if len(shown) > 1:
        print(f"\n{len(shown)} knob(s). Pass an exact id for full detail.")
    return 0


def cmd_show(knob: Knob, sections: dict[str, str]) -> int:
    print(f"{knob.knob_id}: {knob.desc}\n")
    for t in knob.sources:
        print(f"  SOURCE  {t.where}")
        if t.code:
            print(f"          {t.code}")
    for t in knob.mirrors:
        print(f"  MIRROR  {t.where}  {t.desc}")
        if t.code:
            print(f"          {t.code}")
    section = sections.get(knob.knob_id)
    if section:
        print("\n--- docs/KNOBS.md " + "-" * 40)
        print(section)
    return 0


def _gitignored(rel: str) -> bool:
    import subprocess
    try:
        return subprocess.run(["git", "check-ignore", "-q", "--no-index", rel], cwd=ROOT).returncode == 0
    except OSError:
        return False


def cmd_check(knobs: dict[str, Knob], sections: dict[str, str]) -> int:
    problems: list[str] = []
    for k in knobs.values():
        if not k.sources:
            where = ", ".join(t.where for t in k.mirrors)
            problems.append(f"{k.knob_id}: mirror tag(s) but no source tag ({where})")
        elif len(k.sources) > 1:
            where = ", ".join(t.where for t in k.sources)
            problems.append(f"{k.knob_id}: more than one source tag ({where}); use KNOB-MIRROR for copies")
        if KNOBS_DOC.exists() and k.knob_id not in sections:  # optional doc
            problems.append(f"{k.knob_id}: tagged in code but has no '### {k.knob_id}' entry in docs/KNOBS.md")
    for knob_id in sections:
        if knob_id not in knobs:
            problems.append(f"{knob_id}: documented in docs/KNOBS.md but no KNOB tag found in code")
    for where in STRING_TAGS:
        problems.append(f"{where}: KNOB tag inside a Python string; it would become prompt text")
    for doc in PATH_CHECKED_DOCS:
        if not doc.exists():
            continue
        for n, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            for m in DOC_PATH_RE.finditer(line):
                # Gitignored paths (personal data folders) exist only on some machines.
                if not (ROOT / m.group(1)).exists() and not _gitignored(m.group(1)):
                    rel = doc.relative_to(ROOT).as_posix()
                    problems.append(f"{rel}:{n}: path does not exist: {m.group(1)}")
    if problems:
        print("Knob check FAILED:")
        for p in problems:
            print(f"  - {p}")
        return 1
    n_mirrors = sum(len(k.mirrors) for k in knobs.values())
    print(f"Knob check OK: {len(knobs)} knobs, {n_mirrors} mirrors, docs in sync.")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Find where to change common settings, and check docs/code drift.",
    )
    parser.add_argument("query", nargs="?", help="knob id, or a word to filter by")
    parser.add_argument("--check", action="store_true", help="verify tags and docs are in sync")
    args = parser.parse_args()

    knobs = build_knobs(collect_tags())
    sections = doc_sections()
    if args.check:
        return cmd_check(knobs, sections)
    if args.query and args.query in knobs:
        return cmd_show(knobs[args.query], sections)
    return cmd_list(knobs, args.query)


if __name__ == "__main__":
    sys.exit(main())
