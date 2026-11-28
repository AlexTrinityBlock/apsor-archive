"""The ``scope="self"`` mode of the archive tools: the librarian's own memories.

``search_knowledge``, ``read_timeline``, ``read_memory``, and ``history_message``
take ``scope``. ``"archive"`` (the default) is the archive exactly as before;
``"self"`` reads only the current librarian's own memories:

- her personal lore and the shared world knowledge every librarian carries,
- the life stories written for this person,
- her own past replies to this person (the replies stamped with her ref).

Self results never carry citation labels (no ``kind="file"`` sources, no
``[history:id]``): they are her memories, never archive evidence. Every element
says whose memory it is (``owner``, or ``known_by`` for world knowledge) or who
said it (``said_by`` plus ``own``), and results are ordered for a linear read:
lore by Archive year, undated lore in arc order, life stories by when they
were written, and replies by time.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from app.module.agent.domain.history_domain import HISTORY_MESSAGE_MAX_CHARS, HistoryMessage
from app.module.agent.domain.tool_args import (
    HistoryMessageScopedArgs,
    ReadMemoryScopedArgs,
    ReadTimelineScopedArgs,
    SearchKnowledgeScopedArgs,
)
from app.module.agent.domain.xml_domain import attributes, clipped_text, xml_text
from app.module.agent.exception.domain_error import (
    AgentNotOwnReplyError,
    AgentSelfMemoryNotFoundError,
    AgentSelfScopeUnavailableError,
)
from app.module.agent.protocol.companion_protocol import (
    CompanionOwnMemoriesProtocol,
    OwnMemory,
)
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.exception.domain_error import KnowledgeError

SELF_SCOPE = "self"
# Fixed, content-free note on every self result (deterministic bytes).
SELF_SCOPE_NOTE = (
    "These are your own memories as the librarian, not the person's archive. "
    "They carry no citation labels; never cite them as sources. They are listed "
    "in timeline order: lore by Archive year, undated memories after it, life "
    "stories by when they were written, and past replies by time."
)
MEMORY_KIND_LABELS = {
    "personal": "personal_memory",
    "world": "world_knowledge",
    "life_story": "life_story",
}
WORLD_KNOWN_BY = "every librarian"
SELF_SEARCH_MAX_RESULTS = 10
SELF_TIMELINE_MAX_LORE = 50
SELF_TIMELINE_MAX_REPLIES = 50
SELF_EXCERPT_CHARS = 600
SELF_MEMORY_MAX_CHARS = 4_000
SELF_REPLY_MAX_CHARS = 2_000


def is_self_scope(args: object) -> bool:
    """Return whether validated tool arguments ask for the librarian's own memories."""
    return getattr(args, "scope", None) == SELF_SCOPE


def _memories(services: AgentToolServices) -> CompanionOwnMemoriesProtocol:
    own = services.companion_memories
    if own is None:
        raise AgentSelfScopeUnavailableError()
    return own


def _open(name: str, values: dict[str, object]) -> str:
    return f"<{name}{attributes({k: v for k, v in values.items() if v is not None})}>"


def memory_element(
    memory: OwnMemory,
    owner: str,
    *,
    limit: int,
    focus: bool = False,
    relation: str | None = None,
) -> str:
    """Render one of her memories with whose memory it is and when it is set."""
    values: dict[str, object] = {
        "id": memory.id,
        "memory_kind": MEMORY_KIND_LABELS.get(memory.kind, memory.kind),
        "weight": memory.weight,
    }
    if memory.kind == "world":
        values["known_by"] = WORLD_KNOWN_BY
    else:
        values["owner"] = owner
    values["archive_era"] = memory.era
    values["archive_years"] = memory.years
    if memory.written_at is not None:
        values["written_at"] = memory.written_at.isoformat()
    if focus:
        values["focus"] = "true"
    values["relation"] = relation
    return (
        _open("librarian_memory", values)
        + clipped_text(memory.text, limit)
        + "</librarian_memory>"
    )


def _said_by(message: HistoryMessage) -> str:
    if message.role == "user":
        return "the person"
    return message.speaker_name or "the archive assistant"


def reply_element(
    message: HistoryMessage,
    my_ref: str,
    *,
    limit: int,
    focus: bool = False,
    relation: str | None = None,
) -> str:
    """Render one past message with who said it and whether it was her own."""
    own = message.role == "assistant" and message.speaker_ref == my_ref
    element = "past_reply" if message.role == "assistant" else "past_message"
    values: dict[str, object] = {
        "id": message.entry_id,
        "said_by": _said_by(message),
        "own": "true" if own else "false",
        "conversation_id": message.conversation_id,
        "said_at": message.created_at.isoformat(),
        "focus": "true" if focus else None,
        "relation": relation,
    }
    return _open(element, values) + clipped_text(message.content, limit) + f"</{element}>"


