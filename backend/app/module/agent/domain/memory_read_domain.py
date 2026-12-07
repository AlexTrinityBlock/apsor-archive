"""One ``read_memory`` result item: a memory, its kind, and the slice read.

``read_memory`` reads the asked-for memory from ``offset`` and every other
memory it returns (a neighbour, a supersession link) from 0, each at most
``show_char_length`` characters (``app.shared.text.read_slice``). Each item
states its own ``kind``, ``total_chars``, and ``truncated``; the asked-for
memory also carries the full coordinate fields. Scope ``archive`` and scope
``self`` render with these same values.
"""

from dataclasses import dataclass
from typing import Any, Final, Literal

from app.module.agent.domain.memory_kind_domain import MemoryKind, memory_kind
from app.module.knowledge.schema.memory_schema import MemorySchema
from app.shared.text.read_slice import READ_UNIT, TextRead, read_text

# A neighbour's place relative to the asked-for memory, in time order.
Direction = Literal["before", "after"]
DIRECTION_BEFORE: Final[Direction] = "before"
DIRECTION_AFTER: Final[Direction] = "after"
# The mode of a memory read (spec §3): a memory is always read by offset.
MEMORY_READ_MODE: Final = "offset"


@dataclass(frozen=True)
class MemoryItemRead:
    """One memory with the part of its text this read returns."""

    memory: MemorySchema
    read: TextRead
    kind: MemoryKind
    direction: Direction | None = None

    @property
    def text(self) -> str:
        return self.read.text


def read_memory_item(
    memory: MemorySchema,
    *,
    length: int,
    offset: int = 0,
    direction: Direction | None = None,
) -> MemoryItemRead:
    """Read ``memory`` from ``offset`` for at most ``length`` characters."""
    return MemoryItemRead(
        memory=memory,
        read=read_text(memory.content, offset=offset, length=length),
        kind=memory_kind(is_story=memory.is_story, is_life_story=memory.is_life_story),
        direction=direction,
    )


def item_attributes(item: MemoryItemRead, *, target: bool = False) -> dict[str, object]:
    """XML attributes of one item; the asked-for memory carries every coordinate."""
    values: dict[str, object] = {
        "id": item.memory.memory_id,
        "kind": item.kind,
        "title": item.memory.title,
        "status": item.memory.status,
        "time": item.memory.update_time.isoformat(),
        "direction": item.direction,
    }
    if target:
        values.update(
            {
                "mode": MEMORY_READ_MODE,
                "unit": READ_UNIT,
                "total_chars": item.read.total_chars,
                "offset_start": item.read.offset_start,
                "offset_end": item.read.offset_end,
                "show_char_length": item.read.show_char_length,
                "requested_char_length": item.read.requested_char_length,
                "truncated": _bool(item.read.truncated),
                "next_offset": item.read.next_offset,
                "note": " ".join(item.read.notes) or None,
            }
        )
    else:
        values["total_chars"] = item.read.total_chars
        values["truncated"] = _bool(item.read.truncated)
    return values


def item_data(item: MemoryItemRead, *, target: bool = False) -> dict[str, Any]:
    """The tool data of one item (the same fields as its attributes)."""
    data: dict[str, Any] = {
        "memory_id": item.memory.memory_id,
        "kind": item.kind,
        "title": item.memory.title,
        "status": item.memory.status,
        "time": item.memory.update_time.isoformat(),
        "update_time": item.memory.update_time.isoformat(),
        "direction": item.direction,
        "total_chars": item.read.total_chars,
        "truncated": item.read.truncated,
        "content": item.read.text,
    }
    if target:
        data.update(
            {
                "mode": MEMORY_READ_MODE,
                **item.read.fields(),
                "notes": list(item.read.notes),
            }
        )
    return data


def _bool(value: bool) -> str:
    return "true" if value else "false"


__all__ = [
    "DIRECTION_AFTER",
    "DIRECTION_BEFORE",
    "MEMORY_READ_MODE",
    "Direction",
    "MemoryItemRead",
    "item_attributes",
    "item_data",
    "read_memory_item",
]
