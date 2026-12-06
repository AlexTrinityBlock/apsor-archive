"""One contiguous, non-overlapping slice of a text, by character offset.

``read_file`` and ``read_memory`` return their text the same way: a slice
``text[offset_start:offset_end]`` of the original text, counted in characters
(Python code points, never bytes), with one shared set of coordinate fields.
The unit is fixed (``READ_UNIT``); the length a caller may ask for is capped
at ``READ_MAX_CHARS`` and the cap is reported, never hidden.

Edge cases (spec §4): an offset past the end returns empty text with the
note ``offset_past_end`` and no error; a negative offset reads from 0 with
the note ``offset_clamped``; an empty text returns the note ``empty``.
"""

from dataclasses import dataclass
from typing import Any, Final

READ_UNIT: Final = "chars"
# The most characters one read returns (a file read, or each memory of a
# memory read). A larger request is clamped to it.
READ_MAX_CHARS: Final = 4_000

NOTE_EMPTY: Final = "empty"
NOTE_OFFSET_CLAMPED: Final = "offset_clamped"
NOTE_OFFSET_PAST_END: Final = "offset_past_end"


@dataclass(frozen=True)
class TextRead:
    """One read of a text: the slice and where it sits.

    ``offset_end`` is exclusive, so ``next_offset`` (where the next unread
    character starts) equals ``offset_end`` while ``truncated``.
    """

    text: str
    total_chars: int
    offset_start: int
    offset_end: int
    requested_char_length: int
    notes: tuple[str, ...] = ()

    @property
    def show_char_length(self) -> int:
        """The number of characters actually returned."""
        return self.offset_end - self.offset_start

    @property
    def truncated(self) -> bool:
        """Whether more text follows the slice."""
        return self.offset_end < self.total_chars

    @property
    def next_offset(self) -> int | None:
        """Where to continue reading, or ``None`` at the end of the text."""
        return self.offset_end if self.truncated else None

    def fields(self) -> dict[str, Any]:
        """The shared coordinate fields of a read result (spec §3)."""
        return {
            "unit": READ_UNIT,
            "total_chars": self.total_chars,
            "offset_start": self.offset_start,
            "offset_end": self.offset_end,
            "show_char_length": self.show_char_length,
            "requested_char_length": self.requested_char_length,
            "truncated": self.truncated,
            "next_offset": self.next_offset,
        }


def read_text(text: str, *, offset: int, length: int) -> TextRead:
    """Return ``text`` from ``offset`` for at most ``length`` characters.

    ``length`` must be positive (the tool arguments refuse anything else);
    above ``READ_MAX_CHARS`` it is clamped and ``requested_char_length``
    keeps the value asked for.
    """
    if length < 1:
        raise ValueError("length must be at least 1")
    total = len(text)
    notes: list[str] = []
    if offset < 0:
        notes.append(NOTE_OFFSET_CLAMPED)
        offset = 0
    if total == 0:
        notes.append(NOTE_EMPTY)
    elif offset >= total:
        notes.append(NOTE_OFFSET_PAST_END)
    start = min(offset, total)
    end = min(total, start + min(length, READ_MAX_CHARS))
    return TextRead(
        text=text[start:end],
        total_chars=total,
        offset_start=start,
        offset_end=end,
        requested_char_length=length,
        notes=tuple(notes),
    )


__all__ = [
    "NOTE_EMPTY",
    "NOTE_OFFSET_CLAMPED",
    "NOTE_OFFSET_PAST_END",
    "READ_MAX_CHARS",
    "READ_UNIT",
    "TextRead",
    "read_text",
]
