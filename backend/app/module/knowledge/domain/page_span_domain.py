"""Page numbers for file chunks: page spans in extracted text, and chunk mapping.

Extraction of a page-based document (PDF, PPTX, DOCX) returns its text plus
``PageSpan`` ranges: character offsets in that text and the 1-based page (or
slide) they came from. The chunker never sees pages; after chunking,
``chunk_page_ranges`` locates every chunk's content in the text it was cut from
and records the pages its characters overlap, so a chunk that spans a page
break gets a range.

Location is whitespace-insensitive. The chunker strips sentences, joins them
with newlines, and normalizes line endings, so a chunk is not a literal
substring of the extracted text; with every whitespace character (and NUL)
removed from both, it is. Chunks are located in ``chunk_index`` order and each
search starts just after the previous chunk's start, because consecutive
chunks only move forward (the overlap makes the next chunk start inside the
previous one). A chunk that cannot be found keeps no page.

The same locator carries pages across a re-chunk that only has the old chunks
(a file-index rebuild or a file copy): ``spans_from_chunks`` turns the located
old chunks back into spans over the reassembled text.
"""

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.module.knowledge.domain.chunking_domain import ChunkDraft, ChunkUnit, chunk_text

# The page mapper's version, stamped on ``file.page_index_version`` when a
# file's chunks were cut with page awareness. Bump it only when existing files
# must be re-indexed to gain (or correct) pages.
PAGE_INDEX_VERSION = 1
# Extensions whose chunks carry pages. Everything else keeps NULL.
PAGED_EXTENSIONS = (".pdf", ".pptx", ".docx")

_SKIPPED = re.compile(r"[\s\x00]+")


@dataclass(frozen=True)
class PageSpan:
    """Characters ``[start, end)`` of a text came from pages ``first..last``."""

    start: int
    end: int
    first: int
    last: int


@dataclass(frozen=True)
class PageRange:
    """The first and last page a chunk's text overlaps (1-based, inclusive)."""

    start: int
    end: int


def compact(value: str) -> str:
    """Remove every whitespace character and NUL."""
    return _SKIPPED.sub("", value)


def shift_spans(spans: Sequence[PageSpan], offset: int) -> list[PageSpan]:
    """Move spans by ``offset`` characters (for text appended after a prefix)."""
    return [
        PageSpan(span.start + offset, span.end + offset, span.first, span.last) for span in spans
    ]


class PageLocator:
    """Locate chunks in a text and answer which pages a located range covers."""

    def __init__(self, text: str, spans: Sequence[PageSpan]) -> None:
        # Compact coordinates: the index a character would have once every
        # whitespace character is removed. Span boundaries are converted with
        # one pass over the boundaries in order.
        self._compact = compact(text)
        ordered = sorted(
            (span for span in spans if span.end > span.start and span.first >= 1),
            key=lambda span: (span.start, span.end),
        )
        boundaries = sorted({point for span in ordered for point in (span.start, span.end)})
        positions: dict[int, int] = {}
        previous = 0
        count = 0
        for point in boundaries:
            bounded = min(max(point, 0), len(text))
            if bounded > previous:
                count += len(compact(text[previous:bounded]))
                previous = bounded
            positions[point] = count
        self._spans: list[tuple[int, int, int, int]] = []
        for span in ordered:
            start, end = positions[span.start], positions[span.end]
            if end > start:
                self._spans.append((start, end, span.first, max(span.first, span.last)))
        self._starts = [span[0] for span in self._spans]
        # Spans may overlap (rebuilt spans repeat the old chunk overlap), so a
        # running maximum of ends lets a lookup stop scanning backwards.
        self._max_end: list[int] = []
        running = 0
        for _start, end, _first, _last in self._spans:
            running = max(running, end)
            self._max_end.append(running)

    @property
    def has_pages(self) -> bool:
        return bool(self._spans)

    def locate(self, contents: Sequence[str]) -> list[tuple[int, int] | None]:
        """Return each content's compact ``[start, end)``, or ``None``."""
        located: list[tuple[int, int] | None] = []
        cursor = 0
        for content in contents:
            needle = compact(content)
            if not needle:
                located.append(None)
                continue
            position = self._compact.find(needle, cursor)
            if position < 0 and cursor > 0:
                # A chunk may repeat the previous one exactly (overlap equal
                # to the whole chunk); allow a match at the previous start.
                position = self._compact.find(needle, max(0, cursor - 1))
            if position < 0:
                located.append(None)
                continue
            located.append((position, position + len(needle)))
            cursor = position + 1
        return located

    def pages_for(self, start: int, end: int) -> PageRange | None:
        """The pages that ``[start, end)`` (compact) overlaps, if any."""
        if not self._spans or end <= start:
            return None
        first: int | None = None
        last: int | None = None
        index = bisect_right(self._starts, end - 1) - 1
        while index >= 0 and self._max_end[index] > start:
            span_start, span_end, span_first, span_last = self._spans[index]
            if span_start < end and span_end > start:
                first = span_first if first is None else min(first, span_first)
                last = span_last if last is None else max(last, span_last)
            index -= 1
        if first is None or last is None:
            return None
        return PageRange(first, last)


