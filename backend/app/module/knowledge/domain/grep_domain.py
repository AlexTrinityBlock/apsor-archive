"""Pure helpers for finding a literal substring inside one file's chunks.

The rules are shared with the conversation-history grep and live in
``app.shared.text_grep``; this module keeps the knowledge slice's import path.
"""

from app.shared.text_grep import (
    ELLIPSIS,
    GREP_MAX_CHARS,
    GREP_MAX_MATCHES,
    GREP_MIN_CHARS,
    GREP_SNIPPET_CHARS,
    LIKE_ESCAPE,
    escape_like,
    grep_hit,
    grep_snippet,
)

__all__ = [
    "ELLIPSIS",
    "GREP_MAX_CHARS",
    "GREP_MAX_MATCHES",
    "GREP_MIN_CHARS",
    "GREP_SNIPPET_CHARS",
    "LIKE_ESCAPE",
    "escape_like",
    "grep_hit",
    "grep_snippet",
]
