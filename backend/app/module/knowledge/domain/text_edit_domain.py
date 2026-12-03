"""Pure rules of the agent's ``text_edit`` tool: which files, how big, what change.

``text_edit(path, old_str, new_str)`` has exactly four cases, decided here
without I/O so they are unit-testable:

* the file does not exist and ``old_str`` is empty: create it with ``new_str``;
* the file does not exist and ``old_str`` is not empty: file not found;
* the file exists and ``old_str`` is not empty: replace the one occurrence of
  ``old_str`` (zero or several occurrences are refused, with the count);
* the file exists and ``old_str`` is empty: refused, so a whole file is never
  overwritten by accident (a full rewrite passes the whole old text).

Only plain-text files on the allowlist may be written, the stored original
must decode as UTF-8 without NUL bytes, and the resulting file is capped at
``TEXT_EDIT_MAX_BYTES``. Both limits live in ``app.shared.text_edit_limits``
because the agent's tool schema states them too.
"""

import difflib
import re
from dataclasses import dataclass
from itertools import islice
from typing import Literal

from app.module.knowledge.exception.domain_error import (
    TextEditAmbiguousMatchError,
    TextEditEmptyResultError,
    TextEditFileNotFoundError,
    TextEditNoChangeError,
    TextEditNoMatchError,
    TextEditNotTextError,
    TextEditOverwriteRefusedError,
    TextEditTooLargeError,
    TextEditUnsupportedTypeError,
)
from app.shared.text_edit_limits import TEXT_EDIT_EXTENSIONS as SHARED_TEXT_EDIT_EXTENSIONS
from app.shared.text_edit_limits import TEXT_EDIT_MAX_BYTES

TEXT_EDIT_EXTENSIONS = frozenset(SHARED_TEXT_EDIT_EXTENSIONS)
# How many similar file paths a "file not found" error lists.
TEXT_EDIT_SIMILAR_LIMIT = 5
# Verbatim text a result or a "not found" error quotes back to the model.
TEXT_EDIT_EXCERPT_CHARS = 3_000
# Lines of context around an edit in the success snippet.
TEXT_EDIT_SNIPPET_LINES = 3
# A similar-line search stops after this many lines of a very long file.
_NEAREST_MAX_LINES = 20_000

TextEditAction = Literal["created", "edited"]


@dataclass(frozen=True)
class TextEditChange:
    """The decided change: the action and the complete new file text."""

    action: TextEditAction
    content: str
    # The edited region with a few lines around it, verbatim from the new
    # content (``None`` for a created file, whose content the caller wrote).
    snippet: str | None = None

    @property
    def size_bytes(self) -> int:
        return len(self.content.encode("utf-8"))


def require_text_edit_extension(suffix: str) -> None:
    """Refuse a path whose extension is not a writable plain-text format."""
    if suffix not in TEXT_EDIT_EXTENSIONS:
        raise TextEditUnsupportedTypeError(suffix, sorted(TEXT_EDIT_EXTENSIONS))


def decode_text_original(data: bytes, *, path: str) -> str:
    """Decode a stored original for editing; binary or non-UTF-8 bytes are refused.

    The decode is strict and lossless: a leading byte-order mark stays in the
    text as U+FEFF and is written back unchanged.
    """
    if b"\x00" in data:
        raise TextEditNotTextError(path)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TextEditNotTextError(path) from exc


def apply_text_edit(
    current: str | None,
    old_str: str,
    new_str: str,
    *,
    path: str,
    similar: tuple[str, ...] = (),
) -> TextEditChange:
    """Decide one edit. ``current`` is ``None`` when no file exists at ``path``.

    ``similar`` names existing files with a similar path, listed in the
    not-found error so a typo is noticed.
    """
    if current is None:
        if old_str:
            raise TextEditFileNotFoundError(path, similar)
        change = TextEditChange(action="created", content=new_str)
    else:
        if not old_str:
            raise TextEditOverwriteRefusedError(path)
        if old_str == new_str:
            raise TextEditNoChangeError(path)
        count = current.count(old_str)
        if count == 0:
            nearest, whitespace_only = nearest_text(current, old_str)
            raise TextEditNoMatchError(path, nearest, whitespace_only=whitespace_only)
        if count > 1:
            raise TextEditAmbiguousMatchError(path, count)
        start = current.index(old_str)
        content = current[:start] + new_str + current[start + len(old_str) :]
        change = TextEditChange(
            action="edited",
            content=content,
            snippet=edit_snippet(content, start, start + len(new_str)),
        )
    if not change.content.strip():
        raise TextEditEmptyResultError(path)
    if change.size_bytes > TEXT_EDIT_MAX_BYTES:
        raise TextEditTooLargeError(change.size_bytes, TEXT_EDIT_MAX_BYTES)
    return change


def _clip(value: str, limit: int = TEXT_EDIT_EXCERPT_CHARS) -> str:
    return value if len(value) <= limit else value[:limit]


def edit_snippet(content: str, start: int, end: int) -> str:
    """The lines from ``start`` to ``end`` of ``content`` plus a few around them."""
    lines = content.split("\n")
    first = content.count("\n", 0, start)
    last = content.count("\n", 0, end)
    low = max(0, first - TEXT_EDIT_SNIPPET_LINES)
    high = last + TEXT_EDIT_SNIPPET_LINES + 1
    return _clip("\n".join(lines[low:high]))


def nearest_text(current: str, old_str: str) -> tuple[str | None, bool]:
    """Quote the current text ``old_str`` was probably meant to match.

    Returns ``(text, True)`` when ``old_str`` matches exactly once with
    whitespace and line breaks ignored (the model often copies text whose
    spacing the search index normalized), else the lines around the line most
    similar to the first line of ``old_str`` and ``False``, or ``(None,
    False)`` when nothing is close. The text is verbatim and bounded.
    """
    words = old_str.split()
    if words:
        pattern = re.compile(r"\s+".join(re.escape(word) for word in words))
        matches = list(islice(pattern.finditer(current), 2))
        if len(matches) == 1:
            return _clip(matches[0].group(0)), True
    first = next((line.strip() for line in old_str.splitlines() if line.strip()), "")
    lines = current.splitlines(keepends=True)[:_NEAREST_MAX_LINES]
    if not first or not lines:
        return None, False
    stripped = [line.strip() for line in lines]
    best = difflib.get_close_matches(first, stripped, n=1, cutoff=0.6)
    if not best:
        return None, False
    index = stripped.index(best[0])
    span = old_str.count("\n") + 1
    window = lines[max(0, index - 2) : index + span + 2]
    return _clip("".join(window)), False
