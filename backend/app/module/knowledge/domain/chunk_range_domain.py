"""Where a file's chunks sit in its text, for ``read_file``.

Every chunk window, page window, and grep hit states its chunk number out of
the file's total and its character range. New chunks store the range at
ingest (``chunk_text``): for a plain-text file it is an offset into the
decoded stored original, so ``original[start:end]`` is the exact text the
chunk came from. ``read_file`` shows that slice, not the cleaned chunk text
the index keeps for embeddings and search, so text copied from it matches the
file byte for byte. Chunks stored before ranges existed get theirs from a
background backfill (``ChunkRangeBackfill``), never on the request path:
a plain-text file's chunks are located in its original (``locate_chunks``),
other files' in the text ``reassemble_chunks`` rebuilds from their chunks.

Unindexed text (a reserved id whose job has not published yet, a text file
without stored chunks) is chunked on the fly by the indexer's own
``chunk_text``; ``grep_drafts`` then applies the same literal,
case-insensitive rule as the database grep.
"""

from collections.abc import Sequence

from app.module.knowledge.domain.chunking_domain import (
    ChunkDraft,
    chunk_char_spans,
    locate_chunks,
    reassemble_chunks,
)
from app.module.knowledge.domain.file_index_domain import parse_profile_key
from app.shared.text_grep import grep_hit

CharRange = tuple[int, int]


def _unique(contents: Sequence[tuple[int, str]]) -> list[tuple[int, str]]:
    unique: list[tuple[int, str]] = []
    seen: set[int] = set()
    for index, content in contents:
        if index in seen or not content:
            continue
        seen.add(index)
        unique.append((index, content))
    return unique


def derive_char_ranges(
    contents: Sequence[tuple[int, str]],
    chunk_profile: str | None,
    *,
    original: str | None = None,
) -> dict[int, CharRange]:
    """Derive ``{chunk_index: range}`` for one file's stored chunks.

    ``contents`` is one file's ``(chunk_index, content)`` pairs in order; a
    repeated index keeps its first row. ``chunk_profile`` is the file's stored
    profile key; without a recognised one the overlap is found by matching.
    With ``original`` (a plain-text file's decoded original) the chunks are
    placed in it and the ranges are offsets into it; otherwise they are
    offsets into the text rebuilt from the chunks.
    """
    unique = _unique(contents)
    if not unique:
        return {}
    parsed = parse_profile_key(chunk_profile)
    unit = parsed.unit if parsed is not None else None
    overlap = parsed.overlap if parsed is not None else None
    texts = [content for _index, content in unique]
    if original is not None:
        spans = locate_chunks(original, texts, unit=unit, overlap=overlap)
    else:
        text = reassemble_chunks(texts, unit=unit, overlap=overlap)
        spans = chunk_char_spans(text, texts, unit=unit, overlap=overlap)
    return {index: span for (index, _content), span in zip(unique, spans, strict=True) if span}


def verbatim_slice(original: str, start: int | None, end: int | None, content: str) -> str | None:
    """``original[start:end]`` when it is the chunk's text, else ``None``.

    The slice must hold exactly the chunk's non-whitespace characters: a
    range that does not (a file re-chunked from another text, a changed
    original) is never shown as if it were the chunk.
    """
    if start is None or end is None or not 0 <= start < end <= len(original):
        return None
    piece = original[start:end]
    if "".join(piece.split()) != "".join(content.split()):
        return None
    return piece


def verbatim_snippet(
    original: str,
    start: int,
    end: int,
    terms: Sequence[str],
    width: int,
) -> tuple[str, int, int]:
    """A ``width``-character window of ``original`` around a chunk's first hit.

    ``[start, end)`` is the chunk's range. The window is cut from the
    original exactly (no whitespace collapsing, no ellipsis), centred on the
    earliest case-insensitive hit of any term inside the chunk, and returned
    with its own ``(window_start, window_end)`` offsets.
    """
    piece = original[start:end]
    folded = piece.casefold()
    hit: tuple[int, int] | None = None
    if len(folded) == len(piece):
        for term in terms:
            index = folded.find(term.casefold())
            if index >= 0 and (hit is None or index < hit[0]):
                hit = (index, len(term))
    position, length = (start + hit[0], hit[1]) if hit is not None else (start, 0)
    width = max(width, length)
    half = max(0, (width - length) // 2)
    window_start = max(0, position - half)
    window_end = min(len(original), window_start + width)
    window_start = max(0, window_end - width)
    return original[window_start:window_end], window_start, window_end


def drafts_total_chars(drafts: Sequence[ChunkDraft]) -> int | None:
    """The length of the text a list of drafts was cut from (its last range end)."""
    ends = [draft.char_end for draft in drafts if draft.char_end is not None]
    return max(ends) if ends else None


def grep_drafts(drafts: Sequence[ChunkDraft], terms: Sequence[str]) -> list[ChunkDraft]:
    """The drafts that contain any term, literally and case-insensitively, in order."""
    return [draft for draft in drafts if grep_hit(draft.content, terms)[1] > 0]


__all__ = [
    "CharRange",
    "derive_char_ranges",
    "drafts_total_chars",
    "grep_drafts",
    "verbatim_slice",
    "verbatim_snippet",
]
