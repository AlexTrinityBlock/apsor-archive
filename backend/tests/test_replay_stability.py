"""Existing conversations replay byte-identically; new structure is append-only.

The pinned digests were computed by running ``tests/replay_fixtures.py``
against the code before archive-tools-v24 / archive-agent-v25, and (for
``v24_self_scope``) before archive-tools-v25 / archive-agent-v27. Everything
these changes render differently (memories without a kind, the ``owner`` of a
``<librarian_memories>`` block, scope "self" results, the paged self timeline,
named compaction speakers, the ``<relationship>`` status child) is written into
new entries or the per-request ``<agent_status>`` only; stored ``world-NNN`` ids
and ``memory_kind`` labels in old entries replay unchanged.
"""

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from xml.etree.ElementTree import fromstring as parse
from zoneinfo import ZoneInfo

import pytest

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_TOOL_RESULT,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.agent_status_domain import (
    AgentStatus,
    agent_status_guide,
    relationship_status,
    render_agent_status,
)
from app.module.agent.domain.compaction_domain import _summary_line
from app.module.agent.domain.companion_context_domain import render_contributions
from app.module.agent.domain.context_domain import build_context
from app.module.agent.domain.system_entry_domain import build_system_data
from app.module.agent.domain.tool_catalog import (
    PROMPT_VERSION,
    TOOLS_VERSION,
    latest_tool_definitions,
    tool_catalog,
    tool_definitions,
)
from app.module.agent.protocol.companion_protocol import ContextContribution
from tests.replay_fixtures import QUILL, digest, legacy_conversations, wire

# sha256 of the replayed provider bytes, computed with the code before the change.
PINNED = {
    "v23_switch": "6725435614bfa99b6e1f6ffc528e40bfde10a6b99660b42dcbf4a496d286a17a",
    "v23_compacted": "ec8c61e90843e82f560d2aadb9d40b6647ade37ebd6bccfcdda9a916fbcf40f2",
    "v21_legacy_xml": "9ab91631c31fa5ed7d31cd9909a9a59196f4f22f994590101631f8ff709db6da",
    # Pinned with the archive-tools-v24 code (origin/develop before this change).
    "v24_self_scope": "5963c656edf8907512b8e0d2166d4f3c087282c71211731e558591c689e8d906",
    # A v37 text_edit by path; context replay is unchanged by archive-tools-v38.
    "v37_text_edit_path": "f0032072bd6e0cace7692b9695b9965efdf2b7403558dacf588d8cc63f07a1cc",
}
SCOPED_TOOLS = ("search_knowledge", "read_timeline", "read_memory", "history_message")


def test_versions_were_bumped() -> None:
    assert PROMPT_VERSION == "archive-agent-v35"
    assert TOOLS_VERSION == "archive-tools-v41"


@pytest.mark.parametrize("name", sorted(PINNED))
def test_existing_conversations_replay_byte_identically(name: str) -> None:
    entries = legacy_conversations()[name]
    assert digest(build_context(entries)) == PINNED[name]


def test_frozen_tool_snapshot_and_old_blocks_are_replayed_verbatim() -> None:
    entries = legacy_conversations()["v23_switch"]
    context = build_context(entries)
    names = [tool["function"]["name"] for tool in context.tools]
    # The retired tool stays in a conversation that froze it.
    assert names == ["search_knowledge", "recall_my_memories"]
    replayed = wire(context)
    assert "days_known" in replayed and "conversations_together" in replayed
    assert 'said_by=\\"you\\"' in replayed


