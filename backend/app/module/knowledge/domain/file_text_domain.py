"""A file's text and where its chunks sit in it, for offset reads.

``read_file`` reads one coordinate system per file version, the file's text:

- a plain-text file: its decoded stored original, so every slice is the
  exact stored text (``verbatim``);
- any other file (PDF, DOCX, PPTX, XLSX, images): the extracted text, which
  is not stored itself, rebuilt from its windows (``reassemble_chunks``).

Each chunk's span is derived against that same text on every read
(``derive_char_ranges``), so offsets, chunk spans, page starts, and grep
matches always agree. Chunk seams are reported as coordinates only
(``seams``); the text itself is never cut or repeated at a seam.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.module.knowledge.domain.chunk_range_domain import derive_char_ranges
from app.module.knowledge.domain.chunking_domain import reassemble_chunks
from app.shared.text.windows import WINDOW_SHAPE


@dataclass(frozen=True)
class ChunkSpan:
    """One chunk's half-open ``[start, end)`` in the file's text, with its pages."""

    chunk: int
    start: int
    end: int
    page_start: int | None = None
    page_end: int | None = None


@dataclass(frozen=True)
class ChunkRow:
    """One stored chunk as the text builder needs it."""

    chunk: int
    content: str
    page_start: int | None = None
    page_end: int | None = None


@dataclass(frozen=True)
class FileText:
    """A file version's text and every located chunk's span in it, in order."""

    text: str
    spans: tuple[ChunkSpan, ...]
    verbatim: bool

    def chunk_span(self, chunk: int) -> ChunkSpan | None:
        """The span of chunk number ``chunk``, or ``None`` when it was not located."""
        return next((span for span in self.spans if span.chunk == chunk), None)


@dataclass(frozen=True)
class Seams:
    """Where the chunks sit around one read ``[start, end)`` (spec §3.1).

    ``spans`` are the chunks that intersect the read, with their full
    ranges. ``seam_offsets`` are the chunk starts strictly inside the read.
    ``overlap_prev_chars`` is how many characters of the read the chunk that
    starts before it also holds (what reading that chunk would repeat);
    ``overlap_next_chars`` is the same for the chunk that runs past its end.
    """

    spans: tuple[ChunkSpan, ...]
    seam_offsets: tuple[int, ...]
    overlap_prev_chars: int
    overlap_next_chars: int

    @property
    def chunk_start(self) -> int | None:
        return self.spans[0].chunk if self.spans else None

    @property
    def chunk_end(self) -> int | None:
        return self.spans[-1].chunk if self.spans else None

    @property
    def page_start(self) -> int | None:
        pages = [span.page_start for span in self.spans if span.page_start is not None]
        return min(pages) if pages else None

    @property
    def page_end(self) -> int | None:
        pages = [span.page_end for span in self.spans if span.page_end is not None]
        return max(pages) if pages else None


def seams(spans: Sequence[ChunkSpan], start: int, end: int) -> Seams:
    """Describe the chunks around the read ``[start, end)`` of a text."""
    if end <= start:
        return Seams((), (), 0, 0)
    inside = tuple(span for span in spans if span.start < end and span.end > start)
    previous = [span for span in spans if span.start < start]
    following = [span for span in spans if span.end > end]
    overlap_prev = max(0, min(previous[-1].end, end) - start) if previous else 0
    overlap_next = max(0, end - max(following[0].start, start)) if following else 0
    return Seams(
        spans=inside,
        seam_offsets=tuple(span.start for span in inside if start < span.start < end),
        overlap_prev_chars=overlap_prev,
        overlap_next_chars=overlap_next,
    )


def build_file_text(
    rows: Sequence[ChunkRow],
    chunk_profile: str | None,
    *,
    original: str | None = None,
) -> FileText:
    """Place a file version's stored chunks in its text.

    With ``original`` (a plain-text file's decoded original) the chunks are
    located in it; if any chunk cannot be placed there (an original that no
    longer matches its chunks), the text is rebuilt from the chunks instead,
    as for every other file.
    """
    contents = [(row.chunk, row.content) for row in rows]
    pages = {row.chunk: (row.page_start, row.page_end) for row in reversed(rows)}
    if original is not None:
        ranges = derive_char_ranges(contents, chunk_profile, original=original)
        if len(ranges) == len(pages):
            return FileText(original, _spans(ranges, pages), verbatim=True)
    unique = list(dict(reversed(contents)).items())
    unique.sort()
    text = reassemble_chunks(
        [content for _chunk, content in unique],
        windowed=chunk_profile == WINDOW_SHAPE,
    )
    ranges = derive_char_ranges(contents, chunk_profile)
    return FileText(text, _spans(ranges, pages), verbatim=False)


def _spans(
    ranges: dict[int, tuple[int, int]],
    pages: dict[int, tuple[int | None, int | None]],
) -> tuple[ChunkSpan, ...]:
    return tuple(
        ChunkSpan(chunk, start, end, *pages.get(chunk, (None, None)))
        for chunk, (start, end) in sorted(ranges.items())
    )


__all__ = [
    "ChunkRow",
    "ChunkSpan",
    "FileText",
    "Seams",
    "build_file_text",
    "seams",
]
