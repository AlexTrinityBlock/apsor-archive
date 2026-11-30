"""Literal multi-term text search rules shared by every grep the agent offers.

``read_file`` greps inside one file and ``history_message`` greps the account's
past conversation messages. Both parse a query the same way, match each term as
a literal, case-insensitive ``ILIKE`` substring, and show a snippet around the
first hit, so the rules live here instead of making one slice import another.
"""

import re
from collections.abc import Sequence

GREP_MIN_CHARS = 2
GREP_MAX_CHARS = 200
GREP_MAX_TERMS = 8
GREP_MAX_MATCHES = 20
GREP_SNIPPET_CHARS = 240

ELLIPSIS = "…"
# Escape character for a literal LIKE/ILIKE pattern.
LIKE_ESCAPE = "\\"

# A double-quoted phrase stays one term with its spaces; anything else splits
# on whitespace. An unmatched quote is treated as an ordinary character.
_TERM_PATTERN = re.compile(r'"([^"]*)"|(\S+)')


def parse_grep_terms(query: str) -> list[str]:
    """Split a grep query into its literal search terms.

    Terms are whitespace-separated; ``"a phrase"`` keeps its spaces. Terms
    shorter than ``GREP_MIN_CHARS`` are dropped, case-insensitive duplicates
    keep their first spelling, and at most ``GREP_MAX_TERMS`` remain, in the
    order written. An empty list means nothing searchable was given.
    """
    terms: list[str] = []
    seen: set[str] = set()
    for match in _TERM_PATTERN.finditer(query):
        phrase, word = match.groups()
        term = " ".join((phrase if phrase is not None else word).split())
        if len(term) < GREP_MIN_CHARS:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) == GREP_MAX_TERMS:
            break
    return terms


def escape_like(value: str) -> str:
    """Escape ``value`` so LIKE/ILIKE matches it literally with ``LIKE_ESCAPE``."""
    return (
        value.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )


def like_pattern(term: str) -> str:
    """Return the bound ``ILIKE`` pattern that finds ``term`` anywhere, literally."""
    return "%" + escape_like(term) + "%"


def grep_hit(
    content: str,
    terms: Sequence[str],
    width: int = GREP_SNIPPET_CHARS,
) -> tuple[str, int, list[str]]:
    """Return ``(snippet, match_count, hit_terms)`` for one matching text.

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
    change), the snippet falls back to the opening of the text.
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
    "ELLIPSIS",
    "GREP_MAX_CHARS",
    "GREP_MAX_MATCHES",
    "GREP_MAX_TERMS",
    "GREP_MIN_CHARS",
    "GREP_SNIPPET_CHARS",
    "LIKE_ESCAPE",
    "escape_like",
    "grep_hit",
    "grep_snippet",
    "like_pattern",
    "parse_grep_terms",
]
