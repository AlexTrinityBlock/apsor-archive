"""Sentence-aware chunking with a bounded overlap, sized in chars or tokens.

A chunk profile measures text either in characters (the legacy ``chars``
unit, whose output is byte-for-byte what the archive always produced) or in
estimated tokens (``app.shared.text.token_estimate``). The algorithm is the
same for both: sentences are packed until the next one would overflow the
size, a sentence longer than the size is cut, and each following chunk starts
with the measured tail of the previous one.

``reassemble_chunks`` is the inverse used by the index rebuild: it rebuilds a
file's text from its stored chunks by removing the overlap they were built
with, so re-chunking never has to re-extract the original.

Every draft carries its half-open ``[char_start, char_end)`` range in the
text ``chunk_text`` was given, before any normalization: for a plain-text file
that is the decoded original, so ``original[char_start:char_end]`` is the
exact stored text the chunk came from, and a reader can say "chunk 3/12,
chars 4,001-6,000 of 23,456". The ranges are recorded while the chunks are
cut, never searched for afterwards, so repetitive text is placed exactly.

``chunk_char_spans`` / ``locate_chunks`` place already-stored chunks in a
text (the backfill for chunks indexed before ranges existed). A chunk only
drops and re-joins whitespace, so its non-whitespace characters are one
contiguous run of the text's non-whitespace characters; the range runs from
its first to its last non-whitespace character.
"""

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.shared.text.ngram import count_terms
from app.shared.text.token_estimate import estimate_tokens, token_spans

ChunkUnit = Literal["chars", "tokens"]

_SENTENCE_BREAK = re.compile(r"(?<=[.!?;])(?=\s|$)|(?<=[。！？；])|(?<=[\n])")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n+")
_NON_SPACE = re.compile(r"\S+")
# The shortest overlap the reassembly fallback trusts when the exact expected
# prefix is missing; shorter matches are too likely to be coincidence.
_MIN_FALLBACK_OVERLAP = 16
_FALLBACK_OVERLAP_CHARS = 5_000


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
    # The half-open ``[char_start, char_end)`` range of the normalized text
    # (``normalize_document_text``) this chunk covers; both ``None`` when it is
    # unknown (a chunk that is not cut from one document text).
    char_start: int | None = None
    char_end: int | None = None


@dataclass(frozen=True)
class ChunkMeasure:
    """How a chunk profile measures, cuts, and overlaps text."""

    unit: ChunkUnit

    def of(self, value: str) -> int:
        return len(value) if self.unit == "chars" else estimate_tokens(value)

    def head(self, value: str, size: int) -> str:
        """Return the longest prefix of ``value`` measuring at most ``size``."""
        if self.unit == "chars":
            return value[:size]
        spans = token_spans(value)
        if len(spans) <= size:
            return value
        return value[: spans[size - 1][1]]

    def tail(self, value: str, overlap: int) -> str:
        """Return the stripped suffix of ``value`` measuring ``overlap``."""
        if overlap <= 0 or not value:
            return ""
        if self.unit == "chars":
            return value[-overlap:].strip()
        spans = token_spans(value)
        if not spans:
            return ""
        start = spans[max(0, len(spans) - overlap)][0]
        return value[start:].strip()


CHARS = ChunkMeasure("chars")
TOKENS = ChunkMeasure("tokens")


def measure_for(unit: str) -> ChunkMeasure:
    if unit == "chars":
        return CHARS
    if unit == "tokens":
        return TOKENS
    raise ValueError(f"unknown chunk unit: {unit}")


class RawOffsets:
    """Map positions in ``normalize_document_text(raw)`` back to ``raw``.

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


_REMOVED_BY_NORMALIZE = re.compile(r"\r(?=\n)|\x00")


def locate_chunks(
    raw: str,
    contents: Sequence[str],
    *,
    unit: ChunkUnit | None = None,
    overlap: int | None = None,
) -> list[tuple[int, int] | None]:
    """Each stored chunk's half-open range in ``raw``, the text it was cut from.

    ``raw`` is the text before normalization (a plain-text file's decoded
    original). The chunks are placed in the normalized text with
    ``chunk_char_spans`` and the ranges mapped back to ``raw``.
    """
    offsets = RawOffsets(raw)
    return [
        (offsets.start(span[0]), offsets.end(span[1])) if span is not None else None
        for span in chunk_char_spans(
            normalize_document_text(raw),
            contents,
            unit=unit,
            overlap=overlap,
        )
    ]


def normalize_document_text(text: str) -> str:
    """Normalize line endings, remove NULs, and trim outer whitespace."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return normalized.strip()


