"""Speaker attribution never leaks into, stacks on, or is imitated in replies."""

import json
import random
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_SYSTEM,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.agent_status_domain import AgentStatus, render_agent_status
from app.module.agent.domain.companion_persona_domain import (
    COMPANION_SWITCH_KEY,
    SPEAKER_RULE,
    SpeakerAttributionFilter,
    strip_speaker_attribution,
    wrap_speaker_reply,
)
from app.module.agent.domain.context_domain import build_context, current_speaker
from app.module.agent.domain.history_domain import entry_message_text
from app.module.agent.schema.agent_schema import AgentEntrySchema
from app.module.agent.test.fake_chat_generator import FakeChatGenerator, text_result

CONVERSATIONS = "/api/v1/agent/conversations"
PREFERENCE = "/api/v1/companions/preference"
STACKED = "[said by Vellum]\n[said by Vellum]\n[said by Vellum]\nThe real answer."

VELLUM = {"ref": "preset:vellum", "name": "Vellum"}
ATLAS = {"ref": "preset:atlas", "name": "Atlas"}


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        (STACKED, "The real answer."),
        ("  \n[said by Vellum]\n\nHello", "Hello"),
        ('<reply speaker="Atlas">\nHi there.\n</reply>', "Hi there."),
        ('[said by Vellum]\n<reply speaker="Vellum">\nBoth.\n</reply>\n', "Both."),
        ("【said by 墨】\n你好", "你好"),
        ("Plain answer.", "Plain answer."),
        ("A [said by Vellum] in the middle stays.", "A [said by Vellum] in the middle stays."),
        ("[a link](https://example.com) first", "[a link](https://example.com) first"),
        ("<b>bold</b> first", "<b>bold</b> first"),
    ],
)
def test_strip_removes_only_leading_labels_and_a_trailing_close(raw: str, clean: str) -> None:
    assert strip_speaker_attribution(raw) == clean


@pytest.mark.parametrize(
    "raw",
    [
        STACKED,
        '<reply speaker="Atlas">\nHi\n</reply>',
        "Plain words.",
        "[said",
        "a < b and </rep",
        "text\n</reply>\nmore",
        "",
    ],
)
def test_stream_filter_matches_the_strip_for_any_chunking(raw: str) -> None:
    rng = random.Random(7)
    for _ in range(100):
        stream = SpeakerAttributionFilter()
        out = ""
        index = 0
        while index < len(raw):
            size = rng.randint(1, 6)
            out += stream.feed(raw[index : index + size])
            index += size
        out += stream.flush()
        assert out == strip_speaker_attribution(raw)


def test_stream_filter_never_shows_a_label_prefix() -> None:
    stream = SpeakerAttributionFilter()
    shown = [stream.feed(char) for char in STACKED]
    shown.append(stream.flush())
    assert "[" not in "".join(shown)
    assert "".join(shown) == "The real answer."


def test_wrapper_escapes_the_speaker_name() -> None:
    wrapped = wrap_speaker_reply('A "<b>" & co', "Hi")
    assert wrapped.startswith('<reply speaker="A &quot;&lt;b&gt;&quot; &amp; co">\n')
    assert strip_speaker_attribution(wrapped) == "Hi"


def _system(companion: dict[str, str]) -> TranscriptEntry:
    return TranscriptEntry(
        id=1,
        kind=KIND_SYSTEM,
        messages=({"role": "system", "content": "frozen"},),
        data={"companion": {**companion, "locale": "en"}},
    )


def _user(entry_id: int, text: str, switch: dict[str, str] | None = None) -> TranscriptEntry:
    data = {COMPANION_SWITCH_KEY: {**switch, "locale": "en"}} if switch else None
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": text},),
        data=data,
    )


def _assistant(entry_id: int, text: str, speaker: dict[str, str] | None) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_ASSISTANT,
        messages=({"role": "assistant", "content": text},),
        data={"speaker": speaker} if speaker else {},
    )


def _assistant_texts(entries: list[TranscriptEntry]) -> list[str]:
    context = build_context(entries)
    return [str(m["content"]) for m in context.messages if m.get("role") == "assistant"]


def test_own_turns_are_unlabeled_and_other_speakers_are_wrapped_once() -> None:
    entries = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, STACKED, VELLUM),
        _user(4, "Switch.", switch=ATLAS),
        _assistant(5, "[said by Atlas]\nAtlas here.", ATLAS),
        _user(6, "Thanks."),
    ]
    assert current_speaker(entries) == ("preset:atlas", "Atlas")
    vellum, atlas = _assistant_texts(entries)
    # Another librarian: wrapped exactly once, the three stored labels gone.
    assert vellum == '<reply speaker="Vellum">\nThe real answer.\n</reply>'
    # Her own turn: no wrapper and no copied label.
    assert atlas == "Atlas here."
    assert build_context(entries).labeled_speakers is True


