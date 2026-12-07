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
from typing import Any, Final, Protocol

READ_UNIT: Final = "chars"
# The most characters one read returns (a file read, or each memory of a
# memory read). A larger request is clamped to it.
READ_MAX_CHARS: Final = 4_000
# The most neighbouring memories one read_memory call walks, each way.
MEMORY_WALK_MAX: Final = 10

# The retired read arguments and what replaces them (the agent tools and
# the REST tool facade answer with the same words).
CHUNK_RANGE_REMOVED: Final = (
    "was removed. A read is one contiguous slice of the text: chunk (or page) "
    "starts at that chunk, show_char_length (at most 4000) says how much to "
    "read, and offset reads before or after any result "
    "(offset=next_offset continues)"
)
OFFSET_CHUNK_CONFLICT: Final = (
    "Pass offset or chunk, not both. chunk starts at that chunk's first "
    "character; every result gives its offset_start, so read on with "
    "offset alone."
)
MEMORY_RANGE_RENAMED: Final = (
    "was renamed memory_walk, a signed number of neighbouring memories: "
    "negative reads that many earlier memories, positive that many newer "
    "ones, 0 none (-10 to 10). Both sides take two calls, for example "
    "memory_walk=-3 and then memory_walk=3"
)

NOTE_EMPTY: Final = "empty"
NOTE_OFFSET_CLAMPED: Final = "offset_clamped"
NOTE_OFFSET_PAST_END: Final = "offset_past_end"


class ReadCoordinates(Protocol):
    """Anything that reports where a read sits (a ``TextRead``, a file read)."""

    @property
    def total_chars(self) -> int: ...
    @property
    def offset_start(self) -> int: ...
    @property
    def offset_end(self) -> int: ...
    @property
    def show_char_length(self) -> int: ...
    @property
    def requested_char_length(self) -> int: ...
    @property
    def truncated(self) -> bool: ...
    @property
    def next_offset(self) -> int | None: ...


def coordinate_fields(read: ReadCoordinates) -> dict[str, Any]:
    """The shared coordinate fields of a read result (spec §3), in their fixed order."""
    return {
        "unit": READ_UNIT,
        "total_chars": read.total_chars,
        "offset_start": read.offset_start,
        "offset_end": read.offset_end,
        "show_char_length": read.show_char_length,
        "requested_char_length": read.requested_char_length,
        "truncated": read.truncated,
        "next_offset": read.next_offset,
    }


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
        return coordinate_fields(self)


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
    "CHUNK_RANGE_REMOVED",
    "MEMORY_RANGE_RENAMED",
    "MEMORY_WALK_MAX",
    "NOTE_EMPTY",
    "NOTE_OFFSET_CLAMPED",
    "NOTE_OFFSET_PAST_END",
    "OFFSET_CHUNK_CONFLICT",
    "READ_MAX_CHARS",
    "READ_UNIT",
    "ReadCoordinates",
    "TextRead",
    "coordinate_fields",
    "read_text",
]
