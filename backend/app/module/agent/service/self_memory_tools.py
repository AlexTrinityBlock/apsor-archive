"""The ``scope="self"`` mode of the archive tools: the agent's own memories.

``search_knowledge``, ``read_timeline``, ``read_memory``, and ``history_message``
take ``scope``. ``"archive"`` (the default) is the person's archive exactly as
before; ``"self"`` reads the agent's own memory instead, the mirror image of
the person's memories:

- the account's **agent memory pool**: the memories the agent wrote itself
  (``save_memory`` with ``subject="agent"``) and the **story memories** of the
  account's story language (the librarians' central story, read-only). Every
  librarian of the account and the plain assistant share this one pool. It is
  the same memory table, supersession chain, timeline, and hybrid search as
  the person's memories, filtered to the pool in SQL;
- while a librarian speaks: the life stories written for this person and her
  own past replies to this person.

``search_knowledge`` ranks the pool (lexical + vector, fused) and her replies.
``read_timeline`` pages through the pool in timeline order and lists her
replies in the date window. ``read_memory`` opens a pool memory by its number
(with neighbours and its supersession chain) or a life story by its id;
``history_message`` opens one of her past replies (``grep`` finds words in
them).

Self results never carry citation labels (no ``[memory:id]``, no
``[history:id]``): they are the agent's own memories, never archive evidence.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from app.module.agent.domain.history_domain import HISTORY_MESSAGE_MAX_CHARS, HistoryMessage
from app.module.agent.domain.memory_kind_domain import memory_kind
from app.module.agent.domain.tool_args import (
    HistoryMessageScopedArgs,
    ReadMemoryScopedArgs,
    ReadTimelineScopedArgs,
    SearchKnowledgeScopedArgs,
)
from app.module.agent.domain.tool_catalog import DEFAULT_SEARCH_RESULT_NUMBER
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
from app.module.agent.protocol.tool_service_protocol import (
    AgentMemoryPoolToolProtocol,
    AgentToolServices,
    ScoredPoolWindowProtocol,
)
from app.module.agent.service.memory_read_tools import (
    ids,
    item_xml,
    memory_items_data,
    memory_not_found,
    memory_read_items,
)
from app.module.knowledge.exception.domain_error import KnowledgeError
from app.module.knowledge.schema.memory_schema import MemorySchema
from app.shared.text.overlap import overlap_scores, rrf_fuse
from app.shared.text_grep import GREP_MAX_MATCHES
from app.shared.time import utcnow

SELF_SCOPE = "self"
# Fixed, content-free note on every self result (deterministic bytes).
SELF_SCOPE_NOTE = (
    "These are your own memories, not the person's archive: the memories you "
    "saved yourself, the story memories of the librarians (read-only), and, "
    "while a librarian speaks, the life stories written for this person and her "
    "own past replies. They carry no citation labels; never cite them as sources. "
    "If what you need is not here, look again with other words or read your "
    "timeline before you decide that you do not remember it."
)
PLAIN_OWNER = "the archive assistant"
LIFE_STORY_WRITTEN_FOR = "this person"
SELF_SEARCH_MAX_RESULTS = 10
SELF_TIMELINE_MAX_REPLIES = 50
SELF_TIMELINE_PAGE_SIZE = 60
SELF_TIMELINE_EXCERPT_CHARS = 320
SELF_EXCERPT_CHARS = 600
SELF_LIFE_STORY_MAX_CHARS = 4_000
SELF_REPLY_MAX_CHARS = 2_000
# Her most recent replies scored lexically beside the archive's history lane.
SELF_REPLY_POOL = 200
SELF_REPLY_RRF_K = 10
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def is_self_scope(args: object) -> bool:
    """Return whether validated tool arguments ask for the agent's own memories."""
    return getattr(args, "scope", None) == SELF_SCOPE


def _pool(services: AgentToolServices) -> AgentMemoryPoolToolProtocol:
    pool = services.agent_memory_pool
    if pool is None:
        raise AgentSelfScopeUnavailableError()
    return pool


def _librarian(services: AgentToolServices) -> CompanionOwnMemoriesProtocol | None:
    return services.companion_memories


def _owner(services: AgentToolServices) -> str:
    own = _librarian(services)
    return own.identity.name if own is not None else PLAIN_OWNER


