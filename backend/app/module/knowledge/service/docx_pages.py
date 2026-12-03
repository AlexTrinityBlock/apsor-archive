"""DOCX text extraction with approximate page spans.

A DOCX file has no fixed pages: the layout is computed by whatever renders it.
Word records where its last layout broke pages as ``w:lastRenderedPageBreak``
markers, and an author can force a break with ``w:br w:type="page"`` (or a
paragraph's ``w:pageBreakBefore``). This module walks the body in document
order and counts those markers to give every paragraph and table row the
page it was on:

* When the file has any ``w:lastRenderedPageBreak``, only those are counted:
  they already include the explicit breaks Word laid out, so counting both
  would double-count.
* Otherwise the explicit page breaks are counted (files written by other
  tools, such as python-docx, carry only those).
* A file with neither has no page information at all and gets no spans, so
  its chunks keep NULL pages.

The pages are therefore Word's last layout (or the author's explicit breaks),
not a guarantee of how another renderer paginates. The text this returns is
byte-identical to the archive's DOCX text: non-empty body paragraphs joined
by newlines, then table rows as ``cell | cell``.
"""

from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.module.knowledge.domain.ingest_progress_domain import PHASE_PARSING, ProgressTracker
from app.module.knowledge.domain.page_span_domain import PageSpan, compact
from app.shared.spooled_file import BinarySource, open_binary

_P = qn("w:p")
_TBL = qn("w:tbl")
_TR = qn("w:tr")
_R = qn("w:r")
_T = qn("w:t")
_BR = qn("w:br")
_TYPE = qn("w:type")
_VAL = qn("w:val")
_RENDERED = qn("w:lastRenderedPageBreak")
_NO_BREAK_HYPHEN = qn("w:noBreakHyphen")
_PAGE_BREAK_BEFORE = qn("w:pageBreakBefore")
_HYPERLINK = qn("w:hyperlink")
_PPR = qn("w:pPr")


def _is_hard_break(element: Any) -> bool:
    return bool(element.tag == _BR and element.get(_TYPE) == "page")


def _starts_on_new_page(paragraph: Any) -> bool:
    """``w:pageBreakBefore`` (explicit mode only); ``w:val="0"`` turns it off."""
    properties = paragraph.find(_PPR)
    if properties is None:
        return False
    marker = properties.find(_PAGE_BREAK_BEFORE)
    if marker is None:
        return False
    return marker.get(_VAL) not in ("0", "false", "off")


def _is_break(element: Any, rendered: bool) -> bool:
    if rendered:
        return bool(element.tag == _RENDERED)
    return _is_hard_break(element)


def _paragraph_breaks(paragraph: Any, rendered: bool) -> list[int]:
    """Compact text offsets of the page breaks inside one paragraph.

    Only runs that ``Paragraph.text`` reads (direct runs and hyperlink runs)
    contribute text, so the offsets line up with that text.
    """
    breaks: list[int] = []
    position = 0
    for child in paragraph.iterchildren():
        if child.tag == _R:
            runs = [child]
        elif child.tag == _HYPERLINK:
            runs = [run for run in child.iterchildren() if run.tag == _R]
        else:
            # Runs in other containers (insertions, fields) are not part of
            # the paragraph text, but their breaks still move the page.
            breaks.extend(position for item in child.iter() if _is_break(item, rendered))
            continue
        for run in runs:
            for item in run.iterchildren():
                if _is_break(item, rendered):
                    breaks.append(position)
                elif item.tag == _T:
                    position += len(compact(item.text or ""))
                elif item.tag == _NO_BREAK_HYPHEN:
                    position += 1
    return breaks


def _text_offset(text: str, compact_offset: int) -> int:
    """The index in ``text`` of its ``compact_offset``-th non-space character."""
    if compact_offset <= 0:
        return 0
    seen = 0
    for index, char in enumerate(text):
        if char.isspace() or char == "\x00":
            continue
        if seen == compact_offset:
            return index
        seen += 1
    return len(text)


def docx_paged_text(
    source: BinarySource,
    tracker: ProgressTracker | None = None,
) -> tuple[str, list[PageSpan]]:
    """Return the DOCX text and its page spans (empty when unknown)."""
    with open_binary(source) as stream:
        document = Document(stream)
    body = document.element.body
    rendered = any(True for _marker in body.iter(_RENDERED))
    has_breaks = (
        rendered
        or any(_is_hard_break(element) for element in body.iter(_BR))
        or any(_starts_on_new_page(paragraph) for paragraph in body.iter(_P))
    )

    paragraphs: list[tuple[str, list[tuple[int, int]]]] = []
    rows: list[tuple[str, int, int]] = []
    page = 1
    for element in body.iterchildren():
        if element.tag == _P:
            if not rendered and _starts_on_new_page(element):
                page += 1
            text = Paragraph(element, document).text
            breaks = _paragraph_breaks(element, rendered)
            # (text offset where a page starts, page) inside this paragraph.
            starts = [(0, page)]
            for offset in breaks:
                page += 1
                starts.append((_text_offset(text, offset), page))
            if text.strip():
                paragraphs.append((text, starts))
        elif element.tag == _TBL:
            table = Table(element, document)
            row_elements = [row for row in element.iterchildren() if row.tag == _TR]
            for row, row_element in zip(table.rows, row_elements, strict=False):
                first = page
                page += sum(1 for item in row_element.iter() if _is_break(item, rendered))
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    rows.append((" | ".join(cells), first, page))
        else:
            page += sum(1 for item in element.iter() if _is_break(item, rendered))

    if tracker is not None:
        tracker.begin(PHASE_PARSING, len(paragraphs) + len(rows), "paragraph")
    parts: list[str] = []
    spans: list[PageSpan] = []
    offset = 0
    for text, starts in paragraphs:
        if parts:
            offset += 1
        for index, (start, start_page) in enumerate(starts):
            end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
            if end > start:
                spans.append(PageSpan(offset + start, offset + end, start_page, start_page))
        parts.append(text)
        offset += len(text)
        if tracker is not None:
            tracker.advance()
    for text, first, last in rows:
        if parts:
            offset += 1
        spans.append(PageSpan(offset, offset + len(text), first, last))
        parts.append(text)
        offset += len(text)
        if tracker is not None:
            tracker.advance()
    return "\n".join(parts), spans if has_breaks else []


__all__ = ["docx_paged_text"]
