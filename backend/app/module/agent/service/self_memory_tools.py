"""The ``scope="self"`` mode of the archive tools: the librarian's own memories.

``search_knowledge``, ``read_timeline``, ``read_memory``, and ``history_message``
take ``scope``. ``"archive"`` (the default) is the archive exactly as before;
``"self"`` reads everything that is the current librarian's own, in one pool
with no categories to choose between:

- all of her lore (her life, her wing, the other librarians, the Archive, and
  the world she has read about),
- the life stories written for this person (in any locale),
- her own past replies to this person (the replies stamped with her ref).

Every self tool reaches all of it. ``search_knowledge`` ranks her memories and
her replies with a lexical lane and a vector lane fused by reciprocal rank.
``read_timeline`` pages through every memory in timeline order and lists her
replies in the date window. ``read_memory`` and ``history_message`` both open
anything of hers by the id a self result shows: a memory id (``vellum-012``) or
a past reply's number. ``history_message`` ``grep`` finds words in her own past
replies only.

Self results never carry citation labels (no ``kind="file"`` sources, no
``[history:id]``): they are her memories, never archive evidence. Every element
says whose memory it is (``owner``) or who said it (``said_by`` plus ``own``),
with its weight and, when known, its Archive era and years; results are ordered
for a linear read.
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
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.exception.domain_error import KnowledgeError
from app.shared.text.overlap import overlap_scores, rrf_fuse
from app.shared.text_grep import GREP_MAX_MATCHES
from app.shared.time import utcnow

SELF_SCOPE = "self"
# Fixed, content-free note on every self result (deterministic bytes).
SELF_SCOPE_NOTE = (
    "These are your own memories as the librarian, all of them together, not "
    "the person's archive. They carry no citation labels; never cite them as "
    "sources. If what you need is not here, look again with other words or read "
    "your timeline before you decide that you do not remember it."
)
LIFE_STORY_WRITTEN_FOR = "this person"
SELF_SEARCH_MAX_RESULTS = 10
SELF_TIMELINE_MAX_LORE = 50
SELF_TIMELINE_MAX_REPLIES = 50
SELF_TIMELINE_PAGE_SIZE = 60
SELF_TIMELINE_EXCERPT_CHARS = 320
SELF_EXCERPT_CHARS = 600
SELF_MEMORY_MAX_CHARS = 4_000
SELF_REPLY_MAX_CHARS = 2_000
# Her most recent replies scored lexically beside the archive's history lane.
SELF_REPLY_POOL = 200
SELF_REPLY_RRF_K = 10
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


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
    """Render one of her memories with whose it is, its weight, and when it is set."""
    values: dict[str, object] = {
        "id": memory.id,
        "weight": memory.weight,
        "owner": owner,
        "archive_era": memory.era,
        "archive_years": memory.years,
    }
    if memory.written_at is not None:
        values["written_for"] = LIFE_STORY_WRITTEN_FOR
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
        "weight": memory.weight,
        "era": memory.era,
        "years": memory.years,
        "written_at": memory.written_at.isoformat() if memory.written_at else None,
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
    (lexical and vector over every conversation window, kept to her replies)
    and a lexical lane over her most recent replies, so her own words are found
    even when the person's messages fill the history lane.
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


async def self_search(
    args: SearchKnowledgeScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Search everything that is hers: memories, life stories, and her own replies."""
    own = _memories(services)
    owner = own.identity.name
    limit = min(
        args.result_number if args.result_number is not None else DEFAULT_SEARCH_RESULT_NUMBER,
        SELF_SEARCH_MAX_RESULTS,
    )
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


def _window(args: ReadTimelineScopedArgs) -> tuple[datetime, datetime]:
    end = datetime(args.year, args.month, args.day, tzinfo=UTC) + timedelta(days=1)
    return end - timedelta(days=args.day_range), end