def _open(name: str, values: dict[str, object]) -> str:
    return f"<{name}{attributes({k: v for k, v in values.items() if v is not None})}>"


def agent_memory_element(
    memory: MemorySchema,
    *,
    limit: int,
    focus: bool = False,
    relation: str | None = None,
) -> str:
    """Render one whole memory of the agent pool (its own, or a story memory)."""
    return (
        _open("agent_memory", _agent_memory_values(memory, focus=focus, relation=relation))
        + clipped_text(memory.content, limit)
        + "</agent_memory>"
    )


def agent_memory_window_element(window: ScoredPoolWindowProtocol) -> str:
    """Render one window of a pool memory, a self search hit."""
    values = _agent_memory_values(window.memory)
    values["chunk"] = window.chunk
    values["memory_chars"] = len(window.memory.content)
    return _open("agent_memory", values) + xml_text(window.content) + "</agent_memory>"


def _agent_memory_values(
    memory: MemorySchema,
    *,
    focus: bool = False,
    relation: str | None = None,
) -> dict[str, object]:
    return {
        "id": memory.memory_id,
        "title": memory.title,
        "kind": memory_kind(is_story=memory.is_story),
        "status": memory.status,
        "time": memory.update_time.isoformat(),
        "superseded_by": memory.superseded_by_id,
        "focus": "true" if focus else None,
        "relation": relation,
    }


def life_story_element(
    story: OwnMemory,
    owner: str,
    *,
    limit: int,
    focus: bool = False,
) -> str:
    """Render one life story written for this person."""
    values: dict[str, object] = {
        "id": story.id,
        "weight": story.weight,
        "owner": owner,
        "written_for": LIFE_STORY_WRITTEN_FOR,
        "written_at": story.written_at.isoformat() if story.written_at else None,
        "focus": "true" if focus else None,
    }
    return _open("life_story", values) + clipped_text(story.text, limit) + "</life_story>"


def _said_by(message: HistoryMessage) -> str:
    if message.role == "user":
        return "the person"
    return message.speaker_name or PLAIN_OWNER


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


async def _guidance(services: AgentToolServices) -> str:
    own = _librarian(services)
    return await own.guidance() if own is not None else ""


def _memory_data(memory: MemorySchema) -> dict[str, Any]:
    return {
        "id": memory.memory_id,
        "kind": memory_kind(is_story=memory.is_story),
        "title": memory.title,
        "story": memory.is_story,
        "status": memory.status,
        "time": memory.update_time.isoformat(),
        "text": memory.content,
    }


def _window_data(window: ScoredPoolWindowProtocol) -> dict[str, Any]:
    return {**_memory_data(window.memory), "chunk": window.chunk, "text": window.content}