def test_a_legacy_text_edit_by_path_replays_verbatim_with_the_latest_tools() -> None:
    """archive-tools-v38 sends every conversation the current tools; history is untouched."""
    entries = legacy_conversations()["v37_text_edit_path"]
    context = build_context(entries)
    replayed = wire(context)
    # The old call (path on an existing file) and its old result keep their bytes.
    (assistant,) = [item for item in context.messages if item.get("tool_calls")]
    call = assistant["tool_calls"][0]["function"]
    assert json.loads(call["arguments"]) == {
        "path": "/Notes/plan.md",
        "old_str": "alpha",
        "new_str": "beta",
    }
    assert 'path=\\"/Notes/plan.md\\" file_id=\\"41\\"' in replayed
    # Only the tool list sent with the request is the latest one.
    latest = latest_tool_definitions(context.tools)
    assert latest == tool_definitions() and latest != context.tools
    assert digest(build_context(entries)) == PINNED["v37_text_edit_path"]


def _new_turns(start: int) -> list[TranscriptEntry]:
    block = render_contributions(
        [
            ContextContribution(
                id="quill-131",
                weight="past",
                text="The Vespers rang once.",
                moment="topical",
                guidance="Your own memories.",
                owner="Quill",
            )
        ]
    )
    call = {
        "id": "call_9",
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "arguments": json.dumps({"query": "vespers", "scope": "self"}),
        },
    }
    return [
        TranscriptEntry(
            id=start,
            kind=KIND_USER,
            messages=({"role": "user", "content": "What do you remember?"},),
            data={"companion_context": block},
        ),
        TranscriptEntry(
            id=start + 1,
            kind=KIND_ASSISTANT,
            messages=({"role": "assistant", "content": "", "tool_calls": [call]},),
            data={"speaker": QUILL},
        ),
        TranscriptEntry(
            id=start + 2,
            kind=KIND_TOOL_RESULT,
            messages=(
                {
                    "role": "tool",
                    "tool_call_id": "call_9",
                    "content": '<tool_result name="search_knowledge" call_id="call_9">'
                    '<self_memories scope="self" owner="Quill" /></tool_result>',
                },
            ),
            data={"tool": "search_knowledge", "status": "ok"},
        ),
        TranscriptEntry(
            id=start + 3,
            kind=KIND_ASSISTANT,
            messages=({"role": "assistant", "content": "The bell, once."},),
            data={"speaker": QUILL},
        ),
    ]


@pytest.mark.parametrize("name", ["v23_switch", "v23_compacted", "v24_self_scope"])
def test_new_turns_only_append_to_an_existing_conversation(name: str) -> None:
    entries = legacy_conversations()[name]
    before = build_context(entries)
    after = build_context([*entries, *_new_turns(100)])
    assert after.cache_prefix_hash == before.cache_prefix_hash
    assert after.system_message == before.system_message
    assert after.tools == before.tools
    old = [json.dumps(item, sort_keys=True) for item in before.messages]
    new = [json.dumps(item, sort_keys=True) for item in after.messages]
    assert new[: len(old)] == old
    # The old conversation itself still replays to its pinned bytes.
    assert digest(build_context(entries)) == PINNED[name]


def test_scope_is_frozen_into_every_new_conversation() -> None:
    """From archive-tools-v29 the plain assistant has its own memory too."""
    plain = {tool["function"]["name"]: tool for tool in tool_definitions(companion=False)}
    librarian = {tool["function"]["name"]: tool for tool in tool_definitions(companion=True)}
    assert "recall_my_memories" not in plain and "recall_my_memories" not in librarian
    assert "recall_my_memories" not in {item["name"] for item in tool_catalog()}
    for name in SCOPED_TOOLS:
        assert plain[name] == librarian[name]
        scoped = librarian[name]["function"]
        scope = scoped["parameters"]["properties"]["scope"]
        assert scope["enum"] == ["archive", "self"]
        assert scope["default"] == "archive"
        assert '"self"' in scope["description"] and '"archive"' in scope["description"]
        assert "never cited" in scope["description"]
        assert 'scope "self"' in scoped["description"]


