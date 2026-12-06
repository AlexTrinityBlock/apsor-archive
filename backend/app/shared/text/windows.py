"""The one chunking rule of the archive: fixed character windows.

Every indexed text (a file, a memory, an agent or story memory, a past
conversation message) is cut the same way. The text is normalized (line
endings to ``\\n``, NULs removed, outer whitespace trimmed), then walked in
``WINDOW_STRIDE_CHARS`` (224) steps; each window is the next
``WINDOW_CHARS`` (256) characters, so neighbouring windows share
``WINDOW_OVERLAP_CHARS`` (32) and a phrase across a boundary is still found
from both sides. A text at or below one window is one window. The last window
is emitted only when the previous one did not reach the end, so a
256-character text never grows a redundant tail. A whitespace-only window is
dropped and the 1-based ``index`` counts only the windows kept.

A window's ``content`` is exactly ``normalized[start:end]``: no stripping,
no sentence logic, no token estimate. Nothing about the shape is
configurable.
"""

from dataclasses import dataclass
from typing import Final

from app.shared.text.ngram import count_terms

WINDOW_CHARS: Final = 256
WINDOW_OVERLAP_CHARS: Final = 32
WINDOW_STRIDE_CHARS: Final = WINDOW_CHARS - WINDOW_OVERLAP_CHARS
# Bump when ``text_windows`` output changes for the same input.
WINDOW_VERSION: Final = "w1"
# The shape key a file version's chunks are stamped with
# (``file.chunk_profile``). A file carrying any other key was cut before the
# windows existed and is re-cut by the worker's index rebuild.
WINDOW_SHAPE: Final = f"windows:{WINDOW_CHARS}:{WINDOW_OVERLAP_CHARS}:{WINDOW_VERSION}"


@dataclass(frozen=True)
class TextWindow:
    """One window: its 1-based index and ``[start, end)`` in the normalized text."""

    index: int
    start: int
    end: int
    content: str
    char_count: int
    token_count: int


def normalize_window_text(value: str) -> str:
    """Normalize line endings, remove NULs, and trim outer whitespace."""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return normalized.strip()


def _window_bounds(length: int) -> list[tuple[int, int]]:
    """The ``[start, end)`` of every window of a normalized text of ``length``."""
    if length <= 0:
        return []
    if length <= WINDOW_CHARS:
        return [(0, length)]
    bounds: list[tuple[int, int]] = []
    start = 0
    while start < length:
        end = min(start + WINDOW_CHARS, length)
        bounds.append((start, end))
        if end >= length:
            break
        start += WINDOW_STRIDE_CHARS
    return bounds


def text_windows(value: str, *, normalized: bool = False) -> list[TextWindow]:
    """Cut ``value`` into fixed 256-character windows with a 32-character overlap.

    ``normalized=True`` says ``value`` is already normalized; the offsets are
    then offsets into ``value`` itself.
    """
    text = value if normalized else normalize_window_text(value)
    windows: list[TextWindow] = []
    for start, end in _window_bounds(len(text)):
        content = text[start:end]
        if not content.strip():
            continue
        windows.append(
            TextWindow(
                index=len(windows) + 1,
                start=start,
                end=end,
                content=content,
                char_count=len(content),
                token_count=count_terms(content),
            )
        )
    return windows


def join_windows(contents: list[str] | tuple[str, ...]) -> str:
    """Rebuild a text from its consecutive windows by dropping each overlap.

    Exact for windows cut by ``text_windows``; a window that does not start
    with the previous window's last 32 characters (a dropped whitespace-only
    window in between) is joined with a newline.
    """
    parts = [content for content in contents if content]
    if not parts:
        return ""
    pieces = [parts[0]]
    previous = parts[0]
    for content in parts[1:]:
        overlap = previous[-WINDOW_OVERLAP_CHARS:]
        if len(previous) == WINDOW_CHARS and content.startswith(overlap):
            pieces.append(content[WINDOW_OVERLAP_CHARS:])
        else:
            pieces.append(f"\n{content}")
        previous = content
    return "".join(pieces)


__all__ = [
    "WINDOW_CHARS",
    "WINDOW_OVERLAP_CHARS",
    "WINDOW_SHAPE",
    "WINDOW_STRIDE_CHARS",
    "WINDOW_VERSION",
    "TextWindow",
    "join_windows",
    "normalize_window_text",
    "text_windows",
]
