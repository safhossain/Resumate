"""Conservative, local-only deletion boundaries from a run's resume template.

Only explicit list items consisting of one editable token can be removed.
Unknown structure stays editable, but cannot be deleted. Policy descriptors
contain keys/counts only, never headings or other template text.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable
from xml.etree import ElementTree
from zipfile import ZipFile

from backend.constants import REMOVE_SENTINEL


_DOCX_TOKEN = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
_TEX_TOKEN = re.compile(r"\(\(\(\s*([A-Za-z0-9_]+)\s*\)\)\)")
_LITERAL_BULLET = re.compile(r"^\s*[•‣◦▪●*-]\s+")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class EntryGroup:
    id: str
    bullet_keys: tuple[str, ...] = ()
    fixed_bullet_count: int = 0


@dataclass(frozen=True)
class RemovalPolicy:
    groups: tuple[EntryGroup, ...] = ()
    removable_keys: frozenset[str] = frozenset()

    def as_dict(self) -> dict:
        """Safe to include in a prompt: no source text or sensitive values."""
        return {
            "groups": [
                {"id": group.id, "bullet_keys": list(group.bullet_keys),
                 "fixed_bullet_count": group.fixed_bullet_count}
                for group in self.groups
            ],
            "removable_keys": sorted(self.removable_keys),
        }


def _policy(groups: list[list[tuple[str | None, bool]]], occurrences: Counter) -> RemovalPolicy:
    eligible = Counter(key for group in groups for key, _fixed in group if key is not None)
    # A reused key must be safe at EVERY occurrence, not just its list slot.
    removable = frozenset(key for key, count in eligible.items() if count == occurrences[key])
    result = []
    for group in groups:
        keys = tuple(dict.fromkeys(key for key, _ in group if key in removable))
        if keys:
            result.append(EntryGroup(f"entry_{len(result) + 1}", keys, sum(fixed for _, fixed in group)))
    return RemovalPolicy(tuple(result), removable)


def _item(text: str, token: re.Pattern, editable: set[str], *, tex: bool = False) -> tuple[str | None, bool]:
    # TEX sentinel cleanup requires no whitespace outside the placeholder.
    match = token.fullmatch(text if tex else text.strip())
    if match and match.group(1) in editable:
        return match.group(1), False
    # Even literal words beside a token cannot guarantee a surviving bullet:
    # an older DOCX output may already have removed this entire paragraph
    # because that token's value contained a sentinel.
    if token.search(text) or REMOVE_SENTINEL in text:
        return None, False
    literal = text
    # Arbitrary TeX commands cannot be evaluated safely here. Undercounting
    # fixed bullets only makes deletion more conservative.
    fixed = any(ch.isalpha() for ch in literal) and (not tex or "\\" not in literal)
    return None, fixed


def _docx_policy(path: Path, editable: set[str]) -> RemovalPolicy:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from backend.parsers_and_generators.docx_structure import iter_unique_cells

    doc = Document(str(path))
    occurrences: Counter = Counter()
    # Include hidden regions too: a key reused outside a safe body/cell slot
    # must never turn into a sentinel in a header, footer or text box.
    with ZipFile(path) as archive:
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                root = ElementTree.fromstring(archive.read(name))
                text = "".join(node.text or "" for node in root.iter(_W + "t"))
                occurrences.update(_DOCX_TOKEN.findall(text))

    numbering = {}
    try:
        root = doc.part.numbering_part.element
        abstracts = {node.get(_W + "abstractNumId"): node for node in root.findall(_W + "abstractNum")}
        for num in root.findall(_W + "num"):
            abstract_id = num.find(_W + "abstractNumId")
            abstract = abstracts.get(abstract_id.get(_W + "val")) if abstract_id is not None else None
            if abstract is None:
                continue
            for level in abstract.findall(_W + "lvl"):
                fmt = level.find(_W + "numFmt")
                if fmt is not None and fmt.get(_W + "val") == "bullet":
                    numbering[(num.get(_W + "numId"), level.get(_W + "ilvl", "0"))] = True
            # An explicit level override may change a bullet into numbering.
            for override in num.findall(_W + "lvlOverride"):
                level = override.find(_W + "lvl")
                fmt = level.find(_W + "numFmt") if level is not None else None
                if fmt is not None:
                    numbering[(num.get(_W + "numId"), override.get(_W + "ilvl", "0"))] = fmt.get(_W + "val") == "bullet"
    except (KeyError, AttributeError):
        pass  # Literal bullet markers can still establish lists.

    def bullet(para):
        if _LITERAL_BULLET.match(para.text):
            return ("literal", "0"), _LITERAL_BULLET.sub("", para.text, count=1)
        # Word stores built-in List Bullet numbering on its style. Resolve
        # base styles as well as direct paragraph properties.
        properties = [para._p.find(_W + "pPr")]
        style, seen = para.style, set()
        while style is not None and style.style_id not in seen:
            seen.add(style.style_id)
            if (style.name or "").lower().startswith("heading"):
                return None, para.text
            properties.append(style.element.find(_W + "pPr"))
            style = style.base_style
        num_id = level = None
        for props in properties:
            num = props.find(_W + "numPr") if props is not None else None
            if num is None:
                continue
            ident, depth = num.find(_W + "numId"), num.find(_W + "ilvl")
            if num_id is None and ident is not None:
                num_id = ident.get(_W + "val")
            if level is None and depth is not None:
                level = depth.get(_W + "val")
        signature = (num_id, level or "0")
        return (signature if numbering.get(signature, False) else None), para.text

    groups = []

    def walk(blocks, *, allow_tables=True):
        current, signature = [], None

        def flush():
            nonlocal current
            if current:
                groups.append(current)
                current = []

        for block in blocks:
            if isinstance(block, Paragraph):
                kind, text = bullet(block)
                if kind is None or kind != signature:
                    flush()
                signature = kind
                if kind is not None:
                    current.append(_item(text, _DOCX_TOKEN, editable))
            elif isinstance(block, Table):
                flush()
                signature = None
                # Match the renderer: it removes sentinel paragraphs from
                # body/immediate table cells, not from nested tables.
                if allow_tables:
                    for _row, _col, cell in iter_unique_cells(block):
                        walk(cell.iter_inner_content(), allow_tables=False)
        flush()

    walk(doc.iter_inner_content())
    return _policy(groups, occurrences)


_TEX_MARKER = re.compile(
    r"\\(?P<macro>resumeItemListStart|resumeItemListEnd)\b"
    r"|\\(?P<environment>begin|end)\s*\{(?P<name>itemize|enumerate)\}"
    r"|\\(?P<bullet>resumeItem)\s*(?=\{)"
    r"|\\(?P<item>item)\b"
)


def _without_comments(text: str) -> str:
    lines = []
    for line in text.splitlines(keepends=True):
        for index, char in enumerate(line):
            if char == "%":
                slashes, pos = 0, index - 1
                while pos >= 0 and line[pos] == "\\":
                    slashes += 1
                    pos -= 1
                if slashes % 2 == 0:
                    line = line[:index] + "\n"
                    break
        lines.append(line)
    return "".join(lines)


def _brace_argument(text: str, start: int) -> tuple[str, int]:
    depth, pos = 1, start + 1
    while pos < len(text):
        char = text[pos]
        if char == "\\" and pos + 1 < len(text) and text[pos + 1] in "{}\\":
            pos += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:pos], pos + 1
        pos += 1
    raise ValueError("Unbalanced list item")


def _tex_policy(path: Path, editable: set[str]) -> RemovalPolicy:
    text = _without_comments(path.read_text(encoding="utf-8"))
    occurrences = Counter(_TEX_TOKEN.findall(text))
    document = re.search(r"\\begin\s*\{document\}", text)
    if document:
        end = re.search(r"\\end\s*\{document\}", text[document.end():])
        if end is None:
            return RemovalPolicy()
        text = text[document.end():document.end() + end.start()]
    # Definitions in a fragment/body would otherwise look like real lists.
    if re.search(r"\\(?:newcommand|renewcommand|providecommand|def)\b", text):
        return RemovalPolicy()

    groups, stack = [], []
    pos = 0

    def flush(scope):
        if scope["items"]:
            groups.append(scope["items"])
            scope["items"] = []

    while match := _TEX_MARKER.search(text, pos):
        if stack and text[stack[-1]["end"]:match.start()].strip():
            # An unknown heading/macro between bullets may start another
            # entry. Split instead of guessing that both belong together.
            flush(stack[-1])
        pos = match.end()
        macro, environment = match.group("macro"), match.group("environment")
        if macro == "resumeItemListStart" or environment == "begin":
            if stack:
                flush(stack[-1])
            stack.append({"kind": "macro" if macro else match.group("name"), "items": [], "end": pos})
        elif macro == "resumeItemListEnd" or environment == "end":
            kind = "macro" if macro else match.group("name")
            if not stack or stack[-1]["kind"] != kind:
                return RemovalPolicy()
            flush(stack.pop())
            if stack:
                stack[-1]["end"] = pos
        elif match.group("bullet"):
            content, pos = _brace_argument(text, pos)
            if stack:
                stack[-1]["items"].append(_item(content, _TEX_TOKEN, editable, tex=True))
                stack[-1]["end"] = pos
        elif match.group("item"):
            # Standard \item placeholders cannot be deleted by today's
            # renderer. Plain fixed \item text can still keep an entry alive.
            following = _TEX_MARKER.search(text, pos)
            end = following.start() if following else len(text)
            content = text[pos:end].strip()
            fixed = not content.startswith("[") and _item(content, _TEX_TOKEN, set(), tex=True)[1]
            if stack:
                stack[-1]["items"].append((None, fixed))
                stack[-1]["end"] = end
            pos = end
    if stack:
        return RemovalPolicy()
    return _policy(groups, occurrences)


def build_removal_policy(template_path: Path | str, file_format: str, editable_keys: Iterable[str]) -> RemovalPolicy:
    """Read a snapshot locally; unreadable/unsupported templates permit no deletion."""
    try:
        path, editable = Path(template_path), set(editable_keys)
        if file_format in {"doc", "docx"}:
            return _docx_policy(path, editable)
        if file_format == "tex":
            return _tex_policy(path, editable)
    except Exception:
        # This optional safety analysis must fail closed, not fail the run.
        # RunCancelled is a BaseException, so it is never swallowed here.
        pass
    return RemovalPolicy()


def _substantive(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and REMOVE_SENTINEL not in value


def guard_removals(
    previous: dict,
    proposed: dict,
    policy: RemovalPolicy | None = None,
    allow_removals: bool = True,
    max_removals: int | None = None,
) -> tuple[dict, list[str]]:
    """Reject unsafe NEW deletions; never resurrect sentinel-marked values.

    Accepted blanks/sentinel-bearing values become the exact sentinel that
    rendering understands. If a group would become empty, restore ALL its
    new deletions rather than guessing which accomplishment matters most.
    A cap applies afterwards, in the stable order of ``previous``.
    """
    policy = policy or RemovalPolicy()
    corrected = {**previous, **proposed}
    new_deletions = []
    blocked = set()
    for key, old in previous.items():
        value = corrected[key]
        if isinstance(old, str) and REMOVE_SENTINEL in old:
            corrected[key] = old
            if _substantive(value):
                blocked.add(key)
            continue
        if not _substantive(value):
            if not _substantive(old):
                corrected[key] = old
            elif not allow_removals or key not in policy.removable_keys:
                corrected[key] = old
                blocked.add(key)
            else:
                corrected[key] = REMOVE_SENTINEL
                new_deletions.append(key)

    for group in policy.groups:
        if group.fixed_bullet_count or any(_substantive(corrected.get(key)) for key in group.bullet_keys):
            continue
        for key in group.bullet_keys:
            if key in new_deletions:
                corrected[key] = previous[key]
                blocked.add(key)

    remaining = [key for key in new_deletions if key not in blocked]
    if max_removals is not None:
        for key in remaining[max(0, max_removals):]:
            corrected[key] = previous[key]
            blocked.add(key)
    return corrected, [key for key in previous if key in blocked]
