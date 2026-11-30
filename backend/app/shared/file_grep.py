"""The literal text search inside one file (``read_file`` ``grep``).

The rules are shared with the conversation-history grep and live in
``app.shared.text_grep``; this module keeps the original import path.
"""

from app.shared.text_grep import (
    GREP_MAX_CHARS,
    GREP_MAX_MATCHES,
    GREP_MAX_TERMS,
    GREP_MIN_CHARS,
    GREP_SNIPPET_CHARS,
    parse_grep_terms,
)

__all__ = [
    "GREP_MAX_CHARS",
    "GREP_MAX_MATCHES",
    "GREP_MAX_TERMS",
    "GREP_MIN_CHARS",
    "GREP_SNIPPET_CHARS",
    "parse_grep_terms",
]
