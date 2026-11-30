"""Pure helpers for finding a literal substring inside one file's chunks."""

from collections.abc import Sequence

from app.shared.file_grep import (
    GREP_MAX_CHARS,
    GREP_MAX_MATCHES,
    GREP_MIN_CHARS,
    GREP_SNIPPET_CHARS,
)

ELLIPSIS = "…"
# Escape character for a literal LIKE/ILIKE pattern.
LIKE_ESCAPE = "\\"


def escape_like(value: str) -> str:
    """Escape ``value`` so LIKE/ILIKE matches it literally with ``LIKE_ESCAPE``."""
    return (
        value.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )


def grep_hit(
    content: str,
    terms: Sequence[str],
    width: int = GREP_SNIPPET_CHARS,
) -> tuple[str, int, list[str]]:
    """Return ``(snippet, match_count, hit_terms)`` for one matching chunk.

    ``hit_terms`` keeps the query order; the snippet is centred on the earliest
    hit of any term, and ``match_count`` totals the occurrences of every term.
    """
    folded = content.casefold()
    hit_terms: list[str] = []
    count = 0
    first: tuple[int, str] | None = None
    for term in terms:
        needle = term.casefold()
        index = folded.find(needle)
        if index < 0:
            continue
        hit_terms.append(term)
        count += folded.count(needle)
        if first is None or index < first[0]:
            first = (index, term)
    needle = first[1] if first is not None else (terms[0] if terms else "")
    return grep_snippet(content, needle, width), count, hit_terms


def grep_snippet(content: str, needle: str, width: int = GREP_SNIPPET_CHARS) -> str:
    """Return about ``width`` characters of ``content`` centred on the first hit.

    The comparison is case-insensitive like the database ILIKE. Whitespace is
    collapsed so a snippet stays on one line; an ellipsis marks each cut side.
    When the case-folded text no longer lines up (a rare Unicode length
    change), the snippet falls back to the opening of the chunk.
    """
    width = max(width, len(needle))
    folded = content.casefold()
    index = folded.find(needle.casefold()) if needle else 0
    if index < 0 or len(folded) != len(content):
        index = 0
    half = max(0, (width - len(needle)) // 2)
    start = max(0, index - half)
    end = min(len(content), start + width)
    start = max(0, end - width)
    snippet = " ".join(content[start:end].split())
    if start > 0:
        snippet = ELLIPSIS + snippet
    if end < len(content):
        snippet += ELLIPSIS
    return snippet


__all__ = [
    "GREP_MAX_CHARS",
    "GREP_MAX_MATCHES",
    "GREP_MIN_CHARS",
    "GREP_SNIPPET_CHARS",
    "LIKE_ESCAPE",
    "escape_like",
    "grep_hit",
    "grep_snippet",
]