def test_new_system_entries_freeze_the_matching_tool_form() -> None:
    from app.module.agent.domain.companion_persona_domain import CompanionPersona

    persona = CompanionPersona(ref="preset:vellum", name="Vellum", locale="en", content="V.")
    with_librarian = build_system_data(provider="deepseek", model="m", companion=persona)
    without = build_system_data(provider="deepseek", model="m")
    assert with_librarian["tools_version"] == TOOLS_VERSION
    first = with_librarian["tools"][0]["function"]["parameters"]["properties"]
    assert "scope" in first
    assert "scope" in without["tools"][0]["function"]["parameters"]["properties"]


def test_librarian_memories_name_their_owner_and_carry_no_counts() -> None:
    block = render_contributions(
        [
            ContextContribution(
                id="vellum-003",
                weight="heart",
                text="A <violet> & a crack",
                moment="story",
                guidance="Keep it if you like.",
                owner='Ve"llum',
            )
        ]
    )
    root = parse(block)
    assert root.get("owner") == 'Ve"llum'
    assert root.get("days_known") is None and root.get("conversations_together") is None
    memory = root.find("librarian_memory")
    assert memory is not None and memory.get("memory_kind") is None
    assert memory.text == "A <violet> & a crack"


def _status(**relationship: Any) -> str:
    return render_agent_status(
        AgentStatus(
            tool_result_text_max_chars=1000,
            user_viewed_app_page_text_max_chars=1000,
            reply_output_max_tokens=100,
            relationship=relationship_status(**relationship) if relationship else None,
        )
    )


def test_relationship_lives_in_agent_status_with_local_calendar_days() -> None:
    taipei = ZoneInfo("Asia/Taipei")
    # Met at 22:00 Taipei yesterday; it is 08:00 Taipei now: one calendar day,
    # although fewer than 24 hours have passed.
    met = datetime(2026, 11, 27, 14, 0, tzinfo=UTC)
    now = datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
    block = _status(of="Vellum", first_met_at=met, conversation_count=3, now=now, tz=taipei)
    relation = parse(block).find("relationship")
    assert relation is not None
    assert relation.attrib == {
        "conversation_count": "3",
        "days_known": "1",
        "first_met_date": "2026-11-27",
        "of": "Vellum",
    }
    # The same instants in UTC are still the same day.
    utc_block = _status(of="Vellum", first_met_at=met, conversation_count=3, now=now, tz=UTC)
    utc_relation = parse(utc_block).find("relationship")
    assert utc_relation is not None and utc_relation.get("days_known") == "1"
    west = timezone(timedelta(hours=-10))
    west_relation = parse(
        _status(of="Vellum", first_met_at=met, conversation_count=3, now=now, tz=west)
    ).find("relationship")
    assert west_relation is not None and west_relation.get("days_known") == "0"


def test_relationship_before_the_first_meeting_omits_dates_and_is_escaped() -> None:
    block = _status(
        of='Q<u>"ill"',
        first_met_at=None,
        conversation_count=0,
        now=datetime(2026, 11, 28, tzinfo=UTC),
        tz=UTC,
    )
    relation = parse(block).find("relationship")
    assert relation is not None
    assert relation.attrib == {"conversation_count": "0", "of": 'Q<u>"ill"'}
    assert "<relationship" not in _status()


def test_the_frozen_guide_explains_the_relationship_child() -> None:
    content = agent_status_guide()["content"]
    for name in ("<relationship>", "first_met_date", "days_known", "conversation_count"):
        assert name in content


def test_compaction_names_the_speaker_of_each_reply() -> None:
    named = TranscriptEntry(
        id=1,
        kind=KIND_ASSISTANT,
        messages=({"role": "assistant", "content": "Ink and rain."},),
        data={"speaker": QUILL},
    )
    plain = TranscriptEntry(
        id=2,
        kind=KIND_ASSISTANT,
        messages=({"role": "assistant", "content": "Plain answer."},),
        data={"speaker": {"ref": None, "name": "the archive assistant"}},
    )
    assert _summary_line(named) == "Assistant (Quill): Ink and rain."
    assert _summary_line(plain) == "Assistant: Plain answer."