def _sentences(text: str) -> list[str]:
    return [sentence.value for sentence in _sentence_runs(text)]


@dataclass(frozen=True)
class _Tracked:
    """A string built from slices of the document text and ``\n`` joiners.

    ``segments`` holds ``(value_start, text_start, length)`` for every slice
    that comes from the text; a joiner belongs to no segment. Slicing,
    stripping, and joining keep the segments in step with ``value``, so a
    finished chunk knows exactly which characters of the text it covers.
    """

    value: str
    segments: tuple[tuple[int, int, int], ...]

    @classmethod
    def of_text(cls, text: str, start: int, end: int) -> "_Tracked":
        return cls(text[start:end], ((0, start, end - start),) if end > start else ())

    def slice(self, start: int, end: int) -> "_Tracked":
        end = min(end, len(self.value))
        if start <= 0 and end >= len(self.value):
            return self
        kept: list[tuple[int, int, int]] = []
        for value_start, text_start, length in self.segments:
            first = max(value_start, start)
            last = min(value_start + length, end)
            if first < last:
                kept.append((first - start, text_start + first - value_start, last - first))
        return _Tracked(self.value[start:end], tuple(kept))

    def strip(self) -> "_Tracked":
        value = self.value
        if not value[:1].isspace() and not value[-1:].isspace():
            return self if value else _EMPTY
        left = len(value) - len(value.lstrip())
        right = len(value.rstrip())
        if right <= left:
            return _EMPTY
        return self.slice(left, right)

    def joined(self, other: "_Tracked") -> "_Tracked":
        """``f"{self}\n{other}"`` with both sides' segments."""
        offset = len(self.value) + 1
        return _Tracked(
            f"{self.value}\n{other.value}",
            self.segments
            + tuple((start + offset, text, length) for start, text, length in other.segments),
        )

    def tail(self, measure: "ChunkMeasure", overlap: int) -> "_Tracked":
        """``measure.tail(self.value, overlap)`` as a tracked suffix."""
        tail = measure.tail(self.value, overlap)
        if not tail:
            return _EMPTY
        end = len(self.value.rstrip())
        return self.slice(end - len(tail), end)

    def span(self) -> tuple[int, int] | None:
        if not self.segments:
            return None
        _start, first, _length = self.segments[0]
        _value_start, last, last_length = self.segments[-1]
        return first, last + last_length


_EMPTY = _Tracked("", ())


def _sentence_runs(text: str) -> list[_Tracked]:
    """The stripped sentences of ``text`` with their positions in it."""
    units: list[_Tracked] = []
    paragraph_start = 0
    bounds = [(match.start(), match.end()) for match in _PARAGRAPH_BREAK.finditer(text)]
    bounds.append((len(text), len(text)))
    for break_start, break_end in bounds:
        paragraph = text[paragraph_start:break_start]
        position = paragraph_start
        for piece in _SENTENCE_BREAK.split(paragraph):
            sentence = piece.strip()
            if sentence:
                left = len(piece) - len(piece.lstrip())
                units.append(_Tracked(sentence, ((0, position + left, len(sentence)),)))
            position += len(piece)
        paragraph_start = break_end
    return units


def _split_long_unit(value: str, size: int, measure: ChunkMeasure) -> list[str]:
    """Cut a unit longer than ``size`` into consecutive ``size`` pieces and a rest.

    This is ``measure.head`` applied repeatedly to what remains, computed in
    one pass: the value is measured once instead of once per piece, so a very
    long single line (minified HTML, SVG, or JSON) is cut in linear time. The
    token pattern has no look-behind and ``finditer`` resumes at the previous
    match's end, so the tokens of a remainder that starts at a token boundary
    are exactly the remaining tokens of the whole value: the pieces are the
    ones the repeated cut produces.
    """
    pieces: list[str] = []
    start = 0
    if measure.unit == "chars":
        while len(value) - start > size:
            pieces.append(value[start : start + size])
            start += size
    else:
        spans = token_spans(value)
        index = 0
        while len(spans) - index > size:
            end = spans[index + size - 1][1]
            pieces.append(value[start:end])
            start = end
            index += size
    if start < len(value):
        pieces.append(value[start:])
    return pieces