def _preamble(guidance: str) -> str:
    parts = [f"<self_scope_note>{xml_text(SELF_SCOPE_NOTE)}</self_scope_note>"]
    if guidance.strip():
        parts.append(f"<guidance>{xml_text(guidance.strip())}</guidance>")
    return "".join(parts)


def _memory_data(memory: OwnMemory) -> dict[str, Any]:
    return {
        "id": memory.id,
        "kind": memory.kind,
        "weight": memory.weight,
        "era": memory.era,
        "years": memory.years,
        "text": memory.text,
    }


def _reply_data(message: HistoryMessage, my_ref: str) -> dict[str, Any]:
    return {
        "entry_id": message.entry_id,
        "role": message.role,
        "said_by": _said_by(message),
        "own": message.role == "assistant" and message.speaker_ref == my_ref,
        "conversation_id": message.conversation_id,
        "time": message.created_at.isoformat(),
    }


async def _own_replies_for(
    services: AgentToolServices,
    own: CompanionOwnMemoriesProtocol,
    query: str,
    limit: int,
) -> list[HistoryMessage]:
    """Return her own past replies relevant to ``query``, oldest first."""
    try:
        result = await services.search_service.search(
            query,
            result_number=max(limit * 2, 4),
            include_history=True,
        )
    except KnowledgeError:
        return []
    entry_ids = list(dict.fromkeys(item.entry_id for item in result.history_results))
    messages = await services.history_service.read_messages(entry_ids)
    replies = [
        message
        for message in messages
        if message.role == "assistant" and message.speaker_ref == own.identity.ref
    ]
    cutoff = await own.said_since()
    if cutoff is not None:
        replies = [message for message in replies if message.created_at >= cutoff]
    order = {entry_id: index for index, entry_id in enumerate(entry_ids)}
    replies.sort(key=lambda message: order.get(message.entry_id, len(order)))
    chosen = replies[:limit]
    chosen.sort(key=lambda message: (message.created_at, message.entry_id))
    return chosen


