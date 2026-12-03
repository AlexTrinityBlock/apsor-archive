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
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.shared.text.ngram import count_terms
from app.shared.text.token_estimate import estimate_tokens, token_spans

ChunkUnit = Literal["chars", "tokens"]

_SENTENCE_BREAK = re.compile(r"(?<=[.!?;])(?=\s|$)|(?<=[。！？；])|(?<=[\n])")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n+")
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


def normalize_document_text(text: str) -> str:
    """Normalize line endings, remove NULs, and trim outer whitespace."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return normalized.strip()


def _sentences(text: str) -> list[str]:
    units: list[str] = []
    for paragraph in _PARAGRAPH_BREAK.split(text):
        for piece in _SENTENCE_BREAK.split(paragraph):
            sentence = piece.strip()
            if sentence:
                units.append(sentence)
    return units


def _split_long_unit(value: str, size: int, measure: ChunkMeasure) -> list[str]:
    pieces: list[str] = []
    remaining = value
    while measure.of(remaining) > size:
        head = measure.head(remaining, size)
        pieces.append(head)
        remaining = remaining[len(head) :]
    if remaining:
        pieces.append(remaining)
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

    raw_chunks: list[str] = []
    buffer = ""
    buffer_size = 0
    for sentence in _sentences(normalized):
        sentence_size = measure.of(sentence)
        units = _split_long_unit(sentence, size, measure) if sentence_size > size else [sentence]
        for unit_text in units:
            unit_size = sentence_size if len(units) == 1 else measure.of(unit_text)
            candidate = f"{buffer}\n{unit_text}".strip() if buffer else unit_text
            # Token counts are additive across the whitespace join; characters
            # are measured on the joined string exactly as they always were.
            candidate_size = (
                buffer_size + unit_size if additive and buffer else measure.of(candidate)
            )
            if buffer and candidate_size > size:
                raw_chunks.append(buffer)
                prefix = measure.tail(buffer, overlap)
                buffer = f"{prefix}\n{unit_text}".strip() if prefix else unit_text
                buffer_size = measure.of(buffer)
            else:
                buffer = candidate
                buffer_size = candidate_size
            while buffer_size > size:
                head = measure.head(buffer, size)
                raw_chunks.append(head)
                prefix = measure.tail(head, overlap)
                remainder = buffer[len(head) :]
                buffer = f"{prefix}\n{remainder}".strip() if prefix else remainder
                buffer_size = measure.of(buffer)
    if buffer:
        raw_chunks.append(buffer)

    total = len(raw_chunks)
    if on_progress is not None:
        on_progress(0, total)

    drafts: list[ChunkDraft] = []
    for content in raw_chunks:
        cleaned = content.strip()
        if len(cleaned) < 2:
            continue
        drafts.append(
            ChunkDraft(
                index=len(drafts) + 1,
                content=cleaned,
                char_count=len(cleaned),
                token_count=count_terms(cleaned),
            )
        )
        if on_progress is not None:
            on_progress(len(drafts), total)
    return drafts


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
    """
    parts = [content for content in contents if content]
    if not parts:
        return ""
    measure = measure_for(unit) if unit is not None else None
    merged = parts[0]
    previous = parts[0]
    for content in parts[1:]:
        rest: str | None = None
        if measure is not None and overlap == 0:
            # A known profile without overlap repeats nothing; any match
            # between neighbours is real, repeated content.
            merged = f"{merged}\n{content}"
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
            limit = max(_FALLBACK_OVERLAP_CHARS, overlap or 0)
            size = _longest_overlap(merged, content, limit)
            if size >= _MIN_FALLBACK_OVERLAP or (size and size == len(content)):
                rest = content[size:]
        if rest is None:
            merged = f"{merged}\n{content}"
        elif rest:
            separator = "" if rest.startswith(("\n", " ")) else "\n"
            merged = f"{merged}{separator}{rest}"
        previous = content
    return merged


__all__ = [
    "CHARS",
    "TOKENS",
    "ChunkDraft",
    "ChunkMeasure",
    "ChunkUnit",
    "chunk_text",
    "measure_for",
    "normalize_document_text",
    "reassemble_chunks",
]
