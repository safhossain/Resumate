"""Shared document-order traversal for DOCX files (v2 structure).

The webapp viewer and the template generator must agree *exactly* on how a
docx maps to character offsets in ``raw_text``. Both sides build on the same
walk defined here:

- Blocks (paragraphs and tables) are visited in document order via
  ``Document.iter_inner_content()``.
- A table contributes its cells in row-major order; merged cells (horizontal
  gridSpan / vertical continuation) repeat the same underlying ``w:tc``
  element in ``row.cells``, so duplicates are emitted only once.
- A cell's text is ``"\\n".join(p.text for p in cell.paragraphs)``. Because
  ``raw_text`` joins *elements* with ``"\\n"`` too, the flattened paragraph
  sequence advances offsets uniformly by ``len(para.text) + 1`` whether a
  paragraph lives in the body or inside a cell — which is what
  ``iter_document_paragraphs`` exploits for token insertion.

Not covered (out of scope for now): tables nested inside cells, headers,
footers, and text boxes. Their text stays out of raw_text; pre-existing
template markers there are still counted by the upload hazard scan as
"hidden".

End goal (see current-context.mdc → LLM table-edit commands): this mapping is
the foundation for letting the LLM recommend row additions/removals that get
applied back to the docx.
"""

from __future__ import annotations

from typing import Iterator

from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph


def iter_unique_cells(table: Table) -> Iterator[tuple[int, int, _Cell]]:
    """Yield ``(row_idx, col_idx, cell)`` in row-major order, once per real cell.

    Merged regions repeat the same ``w:tc`` element across ``row.cells``
    entries; only the first occurrence is yielded so cell text is never
    duplicated in raw_text.

    Dedupe pins every visited ``w:tc`` element in a list: lxml recycles
    garbage-collected element proxies, so ``id()`` is only a reliable
    identity while the proxy object is kept alive.
    """
    seen_ids: set[int] = set()
    pinned: list = []
    for ri, row in enumerate(table.rows):
        for ci, cell in enumerate(row.cells):
            tc = cell._tc
            if id(tc) in seen_ids:
                continue
            seen_ids.add(id(tc))
            pinned.append(tc)
            yield ri, ci, cell


def cell_text(cell: _Cell) -> str:
    """A cell's raw_text contribution: its paragraphs joined by newlines."""
    return "\n".join(p.text for p in cell.paragraphs)


def iter_document_paragraphs(doc) -> Iterator[Paragraph]:
    """All paragraphs in raw_text order: body + table-cell paragraphs.

    This is the v2 counterpart of ``doc.paragraphs`` (which skips tables).
    Advancing an offset by ``len(p.text) + 1`` per yielded paragraph
    reproduces the exact offsets of the v2 raw_text built by upload.
    """
    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            yield block
        elif isinstance(block, Table):
            for _ri, _ci, cell in iter_unique_cells(block):
                yield from cell.paragraphs