async def self_search(
    args: SearchKnowledgeScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Search her own memories: lore, world knowledge, life stories, own replies."""
    own = _memories(services)
    owner = own.identity.name
    limit = min(args.result_number, SELF_SEARCH_MAX_RESULTS)
    query = " ".join(args.query.split())
    memories = await own.search_own(query, limit=limit, chronological=True)
    replies = await _own_replies_for(services, own, query, limit)
    parts = [
        _open(
            "self_memories",
            {
                "scope": SELF_SCOPE,
                "owner": owner,
                "query": query,
                "memory_count": len(memories),
                "own_reply_count": len(replies),
            },
        ),
        _preamble(await own.guidance()),
    ]
    parts.extend(memory_element(item, owner, limit=SELF_MEMORY_MAX_CHARS) for item in memories)
    parts.extend(
        reply_element(message, own.identity.ref, limit=SELF_REPLY_MAX_CHARS)
        for message in replies
    )
    parts.append("</self_memories>")
    data = {
        "scope": SELF_SCOPE,
        "query": query,
        "companion": {"ref": own.identity.ref, "name": owner},
        "lore": [_memory_data(item) for item in memories],
        "said": [_reply_data(message, own.identity.ref) for message in replies],
    }
    return "".join(parts), data, None


async def self_timeline(
    args: ReadTimelineScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """List her lore by Archive year, then her dated memories in the window by time."""
    own = _memories(services)
    owner = own.identity.name
    end = datetime(args.year, args.month, args.day, tzinfo=UTC) + timedelta(days=1)
    start = end - timedelta(days=args.day_range)
    page = await own.timeline_own(
        limit=SELF_TIMELINE_MAX_LORE,
        archive_year_start=args.archive_year_start,
    )
    stories = [
        story
        for story in await own.life_stories()
        if story.written_at is not None and start <= _aware(story.written_at) < end
    ]
    replies = await services.history_service.replies_by(
        own.identity.ref,
        start=start,
        end=end,
        limit=SELF_TIMELINE_MAX_REPLIES,
    )
    cutoff = await own.said_since()
    if cutoff is not None:
        replies = [message for message in replies if message.created_at >= cutoff]
    dated: list[tuple[datetime, int, str]] = [
        (_aware(story.written_at or start), 0, memory_element(
            story, owner, limit=SELF_EXCERPT_CHARS
        ))
        for story in stories
    ]
    dated.extend(
        (
            _aware(message.created_at),
            message.entry_id,
            reply_element(message, own.identity.ref, limit=SELF_EXCERPT_CHARS),
        )
        for message in replies
    )
    dated.sort(key=lambda item: (item[0], item[1]))
    lore_attrs: dict[str, object] = {
        "archive_year_start": args.archive_year_start,
        "lore_total": page.total,
        "lore_listed": len(page.memories),
        "lore_truncated": "true" if page.total > len(page.memories) else "false",
        "next_archive_year_start": page.next_archive_year_start,
    }
    window_attrs: dict[str, object] = {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "dated_memory_count": len(dated),
    }
    content = (
        _open("self_timeline", {"scope": SELF_SCOPE, "owner": owner})
        + _preamble(await own.guidance())
        + _open("lore_timeline", lore_attrs)
        + "".join(
            memory_element(item, owner, limit=SELF_EXCERPT_CHARS) for item in page.memories
        )
        + "</lore_timeline>"
        + _open("dated_memories", window_attrs)
        + "".join(element for _time, _order, element in dated)
        + "</dated_memories>"
        + "</self_timeline>"
    )
    data = {
        "scope": SELF_SCOPE,
        "companion": {"ref": own.identity.ref, "name": owner},
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "lore_total": page.total,
        "next_archive_year_start": page.next_archive_year_start,
        "lore": [_memory_data(item) for item in page.memories],
        "life_stories": [_memory_data(item) for item in stories],
        "said": [_reply_data(message, own.identity.ref) for message in replies],
    }
    return content, data, None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def self_read_memory(
    args: ReadMemoryScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Read one of her memories with its neighbours in timeline order."""
    own = _memories(services)
    owner = own.identity.name
    memory_id = str(args.memory_id)
    read = await own.read_own(memory_id, neighbours=args.memory_range)
    if read is None:
        raise AgentSelfMemoryNotFoundError(memory_id)
    content = (
        _open("self_memory", {"scope": SELF_SCOPE, "owner": owner, "focus_id": memory_id})
        + _preamble(await own.guidance())
        + "".join(
            memory_element(item, owner, limit=SELF_EXCERPT_CHARS, relation="before")
            for item in read.before
        )
        + memory_element(read.target, owner, limit=SELF_MEMORY_MAX_CHARS, focus=True)
        + "".join(
            memory_element(item, owner, limit=SELF_EXCERPT_CHARS, relation="after")
            for item in read.after
        )
        + "</self_memory>"
    )
    data = {
        "scope": SELF_SCOPE,
        "companion": {"ref": own.identity.ref, "name": owner},
        "memory_id": memory_id,
        "target": _memory_data(read.target),
        "before_ids": [item.id for item in read.before],
        "after_ids": [item.id for item in read.after],
    }
    return content, data, None


async def self_history_message(
    args: HistoryMessageScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Read one of her own past replies and its exchange, labeled by speaker."""
    own = _memories(services)
    my_ref = own.identity.ref
    result = await services.history_service.read_message(
        args.message_id,
        message_range=args.message_range,
    )
    target = result.target
    if target.role != "assistant" or target.speaker_ref != my_ref:
        raise AgentNotOwnReplyError(args.message_id)
    content = (
        _open(
            "self_exchange",
            {"scope": SELF_SCOPE, "owner": own.identity.name, "focus_id": target.entry_id},
        )
        + _preamble("")
        + "".join(
            reply_element(message, my_ref, limit=SELF_REPLY_MAX_CHARS, relation="before")
            for message in result.before
        )
        + reply_element(target, my_ref, limit=HISTORY_MESSAGE_MAX_CHARS, focus=True)
        + "".join(
            reply_element(message, my_ref, limit=SELF_REPLY_MAX_CHARS, relation="after")
            for message in result.after
        )
        + "</self_exchange>"
    )
    data = {
        "scope": SELF_SCOPE,
        "companion": {"ref": my_ref, "name": own.identity.name},
        "message_id": target.entry_id,
        "conversation_id": target.conversation_id,
        "messages": [
            _reply_data(message, my_ref) for message in [*result.before, target, *result.after]
        ],
    }
    return content, data, None


__all__ = [
    "SELF_SCOPE",
    "SELF_SCOPE_NOTE",
    "is_self_scope",
    "memory_element",
    "reply_element",
    "self_history_message",
    "self_read_memory",
    "self_search",
    "self_timeline",
]