def _validate(size: int, overlap: int, unit: ChunkUnit) -> None:
    minimum = 100 if unit == "chars" else 16
    if size < minimum:
        raise ValueError(f"chunk size must be at least {minimum} {unit}")
    if overlap < 0 or overlap >= size:
        raise ValueError("chunk overlap must be between 0 and the chunk size")


def chunk_text(
    text: str,
    *,
    size: int,
    overlap: int,
    unit: ChunkUnit = "chars",
    on_progress: Callable[[int, int], None] | None = None,
) -> list[ChunkDraft]:
    """Split a document into deterministic, 1-based chunks.

    A chunk is flushed when the next sentence would push it past ``size``
    (characters or estimated tokens, per ``unit``). The next chunk starts with
    at most ``overlap`` from the previous chunk so a sentence straddling a
    boundary remains retrievable.

    ``on_progress`` receives ``(drafts_built, raw_chunk_total)`` from the
    extraction thread. The total is the raw split count; drafts are the
    cleaned, persisted chunks, so the callback reaches the total exactly once
    at the end.
    """
    _validate(size, overlap, unit)
    measure = measure_for(unit)
    additive = unit == "tokens"

    normalized = normalize_document_text(text)
    if not normalized:
        return []

    # Every string below is a ``_Tracked`` whose ``value`` is exactly the
    # string the chunker always built; its segments only record where the
    # characters came from, so each chunk's range is known as it is cut.
    raw_chunks: list[_Tracked] = []
    buffer = _EMPTY
    buffer_size = 0
    for sentence in _sentence_runs(normalized):
        sentence_size = measure.of(sentence.value)
        if sentence_size > size:
            units: list[_Tracked] = []
            offset = 0
            for piece in _split_long_unit(sentence.value, size, measure):
                units.append(sentence.slice(offset, offset + len(piece)))
                offset += len(piece)
        else:
            units = [sentence]
        for unit_run in units:
            unit_size = sentence_size if len(units) == 1 else measure.of(unit_run.value)
            candidate = buffer.joined(unit_run).strip() if buffer.value else unit_run
            # Token counts are additive across the whitespace join; characters
            # are measured on the joined string exactly as they always were.
            candidate_size = (
                buffer_size + unit_size
                if additive and buffer.value
                else measure.of(candidate.value)
            )
            if buffer.value and candidate_size > size:
                raw_chunks.append(buffer)
                prefix = buffer.tail(measure, overlap)
                buffer = prefix.joined(unit_run).strip() if prefix.value else unit_run
                buffer_size = measure.of(buffer.value)
            else:
                buffer = candidate
                buffer_size = candidate_size
            while buffer_size > size:
                head = buffer.slice(0, len(measure.head(buffer.value, size)))
                raw_chunks.append(head)
                prefix = head.tail(measure, overlap)
                remainder = buffer.slice(len(head.value), len(buffer.value))
                buffer = prefix.joined(remainder).strip() if prefix.value else remainder
                buffer_size = measure.of(buffer.value)
    if buffer.value:
        raw_chunks.append(buffer)

    total = len(raw_chunks)
    if on_progress is not None:
        on_progress(0, total)

    offsets = RawOffsets(text)
    drafts: list[ChunkDraft] = []
    for raw in raw_chunks:
        tracked = raw.strip()
        cleaned = tracked.value
        if len(cleaned) < 2:
            continue
        found = tracked.span()
        span = (offsets.start(found[0]), offsets.end(found[1])) if found is not None else None
        drafts.append(
            ChunkDraft(
                index=len(drafts) + 1,
                content=cleaned,
                char_count=len(cleaned),
                token_count=count_terms(cleaned),
                char_start=span[0] if span is not None else None,
                char_end=span[1] if span is not None else None,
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
    unit: ChunkUnit | None = None,
    overlap: int | None = None,
) -> list[tuple[int, int] | None]:
    """Return each chunk's half-open character range in ``text``, in order.

    ``text`` is the normalized text the chunks were cut from (or, for stored
    chunks, the text ``reassemble_chunks`` rebuilds from them). Positions are
    found on the text with its whitespace removed, where every chunk is one
    contiguous run. With the profile the chunks were built with, a chunk that
    starts with the measured tail of the previous one is placed exactly where
    that overlap begins; otherwise it is the first match after the previous
    chunk's start. A chunk that cannot be found gets ``None``. The result is a
    pure function of its arguments, so the same text and chunks always give
    the same ranges.
    """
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

    measure = measure_for(unit) if unit is not None else None
    spans: list[tuple[int, int] | None] = []
    cursor = 0
    previous: tuple[str, int] | None = None
    for content in contents:
        needle = _compact(content)
        if not needle:
            spans.append(None)
            continue
        position = -1
        if measure is not None and overlap is not None:
            expected_start = _expected_start(content, previous, measure, overlap)
            if expected_start is not None and compact.startswith(needle, expected_start):
                position = expected_start
        if position < 0:
            position = compact.find(needle, cursor)
        if position < 0:
            spans.append(None)
            continue
        end = position + len(needle)
        spans.append((to_text(position), to_text(end - 1) + 1))
        cursor = position + 1
        previous = (content, end)
    return spans


def _expected_start(
    content: str,
    previous: tuple[str, int] | None,
    measure: ChunkMeasure,
    overlap: int,
) -> int | None:
    """Where a chunk starts if it repeats exactly the tail of the previous one."""
    if previous is None:
        return 0
    previous_content, previous_end = previous
    expected = measure.tail(previous_content, overlap)
    if not expected:
        return previous_end
    if not content.startswith(expected):
        return None
    return previous_end - len(_compact(expected))


def _longest_overlap(merged: str, content: str, limit: int) -> int:
    max_overlap = min(limit, len(merged), len(content))
    for size in range(max_overlap, 0, -1):
        if merged.endswith(content[:size]):
            return size
    return 0


def reassemble_chunks(
    contents: Sequence[str],
    *,
    unit: ChunkUnit | None,
    overlap: int | None,
) -> str:
    """Rebuild a document's text from its chunks, removing their overlap.

    With the profile the chunks were built with, the overlap each chunk
    repeats is exactly the measured tail of the previous chunk, so it is
    removed precisely. When that prefix is missing (an unknown profile or an
    edge case such as a dropped whitespace-only chunk) the longest suffix and
    prefix match of at least 16 characters is removed instead; otherwise the
    chunks are joined with a newline. The result can differ from the
    original text only in whitespace, which the chunker normalizes anyway.

    The pieces are collected in a list and joined once, and the overlap
    search looks only at the rebuilt text's tail, so the work is linear in
    the text's length.
    """
    parts = [content for content in contents if content]
    if not parts:
        return ""
    measure = measure_for(unit) if unit is not None else None
    pieces: list[str] = [parts[0]]
    # The last characters of the text rebuilt so far: every overlap test
    # reads at most this many characters from its end.
    window = max(_FALLBACK_OVERLAP_CHARS, overlap or 0)
    tail = parts[0][-window:]
    previous = parts[0]
    for content in parts[1:]:
        rest: str | None = None
        if measure is not None and overlap == 0:
            # A known profile without overlap repeats nothing; any match
            # between neighbours is real, repeated content.
            addition = f"\n{content}"
            pieces.append(addition)
            tail = (tail + addition)[-window:]
            previous = content
            continue
        if measure is not None and overlap:
            expected = measure.tail(previous, overlap)
            if expected and content.startswith(expected):
                rest = content[len(expected) :]
        if rest is None:
            # Never cap the search at the recorded overlap: files indexed
            # before the profile existed were stamped with the overlap
            # configured at migration time, which may be smaller than the
            # one they were built with, and a capped search would duplicate
            # the real overlap into the rebuilt text.
            size = _longest_overlap(tail, content, window)
            if size >= _MIN_FALLBACK_OVERLAP or (size and size == len(content)):
                rest = content[size:]
        if rest is None:
            addition = f"\n{content}"
        elif rest:
            separator = "" if rest.startswith(("\n", " ")) else "\n"
            addition = f"{separator}{rest}"
        else:
            addition = ""
        if addition:
            pieces.append(addition)
            tail = (tail + addition)[-window:]
        previous = content
    return "".join(pieces)


__all__ = [
    "CHARS",
    "TOKENS",
    "ChunkDraft",
    "ChunkMeasure",
    "ChunkUnit",
    "RawOffsets",
    "chunk_char_spans",
    "chunk_text",
    "locate_chunks",
    "measure_for",
    "normalize_document_text",
    "reassemble_chunks",
]