def _compact_to_text(text: str) -> list[int]:
    """Map each compact index to its index in ``text``."""
    return [index for index, char in enumerate(text) if not (char.isspace() or char == "\x00")]


def chunk_page_ranges(
    text: str,
    spans: Sequence[PageSpan],
    contents: Sequence[str],
) -> list[PageRange | None]:
    """Return each chunk's page range in chunk order (``None`` when unknown)."""
    if not spans:
        return [None for _content in contents]
    locator = PageLocator(text, spans)
    if not locator.has_pages:
        return [None for _content in contents]
    return [
        locator.pages_for(*found) if found is not None else None
        for found in locator.locate(contents)
    ]


def chunk_with_pages(
    text: str,
    page_spans: Sequence[PageSpan],
    *,
    size: int,
    overlap: int,
    unit: ChunkUnit,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[ChunkDraft]:
    """Chunk ``text`` exactly as before, then record each chunk's pages.

    Chunk boundaries and content never depend on the pages; a format without
    spans gets the plain drafts back. CPU-bound; callers run it in a thread.
    """
    drafts = chunk_text(text, size=size, overlap=overlap, unit=unit, on_progress=on_progress)
    if not page_spans or not drafts:
        return drafts
    ranges = chunk_page_ranges(text, page_spans, [draft.content for draft in drafts])
    return [
        draft.model_copy(update={"page_start": found.start, "page_end": found.end})
        if found is not None
        else draft
        for draft, found in zip(drafts, ranges, strict=True)
    ]


def spans_from_chunks(
    text: str,
    chunks: Sequence[tuple[str, int | None, int | None]],
) -> list[PageSpan]:
    """Rebuild page spans over ``text`` from old ``(content, start, end)`` chunks.

    Used when a file is re-chunked from its stored chunks (index rebuild, file
    copy): each old chunk with a page range is located in the reassembled text
    and its range becomes a span there. A new chunk then gets the union of the
    old ranges it overlaps, which can be one page wider than the truth at a
    boundary but never misses a page.
    """
    paged = [(content, first, last) for content, first, last in chunks]
    if not any(first is not None and last is not None for _c, first, last in paged):
        return []
    locator = PageLocator(text, [])
    found = locator.locate([content for content, _first, _last in paged])
    to_text = _compact_to_text(text)
    spans: list[PageSpan] = []
    for (_content, first, last), position in zip(paged, found, strict=True):
        if position is None or first is None or last is None:
            continue
        start, end = position
        spans.append(PageSpan(to_text[start], to_text[end - 1] + 1, first, last))
    return spans


def spans_from_pieces(
    text: str,
    pieces: Sequence[tuple[str, int]],
    *,
    start: int = 0,
) -> list[PageSpan]:
    """Locate ``(piece, page)`` pieces in order in ``text[start:]`` as spans.

    For text composed from per-page pieces in a known order (vision output:
    every page's OCR text, then every page's tables, then every page's layout
    note). Pieces never overlap, so each search starts after the previous
    match; a piece that cannot be found is skipped.
    """
    if not pieces:
        return []
    tail = text[start:]
    compact_tail = compact(tail)
    to_text = _compact_to_text(tail)
    spans: list[PageSpan] = []
    cursor = 0
    for piece, page in pieces:
        needle = compact(piece)
        if not needle or page < 1:
            continue
        position = compact_tail.find(needle, cursor)
        if position < 0:
            continue
        end = position + len(needle)
        spans.append(PageSpan(start + to_text[position], start + to_text[end - 1] + 1, page, page))
        cursor = end
    return spans


def strip_spans(text: str, spans: Sequence[PageSpan]) -> tuple[str, list[PageSpan]]:
    """Strip ``text`` and move ``spans`` to the stripped coordinates."""
    lead = len(text) - len(text.lstrip())
    stripped = text.strip()
    moved: list[PageSpan] = []
    for span in spans:
        begin = max(0, span.start - lead)
        end = min(len(stripped), span.end - lead)
        if end > begin:
            moved.append(PageSpan(begin, end, span.first, span.last))
    return stripped, moved


def is_paged_extension(extension: str) -> bool:
    return extension.lower() in PAGED_EXTENSIONS


__all__ = [
    "PAGED_EXTENSIONS",
    "PAGE_INDEX_VERSION",
    "PageLocator",
    "PageRange",
    "PageSpan",
    "chunk_page_ranges",
    "chunk_with_pages",
    "compact",
    "is_paged_extension",
    "shift_spans",
    "spans_from_chunks",
    "spans_from_pieces",
    "strip_spans",
]