def _story_data(story: OwnMemory) -> dict[str, Any]:
    return {
        "id": story.id,
        "weight": story.weight,
        "written_at": story.written_at.isoformat() if story.written_at else None,
        "text": story.text,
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


def _companion_data(services: AgentToolServices) -> dict[str, Any] | None:
    own = _librarian(services)
    if own is None:
        return None
    return {"ref": own.identity.ref, "name": own.identity.name}


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _own_replies_for(
    services: AgentToolServices,
    own: CompanionOwnMemoriesProtocol,
    query: str,
    limit: int,
) -> list[HistoryMessage]:
    """Return her own past replies relevant to ``query``, oldest first.

    Two lanes are fused by reciprocal rank: the archive's hybrid history lane
    (kept to her replies) and a lexical lane over her most recent replies.
    """
    my_ref = own.identity.ref
    cutoff = await own.said_since()
    try:
        result = await services.search_service.search(
            query,
            result_number=max(limit * 2, 4),
            include_history=False,
        )
        history_ids = list(dict.fromkeys(item.entry_id for item in result.history_results))
    except KnowledgeError:
        history_ids = []
    found = await services.history_service.read_messages(history_ids) if history_ids else []
    recent = await services.history_service.replies_by(
        my_ref,
        start=_aware(cutoff) if cutoff is not None else _EPOCH,
        end=utcnow() + timedelta(days=1),
        limit=SELF_REPLY_POOL,
        newest_first=True,
    )

    def mine(message: HistoryMessage) -> bool:
        return (
            message.role == "assistant"
            and message.speaker_ref == my_ref
            and (cutoff is None or _aware(message.created_at) >= _aware(cutoff))
        )

    pool = {message.entry_id: message for message in [*recent, *found] if mine(message)}
    if not pool:
        return []
    history_order = [entry_id for entry_id in history_ids if entry_id in pool]
    history_lane = {
        entry_id: float(len(history_order) - rank) for rank, entry_id in enumerate(history_order)
    }
    lexical = overlap_scores(query, {key: message.content for key, message in pool.items()})
    lexical_lane = {key: score for key, score in lexical.items() if score > 0}
    fused = rrf_fuse([history_lane, lexical_lane], k=SELF_REPLY_RRF_K)
    chosen = [pool[key] for key in sorted(fused, key=lambda key: (-fused[key], key))[:limit]]
    chosen.sort(key=lambda message: (_aware(message.created_at), message.entry_id))
    return chosen


async def _matching_life_stories(
    own: CompanionOwnMemoriesProtocol,
    query: str,
    limit: int,
) -> list[OwnMemory]:
    stories = await own.life_stories()
    if not stories:
        return []
    scores = overlap_scores(query, {story.id: story.text for story in stories})
    chosen = [story for story in stories if scores.get(story.id, 0.0) > 0]
    chosen.sort(key=lambda story: (-scores[story.id], story.id))
    return chosen[:limit]


async def self_search(
    args: SearchKnowledgeScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Search the agent's own memories (and, with a librarian, her life stories and replies)."""
    pool = _pool(services)
    own = _librarian(services)
    limit = min(
        args.result_number if args.result_number is not None else DEFAULT_SEARCH_RESULT_NUMBER,
        SELF_SEARCH_MAX_RESULTS,
    )
    query = " ".join(args.query.split())
    # Each hit is one window of a memory; a linear read lists the best
    # windows in timeline order.
    windows = sorted(
        await pool.search_windows(query, limit=limit),
        key=lambda window: (
            _aware(window.memory.update_time),
            window.memory.memory_id,
            window.chunk,
        ),
    )
    stories = await _matching_life_stories(own, query, limit) if own is not None else []
    replies = await _own_replies_for(services, own, query, limit) if own is not None else []
    owner = _owner(services)
    parts = [
        _open(
            "self_memories",
            {
                "scope": SELF_SCOPE,
                "owner": owner,
                "query": query,
                "memory_count": len(windows),
                "life_story_count": len(stories) if own is not None else None,
                "own_reply_count": len(replies) if own is not None else None,
            },
        ),
        _preamble(await _guidance(services)),
    ]
    parts.extend(agent_memory_window_element(window) for window in windows)
    parts.extend(
        life_story_element(story, owner, limit=SELF_LIFE_STORY_MAX_CHARS) for story in stories
    )
    if own is not None:
        parts.extend(
            reply_element(message, own.identity.ref, limit=SELF_REPLY_MAX_CHARS)
            for message in replies
        )
    parts.append("</self_memories>")
    data = {
        "scope": SELF_SCOPE,
        "query": query,
        "companion": _companion_data(services),
        "memories": [_window_data(window) for window in windows],
        "life_stories": [_story_data(story) for story in stories],
        "said": [_reply_data(message, own.identity.ref) for message in replies]
        if own is not None
        else [],
    }
    return "".join(parts), data, None


def _window(args: ReadTimelineScopedArgs) -> tuple[datetime, datetime]:
    end = datetime(args.year, args.month, args.day, tzinfo=UTC) + timedelta(days=1)
    return end - timedelta(days=args.day_range), end


async def self_timeline(
    args: ReadTimelineScopedArgs,
    services: AgentToolServices,
    *,
    paged: bool = True,
) -> tuple[str, dict[str, Any], None]:
    """Page through the agent memory pool in timeline order, with replies in the window.

    ``paged`` is accepted for conversations frozen on archive-tools-v24; every
    conversation now pages through the pool by ``page``.
    """
    del paged
    pool = _pool(services)
    own = _librarian(services)
    owner = _owner(services)
    start, end = _window(args)
    page_number = args.page or 1
    memories, total = await pool.page(page=page_number, size=SELF_TIMELINE_PAGE_SIZE)
    pages = max(1, -(-total // SELF_TIMELINE_PAGE_SIZE))
    first = (page_number - 1) * SELF_TIMELINE_PAGE_SIZE + 1
    replies: list[HistoryMessage] = []
    stories: list[OwnMemory] = []
    if own is not None:
        replies = await services.history_service.replies_by(
            own.identity.ref,
            start=start,
            end=end,
            limit=SELF_TIMELINE_MAX_REPLIES,
            newest_first=True,
        )
        cutoff = await own.said_since()
        if cutoff is not None:
            replies = [m for m in replies if _aware(m.created_at) >= _aware(cutoff)]
        stories = [
            story
            for story in await own.life_stories()
            if story.written_at is not None and start <= _aware(story.written_at) < end
        ]
    memory_attrs: dict[str, object] = {
        "page": page_number,
        "pages": pages,
        "memory_total": total,
        "listed": len(memories),
        "first_position": first if memories else None,
        "next_page": page_number + 1 if page_number < pages else None,
    }
    parts = [
        _open("self_timeline", {"scope": SELF_SCOPE, "owner": owner}),
        _preamble(await _guidance(services)),
        _open("memories", memory_attrs),
        *(agent_memory_element(item, limit=SELF_TIMELINE_EXCERPT_CHARS) for item in memories),
        "</memories>",
    ]
    if own is not None:
        window_attrs: dict[str, object] = {
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "life_story_count": len(stories),
            "own_reply_count": len(replies),
            "replies_truncated": "true" if len(replies) >= SELF_TIMELINE_MAX_REPLIES else "false",
        }
        parts.append(_open("in_window", window_attrs))
        parts.extend(
            life_story_element(story, owner, limit=SELF_EXCERPT_CHARS) for story in stories
        )
        parts.extend(
            reply_element(message, own.identity.ref, limit=SELF_EXCERPT_CHARS)
            for message in replies
        )
        parts.append("</in_window>")
    parts.append("</self_timeline>")
    data = {
        "scope": SELF_SCOPE,
        "companion": _companion_data(services),
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "page": page_number,
        "pages": pages,
        "memory_total": total,
        "memories": [_memory_data(item) for item in memories],
        "life_stories": [_story_data(story) for story in stories],
        "said": [_reply_data(message, own.identity.ref) for message in replies]
        if own is not None
        else [],
    }
    return "".join(parts), data, None


async def _pool_read(
    services: AgentToolServices,
    args: ReadMemoryScopedArgs,
) -> tuple[str, dict[str, Any], None]:
    pool = _pool(services)
    try:
        result = await pool.read(
            args.memory_id,
            before=args.walk_before,
            after=args.walk_after,
            trace_history=args.trace_history,
        )
    except KnowledgeError as exc:
        raise await memory_not_found(SELF_SCOPE, args.memory_id, services) from exc
    read = memory_read_items(result, args)
    chain_ids = [item for item in read.chain_ids if item != args.memory_id]
    content = (
        _open(
            "self_memory",
            {
                "scope": SELF_SCOPE,
                "owner": _owner(services),
                "focus_id": args.memory_id,
                "supersedes": ",".join(str(i) for i in result.target.supersedes_ids) or None,
                "chain": ",".join(str(i) for i in chain_ids) or None,
            },
        )
        + _preamble(await _guidance(services))
        + "".join(item_xml("agent_memory", item) for item in read.before)
        + item_xml("agent_memory", read.target, target=True, focus="true")
        + "".join(item_xml("agent_memory", item) for item in read.after)
        + "</self_memory>"
    )
    data = {
        "scope": SELF_SCOPE,
        "companion": _companion_data(services),
        "memory_id": args.memory_id,
        "kind": read.target.kind,
        "memory_walk": args.memory_walk,
        **memory_items_data(read),
        "before_ids": ids(read.before),
        "after_ids": ids(read.after),
        "chain_ids": chain_ids,
    }
    return content, data, None


async def _life_story_read(
    services: AgentToolServices,
    story_id: str,
) -> tuple[str, dict[str, Any], None]:
    own = _librarian(services)
    if own is None:
        raise AgentSelfMemoryNotFoundError(story_id)
    story = next((item for item in await own.life_stories() if item.id == story_id), None)
    if story is None:
        raise AgentSelfMemoryNotFoundError(story_id)
    owner = own.identity.name
    content = (
        _open("self_memory", {"scope": SELF_SCOPE, "owner": owner, "focus_id": story_id})
        + _preamble(await own.guidance())
        + life_story_element(story, owner, limit=SELF_LIFE_STORY_MAX_CHARS, focus=True)
        + "</self_memory>"
    )
    data = {
        "scope": SELF_SCOPE,
        "companion": _companion_data(services),
        "memory_id": story_id,
        "target": _story_data(story),
    }
    return content, data, None


async def _reply_exchange(
    services: AgentToolServices,
    message_id: int,
    message_range: int,
) -> tuple[str, dict[str, Any], None]:
    own = _librarian(services)
    if own is None:
        raise AgentSelfScopeUnavailableError()
    my_ref = own.identity.ref
    result = await services.history_service.read_message(
        message_id,
        message_range=message_range,
    )
    target = result.target
    if target.role != "assistant" or target.speaker_ref != my_ref:
        raise AgentNotOwnReplyError(message_id)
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


def _number(identifier: int | str) -> int | None:
    text = str(identifier).strip()
    return int(text) if text.isdigit() and int(text) > 0 else None


async def self_read_memory(
    args: ReadMemoryScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Read one memory of the agent pool (its own or a story memory) by its number."""
    return await _pool_read(services, args)


async def self_history_message(
    args: HistoryMessageScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Read one of her own past replies and its exchange (or a life story by id)."""
    assert args.message_id is not None
    number = _number(args.message_id)
    if number is not None:
        return await _reply_exchange(services, number, min(args.message_range, 5))
    return await _life_story_read(services, str(args.message_id))


SELF_GREP_HINT = (
    "These are your own past replies, never archive evidence; do not cite them. "
    "To read one with the messages around it, call history_message with scope "
    "self and its id as message_id. Your other memories are found with "
    "search_knowledge scope self."
)
SELF_GREP_MORE_HINT = (
    "More of your replies match than are listed. Narrow grep with a longer phrase or fewer terms."
)


async def self_history_grep(
    args: HistoryMessageScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Grep her own past replies to this person (only while a librarian speaks)."""
    assert args.grep is not None
    own = _librarian(services)
    if own is None:
        raise AgentSelfScopeUnavailableError()
    my_ref = own.identity.ref
    cutoff = await own.said_since()
    result = await services.history_service.grep_messages(
        args.grep,
        limit=GREP_MAX_MATCHES,
        speaker_ref=my_ref,
        since=_aware(cutoff) if cutoff is not None else None,
    )
    parts = [
        _open(
            "self_grep",
            {
                "scope": SELF_SCOPE,
                "owner": own.identity.name,
                "query": result.query,
                "terms": len(result.terms),
                "matches": len(result.matches),
                "has_more": "true" if result.has_more else "false",
            },
        ),
        _preamble(""),
    ]
    for hit in result.matches:
        message = hit.message
        parts.append(
            _open(
                "past_reply",
                {
                    "id": message.entry_id,
                    "said_by": _said_by(message),
                    "own": "true",
                    "conversation_id": message.conversation_id,
                    "said_at": message.created_at.isoformat(),
                    "count": hit.match_count,
                },
            )
            + "".join(f"<term>{xml_text(term)}</term>" for term in hit.terms)
            + f"<snippet>{xml_text(hit.snippet)}</snippet>"
            + "</past_reply>"
        )
    if not result.matches:
        parts.append("<no_matches>None of your past replies contains that text.</no_matches>")
    hint = SELF_GREP_HINT + (" " + SELF_GREP_MORE_HINT if result.has_more else "")
    parts.append(f"<grep_hint>{xml_text(hint)}</grep_hint></self_grep>")
    data = {
        "scope": SELF_SCOPE,
        "companion": {"ref": my_ref, "name": own.identity.name},
        "grep": result.query,
        "terms": result.terms,
        "has_more": result.has_more,
        "matches": [
            {
                **_reply_data(hit.message, my_ref),
                "message_id": hit.message.entry_id,
                "match_count": hit.match_count,
                "terms": hit.terms,
                "excerpt": hit.snippet,
            }
            for hit in result.matches
        ],
    }
    return "".join(parts), data, None


__all__ = [
    "SELF_SCOPE",
    "SELF_SCOPE_NOTE",
    "agent_memory_element",
    "is_self_scope",
    "life_story_element",
    "reply_element",
    "self_history_grep",
    "self_history_message",
    "self_read_memory",
    "self_search",
    "self_timeline",
]
