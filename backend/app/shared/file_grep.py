"""Cross-slice rules for the literal text search inside one file.

The knowledge file service runs the search and the agent's read_file tool
states and validates the same limits, so they live here instead of making the
agent import a knowledge module.
"""

import re

GREP_MIN_CHARS = 2
GREP_MAX_CHARS = 200
GREP_MAX_TERMS = 8
GREP_MAX_MATCHES = 20
GREP_SNIPPET_CHARS = 240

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


__all__ = [
    "GREP_MAX_CHARS",
    "GREP_MAX_MATCHES",
    "GREP_MAX_TERMS",
    "GREP_MIN_CHARS",
    "GREP_SNIPPET_CHARS",
    "parse_grep_terms",
]