async def self_timeline(
    args: ReadTimelineScopedArgs,
    services: AgentToolServices,
    *,
    paged: bool = True,
) -> tuple[str, dict[str, Any], None]:
    """Page through every memory of hers in timeline order, with her replies in the window.

    ``paged`` is the archive-tools-v25 behaviour; conversations frozen on
    archive-tools-v24 keep :func:`_year_timeline`.
    """
    if not paged:
        return await _year_timeline(args, services)
    own = _memories(services)
    owner = own.identity.name
    start, end = _window(args)
    page_number = args.page or 1
    page = await own.timeline_page(page=page_number, size=SELF_TIMELINE_PAGE_SIZE)
    pages = max(1, -(-page.total // SELF_TIMELINE_PAGE_SIZE))
    first = (page_number - 1) * SELF_TIMELINE_PAGE_SIZE + 1
    replies = await services.history_service.replies_by(
        own.identity.ref,
        start=start,
        end=end,
        limit=SELF_TIMELINE_MAX_REPLIES,
        newest_first=True,
    )
    cutoff = await own.said_since()
    if cutoff is not None:
        replies = [message for message in replies if _aware(message.created_at) >= _aware(cutoff)]
    memory_attrs: dict[str, object] = {
        "page": page_number,
        "pages": pages,
        "memory_total": page.total,
        "listed": len(page.memories),
        "first_position": first if page.memories else None,
        "next_page": page_number + 1 if page_number < pages else None,
    }
    window_attrs: dict[str, object] = {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "own_reply_count": len(replies),
        "replies_truncated": "true" if len(replies) >= SELF_TIMELINE_MAX_REPLIES else "false",
    }
    content = (
        _open("self_timeline", {"scope": SELF_SCOPE, "owner": owner})
        + _preamble(await own.guidance())
        + _open("memories", memory_attrs)
        + "".join(
            memory_element(item, owner, limit=SELF_TIMELINE_EXCERPT_CHARS)
            for item in page.memories
        )
        + "</memories>"
        + _open("past_replies", window_attrs)
        + "".join(
            reply_element(message, own.identity.ref, limit=SELF_EXCERPT_CHARS)
            for message in replies
        )
        + "</past_replies>"
        + "</self_timeline>"
    )
    data = {
        "scope": SELF_SCOPE,
        "companion": {"ref": own.identity.ref, "name": owner},
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "page": page_number,
        "pages": pages,
        "memory_total": page.total,
        "lore": [_memory_data(item) for item in page.memories],
        "said": [_reply_data(message, own.identity.ref) for message in replies],
    }
    return content, data, None


async def _year_timeline(
    args: ReadTimelineScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """The archive-tools-v24 self timeline: lore from an Archive year on, then the window."""
    own = _memories(services)
    owner = own.identity.name
    start, end = _window(args)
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


async def _memory_read(
    own: CompanionOwnMemoriesProtocol,
    memory_id: str,
    neighbours: int,
) -> tuple[str, dict[str, Any], None] | None:
    owner = own.identity.name
    read = await own.read_own(memory_id, neighbours=neighbours)
    if read is None:
        return None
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


async def _reply_exchange(
    services: AgentToolServices,
    own: CompanionOwnMemoriesProtocol,
    message_id: int,
    message_range: int,
) -> tuple[str, dict[str, Any], None]:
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


async def _read_anything(
    services: AgentToolServices,
    identifier: int | str,
    neighbours: int,
) -> tuple[str, dict[str, Any], None]:
    """Open anything of hers by a self-result id: a memory id or a reply number."""
    own = _memories(services)
    text = str(identifier)
    if not isinstance(identifier, int):
        read = await _memory_read(own, text, neighbours)
        if read is not None:
            return read
    if text.isdigit() and int(text) > 0:
        return await _reply_exchange(services, own, int(text), min(neighbours, 5))
    raise AgentSelfMemoryNotFoundError(text)


async def self_read_memory(
    args: ReadMemoryScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Read one of her memories (or one of her replies) with its neighbours."""
    return await _read_anything(services, str(args.memory_id), args.memory_range)


async def self_history_message(
    args: HistoryMessageScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Read one of her own past replies and its exchange, or one of her memories."""
    assert args.message_id is not None
    return await _read_anything(services, args.message_id, args.message_range)


SELF_GREP_HINT = (
    "These are your own past replies, never archive evidence; do not cite them. "
    "To read one with the messages around it, call history_message with scope "
    "self and its id as message_id. Your other memories are found with "
    "search_knowledge scope self."
)
SELF_GREP_MORE_HINT = (
    "More of your replies match than are listed. Narrow grep with a longer "
    "phrase or fewer terms."
)


async def self_history_grep(
    args: HistoryMessageScopedArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Grep her own past replies to this person (never her lore).

    The same literal, OR'd, newest-first search as the archive grep, kept to
    the replies stamped with her ref and, like every self read of a reply, to
    those said on or after ``said_since``. Her lore and life stories are not
    plain archive rows; they are found with ``search_knowledge`` scope self.
    """
    assert args.grep is not None
    own = _memories(services)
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
    "is_self_scope",
    "memory_element",
    "reply_element",
    "self_history_grep",
    "self_history_message",
    "self_read_memory",
    "self_search",
    "self_timeline",
]