def test_a_single_speaker_conversation_heals_stacked_labels_without_wrapping() -> None:
    entries = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, STACKED, VELLUM),
        _user(4, "Again."),
        _assistant(5, "[said by Vellum]\n[said by Vellum]\nSecond.", None),
        _user(6, "More."),
    ]
    assert _assistant_texts(entries) == ["The real answer.", "Second."]
    assert build_context(entries).labeled_speakers is False


def test_handing_back_wraps_only_the_other_librarian() -> None:
    entries = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, "Vellum first.", VELLUM),
        _user(4, "Atlas please.", switch=ATLAS),
        _assistant(5, "Atlas here.", ATLAS),
        _user(6, "Vellum again.", switch=VELLUM),
    ]
    assert _assistant_texts(entries) == [
        "Vellum first.",
        '<reply speaker="Atlas">\nAtlas here.\n</reply>',
    ]


def test_explicit_speaker_now_overrides_a_partial_log() -> None:
    entries = [_system(VELLUM), _user(6, "Thanks."), _assistant(7, "Atlas reply.", ATLAS)]
    context = build_context(entries, speaker_now=("preset:atlas", "Atlas"))
    texts = [m["content"] for m in context.messages if m.get("role") == "assistant"]
    assert texts == ["Atlas reply."]


def test_speaker_rule_rides_the_status_block_only_when_labels_are_used() -> None:
    base = AgentStatus(
        max_tool_result_chars=1,
        max_page_context_chars=1,
        max_expression_chars=1,
        output_limit_tokens=0,
    )
    assert render_agent_status(base).endswith("/>")
    with_rule = render_agent_status(
        AgentStatus(
            max_tool_result_chars=1,
            max_page_context_chars=1,
            max_expression_chars=1,
            output_limit_tokens=0,
            speaker_rule=SPEAKER_RULE,
        )
    )
    assert SPEAKER_RULE in with_rule and with_rule.endswith("</agent_status>")


def test_stored_stacked_labels_render_clean_for_history_and_the_api() -> None:
    messages = [{"role": "assistant", "content": STACKED}]
    assert entry_message_text(KIND_ASSISTANT, messages) == "The real answer."
    assert entry_message_text(KIND_USER, [{"role": "user", "content": STACKED}]) == STACKED
    schema = AgentEntrySchema.model_validate(
        {
            "id": 1,
            "conversation_id": 1,
            "commit_seq": 1,
            "kind": "pi.assistant",
            "model": messages,
            "data": {"speaker": VELLUM},
            "head_entry_id": None,
            "edits": None,
            "by_run_id": None,
            "created_at": datetime.now(UTC),
        }
    )
    assert schema.model is not None
    assert schema.model[0]["content"] == "The real answer."


def _sse_deltas(body: str) -> str:
    text = ""
    for block in body.split("\n\n"):
        lines = block.split("\n")
        if lines and lines[0] == "event: message_delta":
            payload: dict[str, Any] = json.loads(lines[1].removeprefix("data: "))
            text += payload["delta"]
    return text


def test_a_copied_label_is_never_streamed_or_stored(client: TestClient) -> None:
    response = client.post(CONVERSATIONS, json={"title": "Labels", "locale": "en"})
    conversation_id = int(response.json()["id"])
    copied = '[said by Vellum]\n[said by Vellum]\n<reply speaker="Vellum">\nClean reply.\n</reply>'
    generator = FakeChatGenerator([text_result(copied)], chunk_size=3)
    client.app.state.agent_chat_generator = generator
    streamed = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Hello."},
    )
    assert streamed.status_code == 200, streamed.text
    assert _sse_deltas(streamed.text) == "Clean reply."

    page = client.get(f"{CONVERSATIONS}/{conversation_id}/entries")
    assert page.status_code == 200, page.text
    replies = [e for e in page.json()["entries"] if e["kind"] == "pi.assistant"]
    assert replies[-1]["model"][0]["content"] == "Clean reply."


def test_labels_do_not_stack_across_turns_after_a_switch(client: TestClient) -> None:
    response = client.post(CONVERSATIONS, json={"title": "Stack", "locale": "en"})
    conversation_id = int(response.json()["id"])

    def turn(content: str, reply: str) -> list[dict[str, Any]]:
        generator = FakeChatGenerator([text_result(reply)])
        client.app.state.agent_chat_generator = generator
        result = client.post(
            f"{CONVERSATIONS}/{conversation_id}/messages",
            json={"content": content},
            headers={"Accept": "application/json"},
        )
        assert result.status_code == 200, result.text
        return list(generator.requests[-1].messages)

    turn("Hello.", "Vellum here.")
    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    turn("Atlas?", "[said by Atlas]\nAtlas here.")
    sent = turn("Again.", "[said by Atlas]\n[said by Atlas]\nStill Atlas.")
    sent = turn("Once more.", "Fine.")
    assistant = [str(m.get("content")) for m in sent if m.get("role") == "assistant"]
    assert assistant == [
        '<reply speaker="Vellum">\nVellum here.\n</reply>',
        "Atlas here.",
        "Still Atlas.",
    ]
    status = str(sent[-1].get("content"))
    assert SPEAKER_RULE in status
