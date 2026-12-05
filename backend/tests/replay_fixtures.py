"""Stored transcripts of conversations frozen on earlier tools versions.

Each fixture is the exact entry log an earlier version wrote: the frozen
``pi.system`` entry with its tool snapshot (``recall_my_memories`` included),
user entries carrying the old ``<librarian_memories>`` block with relationship
counts, a ``recall_my_memories`` call and result, a librarian switch with its
handoff suffix, a compaction whose summary used plain ``Assistant:`` lines, and
an archive-tools-v24 conversation whose memories carried the retired world kind
(``world-NNN`` ids, ``memory_kind``, ``known_by``) and the year-paged timeline.
``tests/test_replay_stability.py`` pins the bytes the context builder replays
for them; the pins were computed with the code before this change, so a
mismatch means an existing conversation would lose its provider prompt cache.

This module imports only names that exist on both sides of the change.
"""

import hashlib
import json
from typing import Any

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_SYSTEM,
    KIND_TOOL_RESULT,
    KIND_USER,
    ProviderContext,
    TranscriptEntry,
)

VELLUM = {"ref": "preset:vellum", "name": "Vellum"}
QUILL = {"ref": "preset:quill", "name": "Quill"}

_TOOLS_V23: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search the owner's own archive. A librarian's own memories are "
            "not here; she recalls them with recall_my_memories.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall_my_memories",
            "description": "Look up your own memories as the librarian.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "scope": {"enum": ["story", "said", "all"], "type": "string"},
                },
                "additionalProperties": False,
            },
        },
    },
]

_OLD_LORE_BLOCK = (
    '<librarian_memories conversations_together="2" days_known="0" '
    'first_met="2026-11-27" moment="story"><guidance moment="story">A memory of '
    "your own came to mind.</guidance><librarian_memory id=\"vellum-003\" "
    'weight="everyday" moment="story">The violet &amp; the crack.</librarian_memory>'
    "</librarian_memories>"
)
_OLD_RECALL_RESULT = (
    '<recalled_memories scope="all" companion="Vellum" days_known="0" '
    'conversations_together="2" first_met="2026-11-27"><librarian_memory kind="story" '
    'id="vellum-001" weight="everyday">I keep the night watch.</librarian_memory>'
    '<past_reply id="7" said_by="you" conversation_id="1" '
    'time="2026-11-27T21:00:00+00:00">We spoke of rain.</past_reply></recalled_memories>'
)
# What archive-tools-v24 wrote: world knowledge as a memory kind, labeled
# known_by, under its shared world-NNN id.
_V24_LORE_BLOCK = (
    '<librarian_memories owner="Vellum" moment="topical"><guidance moment="topical">'
    "These are your own memories.</guidance><librarian_memory id=\"world-031\" "
    'weight="past" moment="topical" memory_kind="world">The Vespers rang once.'
    "</librarian_memory></librarian_memories>"
)
_V24_SELF_SEARCH = (
    '<self_memories scope="self" owner="Vellum" query="vespers" memory_count="1" '
    'own_reply_count="0"><self_scope_note>These are your own memories as the '
    "librarian, not the person's archive.</self_scope_note><librarian_memory "
    'id="world-031" memory_kind="world_knowledge" weight="past" '
    'known_by="every librarian" archive_era="present" archive_years="0-212">The '
    "Vespers rang once.</librarian_memory></self_memories>"
)
_V24_SELF_TIMELINE = (
    '<self_timeline scope="self" owner="Vellum"><lore_timeline archive_year_start="0" '
    'lore_total="1" lore_listed="1" lore_truncated="false"><librarian_memory '
    'id="world-031" memory_kind="world_knowledge" weight="past" '
    'known_by="every librarian" archive_years="0-212">The Vespers rang once.'
    '</librarian_memory></lore_timeline><dated_memories window_start='
    '"2026-11-22T00:00:00+00:00" window_end="2026-11-29T00:00:00+00:00" '
    'dated_memory_count="0"></dated_memories></self_timeline>'
)
_TIME = (
    '<current_time utc="2026-11-28T09:00:00+00:00" local="2026-11-28T17:00:00+08:00" '
    'timezone="Asia/Taipei" part_of_day="afternoon" />'
)
_HANDOFF = (
    '<companion_handoff kind="switch" from_speaker="Vellum" to_speaker="Quill">'
    "<note>From here on you answer as Quill.</note></companion_handoff>"
)


def _system(prompt_version: str, tools_version: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=1,
        kind=KIND_SYSTEM,
        messages=({"role": "system", "content": "# Identity\nYou are Apsor Archive."},),
        data={
            "prompt_version": prompt_version,
            "tools_version": tools_version,
            "provider": "deepseek",
            "model": "deepseek-flash",
            "sections": [
                {"name": "system_prompt:1", "title": "Identity", "content": "You are Apsor."},
                {"name": "companion_persona", "title": "Companion", "content": "Vellum."},
            ],
            "tools": _TOOLS_V23,
            "companion": {**VELLUM, "locale": "en"},
        },
    )


