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
    ARCHIVE_ASSISTANT_NAME,
    COMPANION_SWITCH_KEY,
    SPEAKER_RULE,
    SpeakerAttributionFilter,
    strip_speaker_attribution,
    wrap_speaker_reply,
)
from app.module.agent.domain.context_domain import build_context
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


def _system(companion: dict[str, str] | None) -> TranscriptEntry:
    return TranscriptEntry(
        id=1,
        kind=KIND_SYSTEM,
        messages=({"role": "system", "content": "frozen"},),
        data={"companion": {**companion, "locale": "en"}} if companion else {},
    )


def _user(entry_id: int, text: str, switch: dict[str, str] | None = None) -> TranscriptEntry:
    data = {COMPANION_SWITCH_KEY: {**switch, "locale": "en"}} if switch else None
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": text},),
        data=data,
    )


def _plain_handoff(entry_id: int, text: str) -> TranscriptEntry:
    switch = {"ref": None, "name": ARCHIVE_ASSISTANT_NAME, "locale": None}
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": text},),
        data={COMPANION_SWITCH_KEY: switch},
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


def _wrapped(name: str, text: str) -> str:
    return f'<reply speaker="{name}">\n{text}\n</reply>'


def test_every_reply_is_wrapped_once_with_who_said_it() -> None:
    entries = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, STACKED, VELLUM),
        _user(4, "Switch.", switch=ATLAS),
        _assistant(5, "[said by Atlas]\nAtlas here.", ATLAS),
        _user(6, "Thanks."),
    ]
    # Wrapped exactly once each with the stored labels gone; Atlas's own
    # reply carries her own name like any other.
    assert _assistant_texts(entries) == [
        _wrapped("Vellum", "The real answer."),
        _wrapped("Atlas", "Atlas here."),
    ]
    assert build_context(entries).labeled_speakers is True


def test_a_single_companion_conversation_heals_stacked_labels_and_wraps_once() -> None:
    entries = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, STACKED, VELLUM),
        _user(4, "Again."),
        _assistant(5, "[said by Vellum]\n[said by Vellum]\nSecond.", None),
        _user(6, "More."),
    ]
    assert _assistant_texts(entries) == [
        _wrapped("Vellum", "The real answer."),
        _wrapped("Vellum", "Second."),
    ]


def test_a_conversation_without_a_companion_stays_unwrapped() -> None:
    entries = [
        _system(None),
        _user(2, "Hello."),
        _assistant(3, STACKED, None),
        _user(4, "Again."),
        _assistant(5, "Plain.", None),
        _user(6, "More."),
    ]
    assert _assistant_texts(entries) == ["The real answer.", "Plain."]
    assert build_context(entries).labeled_speakers is False


def test_a_handoff_anywhere_wraps_the_plain_assistant_too() -> None:
    entries = [
        _system(None),
        _user(2, "Hello."),
        _assistant(3, "Plain.", None),
        _user(4, "Atlas please.", switch=ATLAS),
        _assistant(5, "Atlas here.", ATLAS),
        _plain_handoff(6, "Plain again."),
        _assistant(7, "Plain once more.", None),
    ]
    assert _assistant_texts(entries) == [
        _wrapped(ARCHIVE_ASSISTANT_NAME, "Plain."),
        _wrapped("Atlas", "Atlas here."),
        _wrapped(ARCHIVE_ASSISTANT_NAME, "Plain once more."),
    ]


def test_tool_call_only_replies_are_not_wrapped() -> None:
    call = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}
        ],
    }
    entries = [
        _system(VELLUM),
        _user(2, "Hello."),
        TranscriptEntry(id=3, kind=KIND_ASSISTANT, messages=(call,), data={"speaker": VELLUM}),
    ]
    sent = [m for m in build_context(entries).messages if m.get("role") == "assistant"]
    assert sent and all(not m.get("content") for m in sent)


def _wire(messages: list[dict[str, Any]]) -> list[str]:
    return [json.dumps(m, ensure_ascii=False, sort_keys=True) for m in messages]


@pytest.mark.parametrize("switch_to", [ATLAS, VELLUM, None])
def test_history_before_a_switch_renders_byte_identically_after_it(
    switch_to: dict[str, str] | None,
) -> None:
    before = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, "Vellum first.", VELLUM),
        _user(4, "Atlas please.", switch=ATLAS),
        _assistant(5, "Atlas here.", ATLAS),
        _user(6, "And now?"),
        _assistant(7, "Still Atlas.", None),
    ]
    handoff = (
        _user(8, "Someone else.", switch=switch_to)
        if switch_to
        else _plain_handoff(8, "Someone else.")
    )
    old = build_context(before)
    new = build_context([*before, handoff, _assistant(9, "New voice.", switch_to)])
    assert new.system_message == old.system_message and new.tools == old.tools
    assert new.cache_prefix_hash == old.cache_prefix_hash
    # The cache invariant: every earlier message is byte-identical.
    assert _wire(new.messages)[: len(old.messages)] == _wire(old.messages)
    assert len(new.messages) == len(old.messages) + 2


def test_a_partial_log_takes_its_speakers_from_the_full_log() -> None:
    full = [
        _system(VELLUM),
        _user(2, "Hello."),
        _assistant(3, "Vellum first.", VELLUM),
        _plain_handoff(4, "Plain please."),
        _assistant(5, "Plain reply.", None),
    ]
    tail = [full[0], full[4]]
    # Alone, the tail would credit the unstamped reply to the frozen companion.
    assert _assistant_texts(tail) == [_wrapped("Vellum", "Plain reply.")]
    context = build_context(tail, speaker_log=full)
    texts = [m["content"] for m in context.messages if m.get("role") == "assistant"]
    assert texts == [_wrapped(ARCHIVE_ASSISTANT_NAME, "Plain reply.")]


def test_speaker_rule_rides_the_status_block_only_when_replies_are_wrapped() -> None:
    base = AgentStatus(
        tool_result_text_max_chars=1,
        user_viewed_app_page_text_max_chars=1,
        reply_output_max_tokens=0,
    )
    assert "<speaker_rule>" not in render_agent_status(base)
    with_rule = render_agent_status(
        AgentStatus(
            tool_result_text_max_chars=1,
            user_viewed_app_page_text_max_chars=1,
            reply_output_max_tokens=0,
            speaker_rule=SPEAKER_RULE,
        )
    )
    assert f"<speaker_rule>{SPEAKER_RULE}</speaker_rule>" in with_rule
    assert with_rule.endswith("</agent_status>")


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
        '<reply speaker="Atlas">\nAtlas here.\n</reply>',
        '<reply speaker="Atlas">\nStill Atlas.\n</reply>',
    ]
    status = str(sent[-1].get("content"))
    assert SPEAKER_RULE in status
