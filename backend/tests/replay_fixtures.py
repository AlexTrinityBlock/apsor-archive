"""Stored transcripts of conversations frozen before archive-tools-v24.

Each fixture is the exact entry log an earlier version wrote: the frozen
``pi.system`` entry with its tool snapshot (``recall_my_memories`` included),
user entries carrying the old ``<librarian_memories>`` block with relationship
counts, a ``recall_my_memories`` call and result, a librarian switch with its
handoff suffix, and a compaction whose summary used plain ``Assistant:`` lines.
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
    """Return entry logs written before archive-tools-v24, keyed by name."""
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
    return {"v23_switch": base, "v23_compacted": compacted, "v21_legacy_xml": older}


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