def _user(entry_id: int, text: str, **data: Any) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": text},),
        data={"time_context": _TIME, **data},
    )


def _assistant(
    entry_id: int,
    text: str,
    speaker: dict[str, str],
    tool_calls: list[dict[str, Any]] | None = None,
) -> TranscriptEntry:
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_ASSISTANT,
        messages=(message,),
        data={"speaker": speaker},
    )


def _tool_result(entry_id: int, call_id: str, name: str, content: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_TOOL_RESULT,
        messages=(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": (
                    f'<tool_result name="{name}" call_id="{call_id}">{content}</tool_result>'
                ),
            },
        ),
        data={"tool": name, "status": "ok"},
    )


def _call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def legacy_conversations() -> dict[str, list[TranscriptEntry]]:
    """Return entry logs written by earlier versions, keyed by name."""
    base = [
        _system("archive-agent-v24", "archive-tools-v23"),
        _user(2, "Tell me about the rain.", companion_context=_OLD_LORE_BLOCK),
        _assistant(
            3,
            "",
            VELLUM,
            [_call("call_1", "recall_my_memories", {"query": "rain", "scope": "all"})],
        ),
        _tool_result(4, "call_1", "recall_my_memories", _OLD_RECALL_RESULT),
        _assistant(5, "We spoke of rain <once> & again.", VELLUM),
        _user(
            6,
            "Quill, are you there?",
            companion_switch={**QUILL, "locale": "en"},
            companion_handoff=_HANDOFF,
            guidance_version="archive-agent-v24",
        ),
        _assistant(7, "Here, ink on my sleeve.", QUILL),
    ]
    compacted = [
        *base,
        TranscriptEntry(
            id=8,
            kind=KIND_COMPACTION,
            messages=(
                {
                    "role": "user",
                    "content": (
                        "<compaction>User: Tell me about the rain.\nAssistant: We spoke "
                        "of rain.\nAssistant: Here, ink on my sleeve.</compaction>"
                    ),
                },
            ),
            data={"reason": "manual"},
            head_entry_id=8,
        ),
        _user(9, "And now?"),
        _assistant(10, "Now the ledger.", QUILL),
    ]
    older = [
        _system("archive-agent-v22", "archive-tools-v21"),
        *base[1:],
    ]
    self_scope = [
        _system("archive-agent-v26", "archive-tools-v24"),
        _user(2, "What do you know of the Vespers?", companion_context=_V24_LORE_BLOCK),
        _assistant(
            3,
            "",
            VELLUM,
            [
                _call("call_1", "search_knowledge", {"query": "vespers", "scope": "self"}),
                _call(
                    "call_2",
                    "read_timeline",
                    {
                        "year": 2026,
                        "month": 11,
                        "day": 28,
                        "archive_year_start": 0,
                        "scope": "self",
                    },
                ),
            ],
        ),
        _tool_result(4, "call_1", "search_knowledge", _V24_SELF_SEARCH),
        _tool_result(5, "call_2", "read_timeline", _V24_SELF_TIMELINE),
        _assistant(6, "The Vespers rang once, and we woke.", VELLUM),
    ]
    # archive-tools-v37: text_edit named an existing file by path; v38 takes its
    # file_id. The stored call and its old result replay as they were written.
    text_edit_path = [
        _system("archive-agent-v35", "archive-tools-v37"),
        _user(2, "Change alpha to beta in my plan."),
        _assistant(
            3,
            "",
            VELLUM,
            [
                _call(
                    "call_1",
                    "text_edit",
                    {"path": "/Notes/plan.md", "old_str": "alpha", "new_str": "beta"},
                )
            ],
        ),
        _tool_result(
            4,
            "call_1",
            "text_edit",
            '<text_edit action="edited" status="ready" path="/Notes/plan.md" '
            'file_id="41" version="2" previous_file_id="40" size_bytes="4" job_id="7" />',
        ),
        _assistant(5, "Done: alpha is beta now.", VELLUM),
    ]
    return {
        "v37_text_edit_path": text_edit_path,
        "v23_switch": base,
        "v23_compacted": compacted,
        "v21_legacy_xml": older,
        "v24_self_scope": self_scope,
    }


def wire(context: ProviderContext) -> str:
    """Return the exact provider-visible bytes of one replayed context."""
    return json.dumps(
        {
            "system": context.system_message,
            "tools": context.tools,
            "messages": context.messages,
            "prefix": context.cache_prefix_hash,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def digest(context: ProviderContext) -> str:
    return hashlib.sha256(wire(context).encode("utf-8")).hexdigest()


__all__ = ["QUILL", "VELLUM", "digest", "legacy_conversations", "wire"]
