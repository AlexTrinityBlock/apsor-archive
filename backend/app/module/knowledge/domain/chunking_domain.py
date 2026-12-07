"""File chunks: the archive's fixed 256/32-character windows, with their ranges.

A file's text is cut by the one shared rule, ``app.shared.text.windows``
(256-character windows, 32-character overlap, stride 224), exactly as memories
and conversation history are. There is no sentence packing, no token
estimate, and no per-deployment chunk shape.

Every draft carries its half-open ``[char_start, char_end)`` range in the
text ``chunk_text`` was given, before any normalization: for a plain-text file
that is the decoded original, so ``original[char_start:char_end]`` is the
exact stored text the chunk came from, and a reader can say "chunk 3/12,
chars 4,001-6,000 of 23,456". The ranges come from the window bounds, never
from searching afterwards, so repetitive text is placed exactly.

The rest of this module reads chunks that are already stored, including
chunks cut before the windows existed (the older sentence-packed ``chars``
and estimated-``tokens`` shapes): ``reassemble_chunks`` rebuilds a file's text
from its chunks by removing the overlap they were built with (the input of
the shape rebuild), and ``chunk_char_spans`` / ``locate_chunks`` place stored
chunks in a text (the range backfill). A window is an exact slice and is
placed exactly. An older chunk only dropped and re-joined whitespace, so its
non-whitespace characters are one contiguous run of the text's; its range
runs from its first to its last non-whitespace character. The older shapes
are only ever read here, never produced.
"""

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence

from pydantic import BaseModel, ConfigDict

from app.shared.text.windows import (
    WINDOW_STRIDE_CHARS,
    join_windows,
    normalize_window_text,
    text_windows,
)

_NON_SPACE = re.compile(r"\S+")
_REMOVED_BY_NORMALIZE = re.compile(r"\r(?=\n)|\x00")
# The shortest overlap the reassembly of an older chunk shape trusts; shorter
# matches are too likely to be coincidence.
_MIN_MATCHED_OVERLAP = 16
_MATCHED_OVERLAP_CHARS = 5_000


class ChunkDraft(BaseModel):
    """One chunk ready to be persisted and indexed."""

    model_config = ConfigDict(frozen=True)

    index: int
    content: str
    char_count: int
    token_count: int
    # The 1-based pages (or slides) of the original document this chunk's text
    # came from; both NULL when the format has no pages or the chunk could not
    # be located (see ``page_span_domain``).
    page_start: int | None = None
    page_end: int | None = None
    # The half-open ``[char_start, char_end)`` range this chunk covers in the
    # text it was cut from (before normalization); both ``None`` when unknown
    # (a chunk re-cut from reassembled text, until the range backfill runs).
    char_start: int | None = None
    char_end: int | None = None


class RawOffsets:
    """Map positions in ``normalize_window_text(raw)`` back to ``raw``.

    Normalization removes the ``\r`` of every ``\r\n``, every NUL, and the
    outer whitespace, and turns a lone ``\r`` into ``\n`` (one character for
    one). Only the removed positions are kept, so the map costs memory per
    removed character, not per character of the text.
    """

    def __init__(self, raw: str) -> None:
        intermediate_removed: list[int] = []
        # Normalized-before-strip position of each removed raw character.
        for count, match in enumerate(_REMOVED_BY_NORMALIZE.finditer(raw)):
            intermediate_removed.append(match.start() - count)
        self._removed = intermediate_removed
        # The leading whitespace that ``strip`` removes, counted in the
        # intermediate text (after the removals, before the strip).
        probe = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
        self._lead = len(probe) - len(probe.lstrip())

    def start(self, position: int) -> int:
        """The raw index of the normalized character at ``position``."""
        intermediate = position + self._lead
        return intermediate + bisect_right(self._removed, intermediate)

    def end(self, position: int) -> int:
        """The raw end (exclusive) of a normalized range ending at ``position``."""
        if position <= 0:
            return self.start(0)
        return self.start(position - 1) + 1


def locate_chunks(
    raw: str,
    contents: Sequence[str],
    *,
    windowed: bool,
) -> list[tuple[int, int] | None]:
    """Each stored chunk's half-open range in ``raw``, the text it was cut from.

    ``raw`` is the text before normalization (a plain-text file's decoded
    original). The chunks are placed in the normalized text with
    ``chunk_char_spans`` and the ranges mapped back to ``raw``.
    """
    offsets = RawOffsets(raw)
    return [
        (offsets.start(span[0]), offsets.end(span[1])) if span is not None else None
        for span in chunk_char_spans(normalize_window_text(raw), contents, windowed=windowed)
    ]


