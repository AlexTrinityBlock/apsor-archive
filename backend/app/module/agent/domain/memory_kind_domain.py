"""What a memory-tool item is, as the ``kind`` field names it.

Every memory a memory tool returns says its kind, so the caller never guesses
from the shape of an id:

- ``memory``: a memory of the person's archive (scope ``archive``) or one the
  agent saved itself (scope ``self``);
- ``story``: a story memory, the librarians' shared, read-only story.

The set is closed and listed once here; a new kind is added to
``MemoryKind`` and ``MEMORY_KINDS`` together.
"""

from typing import Final, Literal, get_args

MemoryKind = Literal["memory", "story"]
MEMORY_KINDS: Final[tuple[MemoryKind, ...]] = get_args(MemoryKind)
KIND_MEMORY: Final[MemoryKind] = "memory"
KIND_STORY: Final[MemoryKind] = "story"


def memory_kind(*, is_story: bool) -> MemoryKind:
    """The kind of one row of the ``memory`` table."""
    return KIND_STORY if is_story else KIND_MEMORY


__all__ = ["KIND_MEMORY", "KIND_STORY", "MEMORY_KINDS", "MemoryKind", "memory_kind"]
