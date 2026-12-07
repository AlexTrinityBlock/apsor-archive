"""What a memory-tool item is, as the ``kind`` field names it.

Every memory a memory tool returns says its kind, so the caller never guesses
from the shape of an id:

- ``memory``: a memory of the person's archive (scope ``archive``) or one the
  agent saved itself (scope ``self``);
- ``story``: a story memory, the librarians' shared, read-only story;
- ``life_story``: a life story the speaking librarian wrote for this person
  (scope ``self`` only, read-only).

The set is closed and listed once here; a new kind is added to
``MemoryKind`` and ``MEMORY_KINDS`` together.
"""

from typing import Final, Literal, get_args

MemoryKind = Literal["memory", "story", "life_story"]
MEMORY_KINDS: Final[tuple[MemoryKind, ...]] = get_args(MemoryKind)
KIND_MEMORY: Final[MemoryKind] = "memory"
KIND_STORY: Final[MemoryKind] = "story"
KIND_LIFE_STORY: Final[MemoryKind] = "life_story"


def memory_kind(*, is_story: bool, is_life_story: bool = False) -> MemoryKind:
    """The kind of one row of the ``memory`` table."""
    if is_story:
        return KIND_STORY
    return KIND_LIFE_STORY if is_life_story else KIND_MEMORY


__all__ = [
    "KIND_LIFE_STORY",
    "KIND_MEMORY",
    "KIND_STORY",
    "MEMORY_KINDS",
    "MemoryKind",
    "memory_kind",
]
