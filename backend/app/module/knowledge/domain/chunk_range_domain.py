"""Where a file's chunks sit in its text, for ``read_file``.

Every chunk window, page window, and grep hit states its chunk number out of
the file's total and its character range in the file's text. New chunks store
the range at ingest (``chunk_text``). For chunks stored before ranges were
recorded, the range is derived here from the file's own stored chunks: the
text is rebuilt with ``reassemble_chunks`` and every chunk placed in it with
``chunk_char_spans``, so the same chunks always give the same ranges.

Unindexed text (a file whose latest text the index does not hold yet) is
chunked on the fly by the indexer's own ``chunk_text``; ``grep_drafts`` then
applies the same literal, case-insensitive rule as the database grep.
"""

from collections.abc import Sequence

from app.module.knowledge.domain.chunking_domain import (
    ChunkDraft,
    chunk_char_spans,
    reassemble_chunks,
)
from app.module.knowledge.domain.file_index_domain import parse_profile_key
from app.shared.text_grep import grep_hit

CharRange = tuple[int, int]


def derive_char_ranges(
    contents: Sequence[tuple[int, str]],
    chunk_profile: str | None,
) -> tuple[dict[int, CharRange], int | None]:
    """Derive ``{chunk_index: range}`` and the text length from stored chunks.

    ``contents`` is one file's ``(chunk_index, content)`` pairs in order; a
    repeated index keeps its first row. ``chunk_profile`` is the file's stored
    profile key; without a recognised one the overlap is found by matching.
    """
    unique: list[tuple[int, str]] = []
    seen: set[int] = set()
    for index, content in contents:
        if index in seen or not content:
            continue
        seen.add(index)
        unique.append((index, content))
    if not unique:
        return {}, None
    parsed = parse_profile_key(chunk_profile)
    unit = parsed.unit if parsed is not None else None
    overlap = parsed.overlap if parsed is not None else None
    texts = [content for _index, content in unique]
    text = reassemble_chunks(texts, unit=unit, overlap=overlap)
    spans = chunk_char_spans(text, texts, unit=unit, overlap=overlap)
    ranges = {index: span for (index, _content), span in zip(unique, spans, strict=True) if span}
    return ranges, max((end for _start, end in ranges.values()), default=None)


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
]