def chunk_text(
    text: str,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[ChunkDraft]:
    """Cut a document into its 1-based 256/32-character windows.

    ``on_progress`` receives ``(drafts_built, window_total)`` from the
    extraction thread and reaches the total exactly once at the end.
    """
    normalized = normalize_window_text(text)
    if not normalized:
        return []
    windows = text_windows(normalized, normalized=True)
    total = len(windows)
    if on_progress is not None:
        on_progress(0, total)
    offsets = RawOffsets(text)
    drafts: list[ChunkDraft] = []
    for window in windows:
        drafts.append(
            ChunkDraft(
                index=window.index,
                content=window.content,
                char_count=window.char_count,
                token_count=window.token_count,
                char_start=offsets.start(window.start),
                char_end=offsets.end(window.end),
            )
        )
        if on_progress is not None:
            on_progress(len(drafts), total)
    return drafts


def _compact(value: str) -> str:
    return "".join(_NON_SPACE.findall(value))


def chunk_char_spans(
    text: str,
    contents: Sequence[str],
    *,
    windowed: bool,
) -> list[tuple[int, int] | None]:
    """Return each chunk's half-open character range in ``text``, in order.

    ``text`` is the normalized text the chunks were cut from (or, for stored
    chunks, the text ``reassemble_chunks`` rebuilds from them). A chunk that
    cannot be found gets ``None``; the result is a pure function of its
    arguments.

    Windows (``windowed``) are exact slices of ``text``: each is expected one
    stride after the previous window and otherwise found after it. Chunks of an
    older shape may differ from the text in whitespace, so they are matched on
    the text with its whitespace removed, where every chunk is one contiguous
    run, each at its first match after the previous chunk's start.
    """
    if windowed:
        return _window_spans(text, contents)
    runs = [(match.start(), match.end()) for match in _NON_SPACE.finditer(text)]
    if not runs:
        return [None for _content in contents]
    compact = "".join(text[start:end] for start, end in runs)
    # Compact offset at the start of each run, for compact -> text positions.
    offsets: list[int] = []
    total = 0
    for start, end in runs:
        offsets.append(total)
        total += end - start

    def to_text(position: int) -> int:
        run = bisect_right(offsets, position) - 1
        return runs[run][0] + (position - offsets[run])

    spans: list[tuple[int, int] | None] = []
    cursor = 0
    for content in contents:
        needle = _compact(content)
        position = compact.find(needle, cursor) if needle else -1
        if position < 0:
            spans.append(None)
            continue
        end = position + len(needle)
        spans.append((to_text(position), to_text(end - 1) + 1))
        cursor = position + 1
    return spans


def _window_spans(text: str, contents: Sequence[str]) -> list[tuple[int, int] | None]:
    spans: list[tuple[int, int] | None] = []
    expected = 0
    cursor = 0
    for content in contents:
        if not content:
            spans.append(None)
            continue
        position = expected if text.startswith(content, expected) else text.find(content, cursor)
        if position < 0:
            spans.append(None)
            continue
        spans.append((position, position + len(content)))
        expected = position + WINDOW_STRIDE_CHARS
        cursor = position + 1
    return spans


def _longest_overlap(merged: str, content: str, limit: int) -> int:
    max_overlap = min(limit, len(merged), len(content))
    for size in range(max_overlap, 0, -1):
        if merged.endswith(content[:size]):
            return size
    return 0


def reassemble_chunks(contents: Sequence[str], *, windowed: bool) -> str:
    """Rebuild a document's text from its stored chunks, removing their overlap.

    Windows (``windowed``) are joined exactly (``join_windows``). Chunks of an
    older shape (cut before the windows, read only to re-cut them) repeat an
    overlap of unknown length: the longest suffix and prefix match of at
    least 16 characters is removed, else the chunks are joined with a
    newline. That result can differ from the original only in whitespace.

    The pieces are collected in a list and joined once, and the overlap
    search looks only at the rebuilt text's tail, so the work is linear in
    the text's length.
    """
    parts = [content for content in contents if content]
    if not parts:
        return ""
    if windowed:
        return join_windows(parts)
    pieces: list[str] = [parts[0]]
    tail = parts[0][-_MATCHED_OVERLAP_CHARS:]
    for content in parts[1:]:
        size = _longest_overlap(tail, content, _MATCHED_OVERLAP_CHARS)
        if size >= _MIN_MATCHED_OVERLAP or (size and size == len(content)):
            rest = content[size:]
            separator = "" if not rest or rest.startswith(("\n", " ")) else "\n"
            addition = f"{separator}{rest}" if rest else ""
        else:
            addition = f"\n{content}"
        if addition:
            pieces.append(addition)
            tail = (tail + addition)[-_MATCHED_OVERLAP_CHARS:]
    return "".join(pieces)


__all__ = [
    "ChunkDraft",
    "RawOffsets",
    "chunk_char_spans",
    "chunk_text",
    "locate_chunks",
    "reassemble_chunks",
]
