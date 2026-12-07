"""``read_memory`` for both scopes: the items read, their XML, and not-found repair.

Scope ``archive`` reads the person's memories and scope ``self`` the agent's
own pool; both read the asked-for memory from ``offset`` and every other
memory from 0, at most ``show_char_length`` characters each
(``memory_read_domain``), so the two scopes return the same fields.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.memory_read_domain import (
    DIRECTION_AFTER,
    DIRECTION_BEFORE,
    MemoryItemRead,
    item_attributes,
    item_data,
    read_memory_item,
)
from app.module.agent.domain.tool_args import ReadMemoryArgs
from app.module.agent.domain.xml_domain import attributes, xml_text
from app.module.agent.exception.domain_error import MemoryNotFoundInScopeError
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.exception.domain_error import KnowledgeError
from app.module.knowledge.schema.memory_schema import MemoryReadSchema


@dataclass(frozen=True)
class MemoryItemsRead:
    """Every memory one ``read_memory`` call returns, read."""

    target: MemoryItemRead
    before: tuple[MemoryItemRead, ...]
    after: tuple[MemoryItemRead, ...]
    supersedes: tuple[MemoryItemRead, ...]
    superseded_by: MemoryItemRead | None
    chain_ids: tuple[int, ...]


def memory_read_items(result: MemoryReadSchema, args: ReadMemoryArgs) -> MemoryItemsRead:
    """Read the target from ``args.offset`` and every other memory from 0."""
    length = args.show_char_length

    def other(memory: Any, direction: Any = None) -> MemoryItemRead:
        return read_memory_item(memory, length=length, direction=direction)

    return MemoryItemsRead(
        target=read_memory_item(result.target, length=length, offset=args.offset),
        before=tuple(other(item, DIRECTION_BEFORE) for item in result.neighbors_before),
        after=tuple(other(item, DIRECTION_AFTER) for item in result.neighbors_after),
        supersedes=tuple(other(item) for item in result.supersedes),
        superseded_by=other(result.superseded_by) if result.superseded_by is not None else None,
        chain_ids=tuple(item.memory_id for item in result.chain),
    )


def item_xml(name: str, item: MemoryItemRead, *, target: bool = False, **extra: object) -> str:
    """One memory element with its kind, coordinates, and the text read."""
    values = {**item_attributes(item, target=target), **extra}
    shown = {key: value for key, value in values.items() if value is not None}
    return f"<{name}{attributes(shown)}>{xml_text(item.text)}</{name}>"


def memory_items_xml(
    read: MemoryItemsRead,
    *,
    target_name: str,
    neighbour_name: str,
    focus: bool = False,
) -> str:
    """The target, its neighbours in time order, and its supersession links."""
    parts = [item_xml(neighbour_name, item) for item in read.before]
    parts.append(item_xml(target_name, read.target, target=True, focus="true" if focus else None))
    parts.extend(item_xml(neighbour_name, item) for item in read.after)
    if read.superseded_by is not None:
        parts.append(item_xml("superseded_by", read.superseded_by))
    parts.extend(item_xml("supersedes", item) for item in read.supersedes)
    return "".join(parts)


def memory_items_data(read: MemoryItemsRead) -> dict[str, Any]:
    """The tool data of a memory read: the target and every other item."""
    neighbours = [*read.before, *read.after]
    return {
        "target": item_data(read.target, target=True),
        "neighbors": [item_data(item) for item in neighbours],
        "neighbors_before": [item.memory.memory_id for item in read.before],
        "neighbors_after": [item.memory.memory_id for item in read.after],
        "supersedes": [item.memory.memory_id for item in read.supersedes],
        "superseded_by": (
            read.superseded_by.memory.memory_id if read.superseded_by is not None else None
        ),
        "chain": list(read.chain_ids),
    }


async def memory_not_found(
    scope: str,
    memory_id: int,
    services: AgentToolServices,
) -> MemoryNotFoundInScopeError:
    """The not-found error for ``(scope, memory_id)``, naming the other scope if it is there.

    The other scope is the same account's other memories (the person's
    archive, or the agent's own pool and its story memories), read through
    their own services; nothing outside the account is looked at.
    """
    other = "self" if scope == "archive" else "archive"
    service = (
        services.agent_memory_pool.memories
        if other == "self" and services.agent_memory_pool is not None
        else services.memory_service
        if other == "archive"
        else None
    )
    found = False
    if service is not None:
        try:
            await service.read_memory(memory_id, before=0, after=0, trace_history=False)
            found = True
        except KnowledgeError:
            found = False
    return MemoryNotFoundInScopeError(scope, memory_id, other_scope=other if found else None)


def ids(items: Sequence[MemoryItemRead]) -> list[int]:
    """The memory ids of some items, in order."""
    return [item.memory.memory_id for item in items]


__all__ = [
    "MemoryItemsRead",
    "ids",
    "item_xml",
    "memory_items_data",
    "memory_items_xml",
    "memory_not_found",
    "memory_read_items",
]
