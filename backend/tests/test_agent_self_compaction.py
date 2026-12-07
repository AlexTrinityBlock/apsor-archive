"""The main agent compacts its own context; no separate summariser exists.

When the estimated context passes the trigger (``compaction_trigger_percent``
of the compaction threshold), the run appends a ``pi.compaction-request``
entry shaped like a user message. The agent answers it with its own model,
may use its tools for a bounded number of steps, and its final text reply is
the handoff note, stored like every model-written summary: display summary in
the boundary, full summary in linked parts, both searchable. A failed turn is
asked once more; then the boundary keeps the previous summary and the recent
turns without any model call. The person's turn continues on the compacted
context in the same run. Offline: scripted fake chat generators.
"""

import json
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_COMPACTION_REQUEST,
    KIND_TOOL_RESULT,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import build_compaction_draft
from app.module.agent.domain.context_domain import build_context
from app.module.agent.domain.self_compaction_domain import (
    SELF_COMPACTION_MAX_TOOL_STEPS,
    compaction_note_budget,
    compaction_turn_counts,
    effective_display_chars,
    fallback_summary,
    handoff_failure,
    is_compaction_turn_entry,
    is_usable_handoff,
    min_new_context_tokens,
    render_compaction_request,
    render_compaction_retry,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.test_agent_history import index_all

CONVERSATIONS = "/api/v1/agent/conversations"


@pytest.fixture(autouse=True)
def _realistic_reported_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report each request's size as its input tokens, as a real provider does.

    The context measure starts from the newest reported input count, so the
    long histories these tests build must be reported at their real size.
    """
    monkeypatch.setattr(FakeChatGenerator, "report_request_tokens", True)


HANDOFF = (
    "## Goal and completion criteria\n"
    "- Find the copperkettle receipt; done when its date is listed. Status: in progress\n"
    "## Decisions and constraints\n- none\n"
    "## Progress and results\n- copperkettle receipt dated 2021-06-03 [file:9#2]\n"
    "## Dead ends\n- none\n"
    "## Open questions\n- none\n"
    "## Next steps\n- answer the latest request from the receipt above\n"
)


def _small_threshold(client: TestClient, tokens: int = 1_000, percent: int = 80) -> None:
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    stored = client.put(
        "/api/v1/agent/settings",
        json={
            **defaults,
            "compaction_threshold_tokens": tokens,
            "compaction_trigger_percent": percent,
        },
    )
    assert stored.status_code == 200, stored.text


def _conversation(client: TestClient, *asks: str) -> int:
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(
        *[f"Answer {index}." for index in range(len(asks))]
    )
    created = client.post(CONVERSATIONS, json={"title": "Long task"})
    assert created.status_code == 201, created.text
    conversation_id = int(created.json()["id"])
    for ask in asks:
        _send(client, conversation_id, ask)
    return conversation_id


def _send(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _entries(client: TestClient, conversation_id: int) -> list[dict[str, Any]]:
    detail = client.get(f"{CONVERSATIONS}/{conversation_id}")
    assert detail.status_code == 200, detail.text
    entries: list[dict[str, Any]] = detail.json()["entries"]
    return entries


# How far past the trigger a long history is measured to be, and the share of
# the threshold it may fill when the compaction turn needs room for its tools.
TRIGGER_MARGIN = 1.5
ROOM_TRIGGER_PERCENT = 50


def _measured_context_tokens(client: TestClient, conversation_id: int) -> int:
    """The context measure the trigger starts from: the newest reported input.

    The trigger compares the provider-reported input of the newest reply
    (``reported_input_tokens``) plus the little appended since; the fake
    reports each request's real serialized size. Measuring it here keeps the
    tests independent of how much the system prompt and tool definitions weigh.
    """
    reported = [
        int(entry["data"]["usage"]["prompt_tokens"])
        for entry in _entries(client, conversation_id)
        if entry["kind"] == KIND_ASSISTANT and entry["data"].get("usage")
    ]
    assert reported, "the history has no reported input count"
    return reported[-1]


def _long_history(client: TestClient, *, room: bool = False) -> int:
    """A conversation whose active context is past the compaction trigger.

    The thresholds are derived from the measured context, never from fixed
    numbers, so the size of the tool definitions cannot flip a test: the
    context is at least ``TRIGGER_MARGIN`` times the trigger. With ``room`` the
    trigger is half of a threshold the history stays clearly below (it fills
    three quarters of it), so the compaction turn may still use its tools.
    """
    words = 400
    extra = ["More context. " + "notes " * 3_000 for _ in range(2)] if room else []
    conversation_id = _conversation(
        client,
        "Find the copperkettle receipt. " + "background " * words,
        *extra,
        "And the warranty card. " + "details " * words,
    )
    measured = _measured_context_tokens(client, conversation_id)
    if room:
        trigger = int(measured / TRIGGER_MARGIN)
        threshold = trigger * 100 // ROOM_TRIGGER_PERCENT
        _small_threshold(client, threshold, ROOM_TRIGGER_PERCENT)
        assert measured < threshold * 0.8
    else:
        _small_threshold(client)
        trigger = AgentRuntimeConfig(
            compaction_threshold_tokens=1_000, compaction_trigger_percent=80
        ).compaction_trigger_tokens
    assert measured >= trigger * TRIGGER_MARGIN
    return conversation_id


def _request_text(request: Any) -> str:
    return "\n".join(str(message.get("content")) for message in request.messages)


# --- the trigger and the same-run continuation ------------------------------------------


def test_the_trigger_asks_the_agent_and_the_turn_continues_in_the_same_run(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client)
    fake = FakeChatGenerator([text_result(HANDOFF), text_result("It is dated 2021-06-03.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "When was it bought?")

    # One run: the compaction turn first, then the person's answer.
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "It is dated 2021-06-03."
    assert len(fake.requests) == 2
    first, second = (_request_text(request) for request in fake.requests)
    # The agent saw the request as the newest user-role message, in its own
    # context and with its own model.
    last_user = [m for m in fake.requests[0].messages if m.get("role") == "user"][-1]
    assert str(last_user["content"]).startswith("<compaction_request")
    assert "Please don't answer the person's latest message yet" in first
    assert "Before we go on: this conversation has nearly filled your context" in first
    # Then it answers on the compacted context: the note, not the old turns.
    assert "copperkettle receipt dated 2021-06-03" in second
    assert "Answer 1." not in second
    assert "<compaction_request" not in second

    entries = _entries(client, conversation_id)
    requests = [entry for entry in entries if entry["kind"] == KIND_COMPACTION_REQUEST]
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    assert len(requests) == 1
    run_key = requests[0]["data"]["compaction_run_id"]
    assert requests[0]["data"]["auto"] is True
    assert requests[0]["data"]["reason"] == "auto_context_threshold"
    data = boundary["data"]
    assert data["compaction_run_id"] == run_key
    assert data["summary_source"] == "agent"
    assert data["compaction_status"] == "agent_summary"
    assert data["summary_model"]
    # The waiting message is never folded.
    assert data["folded_turns"] == 2
    assert data["compaction_request_entry_ids"] == [requests[0]["id"]]
    handoff = next(entry for entry in entries if entry["id"] == data["handoff_entry_id"])
    assert handoff["kind"] == KIND_ASSISTANT
    assert handoff["data"]["compaction_run_id"] == run_key
    # The waiting message is not in the boundary: a copy of it follows the
    # boundary whole, and the agent answers that copy.
    assert "When was it bought?" not in boundary["model"][0]["content"]
    (copy,) = [entry for entry in entries if entry["data"].get("carried_from_entry_id")]
    assert copy["kind"] == KIND_USER
    assert copy["id"] > boundary["id"]
    assert copy["data"]["carried_from_entry_id"] == body["user_entry"]["id"]
    assert second.count("When was it bought?") == 1
    # The answer is the person's turn, never the handoff note.
    assert body["assistant_entry"]["id"] != handoff["id"]


def test_below_the_trigger_nothing_is_compacted(client: TestClient) -> None:
    conversation_id = _conversation(client, "Short question.")
    fake = FakeChatGenerator.from_texts("Short answer.")
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Another.")
    assert body["answer"] == "Short answer."
    assert len(fake.requests) == 1
    kinds = {entry["kind"] for entry in _entries(client, conversation_id)}
    assert KIND_COMPACTION_REQUEST not in kinds and KIND_COMPACTION not in kinds


def test_the_trigger_is_a_bounded_share_of_the_threshold(client: TestClient) -> None:
    config = AgentRuntimeConfig()
    assert config.compaction_trigger_percent == 80
    assert config.compaction_trigger_tokens == 60_000
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    assert defaults["compaction_trigger_percent"] == 80
    for bad in (49, 96):
        refused = client.put(
            "/api/v1/agent/settings",
            json={**defaults, "compaction_trigger_percent": bad},
        )
        assert refused.status_code == 400, refused.text
    stored = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_trigger_percent": 70},
    )
    assert stored.status_code == 200, stored.text
    assert stored.json()["config"]["compaction_trigger_percent"] == 70


# --- tools inside the compaction turn ---------------------------------------------------


def test_the_agent_saves_a_memory_then_its_note_is_stored_and_searchable(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    conversation_id = _long_history(client, room=True)
    fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {"content": "Copperkettle receipt is in file 9.", "subject": "agent"},
                call_id="call_mem",
            ),
            text_result(HANDOFF + "- my memory holds where the receipt is\n"),
            text_result("Done."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Keep going.")
    assert body["answer"] == "Done."
    # The compaction turn's tool result is not the person's answer.
    assert all(item["data"].get("tool") != "save_memory" for item in body["tool_results"])

    entries = _entries(client, conversation_id)
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    run_key = boundary["data"]["compaction_run_id"]
    (memory_result,) = [
        entry
        for entry in entries
        if entry["kind"] == KIND_TOOL_RESULT and entry["data"].get("tool") == "save_memory"
    ]
    assert memory_result["data"]["compaction_run_id"] == run_key
    assert memory_result["data"]["status"] == "ok"
    assert boundary["data"]["compaction_memories_saved"] == 1
    assert boundary["data"]["compaction_tool_calls"] == 1
    assert boundary["data"]["compaction_steps"] == 2
    memories = client.get("/api/v1/memories", params={"subject": "agent", "limit": 10})
    assert memories.status_code == 200, memories.text
    assert any(
        "Copperkettle receipt is in file 9." in item["content"]
        for item in memories.json()["resources"]
    )

    # The note is history text: windowed under the boundary, found by grep.
    index_all(client)
    with owner_engine.connect() as connection:
        windows = connection.execute(
            text(
                "SELECT content FROM chunk WHERE source_kind = 'history' "
                "AND source_id = :entry_id AND is_current"
            ),
            {"entry_id": boundary["id"]},
        ).all()
        handoff_windows = connection.execute(
            text(
                "SELECT count(*) FROM chunk WHERE source_kind = 'history' AND source_id = :entry_id"
            ),
            {"entry_id": boundary["data"]["handoff_entry_id"]},
        ).scalar_one()
    assert "copperkettle receipt dated 2021-06-03" in "".join(str(row[0]) for row in windows)
    # The handoff reply itself is not indexed a second time.
    assert handoff_windows == 0
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [tool_call_result("history_message", {"grep": "copperkettle"}), text_result("ok")]
    )
    # Searched from another conversation: history search leaves out the
    # asking conversation's own active context. A fresh conversation stays
    # below the trigger whatever the tool descriptions weigh.
    _small_threshold(client, 400_000, 50)
    asking = client.post(CONVERSATIONS, json={"title": "Asking"}).json()
    found = _send(client, int(asking["id"]), "Search our history.")
    grep = next(
        item for item in found["tool_results"] if item["data"].get("tool") == "history_message"
    )
    roles = {match["role"] for match in grep["data"]["matches"]}
    assert "compaction" in roles
    matched_ids = {int(match["message_id"]) for match in grep["data"]["matches"]}
    assert boundary["data"]["handoff_entry_id"] not in matched_ids


def test_the_tool_steps_are_capped_then_the_note_is_required(client: TestClient) -> None:
    conversation_id = _long_history(client, room=True)
    calls = [
        tool_call_result("calculate", {"expression": f"{index} + 1"}, call_id=f"c{index}")
        for index in range(SELF_COMPACTION_MAX_TOOL_STEPS)
    ]
    fake = FakeChatGenerator(
        [
            *calls,
            # A fifth call is not offered tools; a stray call is dropped.
            tool_call_result("calculate", {"expression": "9"}, call_id="stray", text=HANDOFF),
            text_result("Continued."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Next.")
    assert body["answer"] == "Continued."
    offered = [len(request.tools) for request in fake.requests]
    assert all(count > 0 for count in offered[:SELF_COMPACTION_MAX_TOOL_STEPS])
    assert offered[SELF_COMPACTION_MAX_TOOL_STEPS] == 0
    entries = _entries(client, conversation_id)
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    assert boundary["data"]["compaction_status"] == "agent_summary"
    assert boundary["data"]["compaction_tool_calls"] == SELF_COMPACTION_MAX_TOOL_STEPS
    assert not any(
        entry["kind"] == KIND_TOOL_RESULT and entry["data"].get("tool_call_id") == "stray"
        for entry in entries
    )


def test_an_approval_gated_call_is_refused_inside_the_compaction(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client, room=True)
    fake = FakeChatGenerator(
        [
            # A memory about the person needs approval, which cannot be asked.
            tool_call_result("save_memory", {"content": "Person fact."}, call_id="gated"),
            text_result(HANDOFF),
            text_result("Continued."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Next.")
    assert body["run"]["status"] == "completed"
    entries = _entries(client, conversation_id)
    refused = next(
        entry
        for entry in entries
        if entry["kind"] == KIND_TOOL_RESULT and entry["data"].get("tool") == "save_memory"
    )
    assert refused["data"]["status"] == "error"
    assert refused["data"]["error_code"] == "compaction_approval_unavailable"
    assert not any(entry["kind"] == "ui.notice" for entry in entries)


# --- retry and fallback -----------------------------------------------------------------


def test_an_unusable_reply_is_asked_once_more(client: TestClient) -> None:
    conversation_id = _long_history(client)
    fake = FakeChatGenerator([text_result("ok"), text_result(HANDOFF), text_result("Continued.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Next.")
    assert body["answer"] == "Continued."
    entries = _entries(client, conversation_id)
    requests = [entry for entry in entries if entry["kind"] == KIND_COMPACTION_REQUEST]
    assert [entry["data"]["attempt"] for entry in requests] == [1, 2]
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    assert boundary["data"]["compaction_status"] == "agent_summary"
    assert "<compaction_request" in _request_text(fake.requests[1])
    assert 'attempt="2"' in _request_text(fake.requests[1])


def test_two_failures_fall_back_without_any_model_and_the_turn_continues(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client)
    fake = FakeChatGenerator([text_result(""), text_result("  "), text_result("Continued.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Next.")
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Continued."
    # Two attempts plus the person's turn: no other model call.
    assert len(fake.requests) == 3
    entries = _entries(client, conversation_id)
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    data = boundary["data"]
    assert data["compaction_status"] == "fallback"
    assert data["fallback_reason"] == "empty"
    assert data["summary_source"] == "deterministic"
    content = boundary["model"][0]["content"]
    assert "Handoff note unavailable (empty)" in content
    assert "## Most recent turns" in content
    assert "warranty card" in content
    assert "compaction_request" not in content


def test_a_provider_failure_retries_then_falls_back(client: TestClient) -> None:
    conversation_id = _long_history(client)
    # Nothing scripted: both attempts fail at the provider; the person's turn
    # then fails the same way, but the boundary is already written.
    fake = FakeChatGenerator([])
    client.app.state.agent_chat_generator = fake
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Next."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    entries = _entries(client, conversation_id)
    requests = [entry for entry in entries if entry["kind"] == KIND_COMPACTION_REQUEST]
    assert len(requests) == 2
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    assert boundary["data"]["fallback_reason"] == "provider_error"
    failed = [
        entry
        for entry in entries
        if entry["kind"] == KIND_ASSISTANT
        and entry["data"].get("compaction_run_id") == boundary["data"]["compaction_run_id"]
    ]
    assert len(failed) == 2
    assert all(entry["data"]["finish_reason"] == "error" for entry in failed)


def test_the_compaction_turn_has_a_deadline(client: TestClient) -> None:
    conversation_id = _long_history(client)
    client.app.state.agent_compaction_timeout_seconds = 0.0
    fake = FakeChatGenerator([text_result("Continued.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Next.")
    assert body["answer"] == "Continued."
    (boundary,) = [
        entry for entry in _entries(client, conversation_id) if entry["kind"] == KIND_COMPACTION
    ]
    assert boundary["data"]["fallback_reason"] == "timeout"
    # A timeout is not asked again.
    assert (
        boundary["data"]["compaction_request_entry_ids"]
        and len(boundary["data"]["compaction_request_entry_ids"]) == 1
    )


# --- manual compaction ------------------------------------------------------------------


def test_manual_compaction_is_the_same_turn_without_a_pending_request(
    client: TestClient,
) -> None:
    conversation_id = _conversation(client, "Find the copperkettle receipt.", "Thanks.")
    fake = FakeChatGenerator.from_texts(HANDOFF)
    client.app.state.agent_chat_generator = fake
    response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert response.status_code == 200, response.text
    entry = response.json()
    assert entry["kind"] == KIND_COMPACTION
    assert entry["data"]["auto"] is False
    assert entry["data"]["summary_source"] == "agent"
    prompt = _request_text(fake.requests[0])
    assert "<compaction_request" in prompt
    assert "the person asked to compact the conversation now" in prompt
    assert "nearly filled your context" not in prompt
    assert "don't answer the person's latest message yet" not in prompt
    # The run that carried it completed; a new message works normally.
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Hello again.")
    assert _send(client, conversation_id, "Hi.")["answer"] == "Hello again."


# --- older entries ----------------------------------------------------------------------


def test_an_older_auxiliary_model_compaction_still_loads_and_replays(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    conversation_id = _conversation(client, "Old ask.")
    with owner_engine.begin() as connection:
        user_id = connection.execute(
            text("SELECT DISTINCT user_id FROM agent_entry WHERE conversation_id = :id"),
            {"id": conversation_id},
        ).scalar_one()
    draft = build_compaction_draft(
        [TranscriptEntry(id=1, kind=KIND_USER, messages=({"role": "user", "content": "x"},))],
        reason="manual",
        auto=False,
        model_summary="Old auxiliary summary of the plumtree.",
    )
    with owner_engine.begin() as connection:
        new_id = connection.execute(
            text(
                "INSERT INTO agent_entry (user_id, conversation_id, kind, model, data, "
                "created_at) VALUES (:user_id, :conversation_id, "
                "'pi.compaction', CAST(:model AS jsonb), CAST(:data AS jsonb), now()) "
                "RETURNING id"
            ),
            {
                "user_id": user_id,
                "conversation_id": conversation_id,
                "model": json.dumps(list(draft.messages)),
                "data": json.dumps(
                    {
                        **(draft.data or {}),
                        "summary_source": "auxiliary_model",
                        "summary_model": "aux",
                    }
                ),
            },
        ).scalar_one()
        connection.execute(
            text("UPDATE agent_entry SET head_entry_id = id WHERE id = :id"),
            {"id": new_id},
        )
    entries = _entries(client, conversation_id)
    old = next(entry for entry in entries if entry["id"] == new_id)
    assert old["data"]["summary_source"] == "auxiliary_model"
    assert "compaction_run_id" not in old["data"]
    fake = FakeChatGenerator.from_texts("Still fine.")
    client.app.state.agent_chat_generator = fake
    assert _send(client, conversation_id, "Continue.")["answer"] == "Still fine."
    assert "Old auxiliary summary of the plumtree." in _request_text(fake.requests[0])


# --- pure helpers -----------------------------------------------------------------------


def test_the_request_names_notes_memories_and_history_ids() -> None:
    prompt = render_compaction_request(
        display_chars=15_000, max_chars=60_000, max_tokens=45_692, pending_user_turn=True
    )
    for needle in ("save_memory", "text_edit", "history_message", "[history:", "[memory:"):
        assert needle in prompt, needle
    assert 'tool_steps_max="4"' in prompt
    assert 'output_tokens_max="45692"' in prompt
    # Memories and history ids come first; a file only when the work already
    # lives in the person's files, never a new file for the handoff.
    assert "never create a new file in the archive just for this handoff" in prompt
    assert prompt.index("save_memory") < prompt.index("text_edit")
    assert "whole and unchanged" in prompt
    assert "Please don't answer the person's latest message yet" in prompt
    assert "attempt" in render_compaction_retry("empty")
    assert not is_usable_handoff("   ok   ")
    assert is_usable_handoff("A handoff with enough words to use.")


_SAME_FOR_EVERY_REASON = (
    "(This message comes from the system, not from the person.)",
    "a log of the person's requests, and their latest request verbatim",
    "a forgotten source can no longer be cited or reopened",
    "at most 4 steps",
    'save_memory with subject "agent"',
    "history_message",
    "never create a new file in the archive just for this handoff",
    "Don't start new work on the person's task",
    "don't save to the person's own memories",
    "without tool calls: that reply is the note",
    "## Goal and completion criteria\n",
    "## Next steps\n",
    "Output only the handoff note.",
    "Never write more than 40000 characters",
    "one reply of 33192 tokens",
)


@pytest.mark.parametrize(
    ("reason", "opening"),
    [
        ("auto_context_threshold", "this conversation has nearly filled your context"),
        ("manual", "the person asked to compact the conversation now"),
        ("output_limit", "your last step ran out of output room"),
        ("provider_context_overflow", "your last step did not fit the model's context"),
        ("something_new", "this conversation has nearly filled your context"),
    ],
)
def test_the_request_reads_as_a_turn_and_keeps_every_instruction(reason: str, opening: str) -> None:
    prompt = render_compaction_request(
        display_chars=10_000,
        max_chars=40_000,
        max_tokens=33_192,
        pending_user_turn=True,
        reason=reason,
    )
    body = prompt.split(">", 1)[1]
    # One ordinary conversational ask: why now, then what to do.
    assert body.startswith(f"Before we go on: {opening}")
    assert "so please pause here and write yourself a handoff note." in body
    # The old spec-sheet labels are gone; the instructions are not.
    assert "Rules:" not in body and "\nLength:" not in body
    for needle in _SAME_FOR_EVERY_REASON:
        assert needle in prompt, needle
    assert prompt.endswith("</compaction_request>")


def test_a_stored_request_replays_exactly_as_stored() -> None:
    """Append-only: an old request is never re-rendered with new wording."""
    stored_v1 = (
        '<compaction_request attempt="1" tool_steps_max="4">The conversation '
        "context is nearly full. This message is from the system, not from the "
        "person. Before the conversation continues, write yourself a handoff "
        "note.</compaction_request>"
    )
    entries = [
        TranscriptEntry(id=1, kind=KIND_USER, messages=({"role": "user", "content": "q"},)),
        TranscriptEntry(
            id=2,
            kind=KIND_COMPACTION_REQUEST,
            messages=({"role": "user", "content": stored_v1},),
            data={"compaction_run_id": "run", "prompt_version": "self-compaction-v1"},
        ),
    ]
    context = build_context(entries)
    assert context.messages[-1] == {"role": "user", "content": stored_v1}


def test_counts_and_turn_membership_read_the_run_key() -> None:
    key = "abc"
    entries = [
        TranscriptEntry(id=1, kind=KIND_USER, messages=({"role": "user", "content": "q"},)),
        TranscriptEntry(
            id=2,
            kind=KIND_COMPACTION_REQUEST,
            messages=({"role": "user", "content": "<compaction_request/>"},),
            data={"compaction_run_id": key},
        ),
        TranscriptEntry(id=3, kind=KIND_ASSISTANT, messages=(), data={"compaction_run_id": key}),
        TranscriptEntry(
            id=4,
            kind=KIND_TOOL_RESULT,
            messages=(),
            data={"compaction_run_id": key, "tool": "save_memory", "status": "ok"},
        ),
        TranscriptEntry(
            id=5,
            kind=KIND_TOOL_RESULT,
            messages=(),
            data={"compaction_run_id": key, "tool": "text_edit", "status": "ok"},
        ),
        TranscriptEntry(id=6, kind=KIND_ASSISTANT, messages=(), data={"compaction_run_id": key}),
    ]
    counts = compaction_turn_counts(entries, key)
    assert counts == {
        "compaction_steps": 2,
        "compaction_tool_calls": 2,
        "compaction_memories_saved": 1,
        "compaction_notes_written": 1,
    }
    assert not is_compaction_turn_entry(entries[0])
    assert all(is_compaction_turn_entry(entry) for entry in entries[1:])
    text_value = fallback_summary(entries, reason="timeout", previous_chars=500, recent_chars=500)
    assert text_value.startswith("[Handoff note unavailable (timeout).")
    assert "User: q" in text_value
    assert "compaction_request" not in text_value


# --- review fixes ----------------------------------------------------------------------


class _StopAfterCalls(FakeChatGenerator):
    """A fake that asks the run to stop after its n-th completion."""

    def __init__(self, results: list[Any], engine: Engine, *, stop_after: int = 1) -> None:
        super().__init__(results)
        self._engine = engine
        self._stop_after = stop_after

    async def complete_chat(self, *args: Any, **kwargs: Any) -> Any:
        result = await super().complete_chat(*args, **kwargs)
        if len(self.requests) == self._stop_after:
            with self._engine.begin() as connection:
                connection.execute(
                    text("UPDATE agent_run SET abort_requested = true WHERE status = 'running'")
                )
        return result


def _runs(engine: Engine, conversation_id: int) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT id, purpose, status, last_entry_id FROM agent_run "
                "WHERE conversation_id = :id ORDER BY id"
            ),
            {"id": conversation_id},
        ).mappings()
        return [dict(row) for row in rows]


def _sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for frame in body.split("\n\n"):
        name = None
        data = None
        for line in frame.splitlines():
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: ") :])
        if name is not None and isinstance(data, dict):
            events.append((name, data))
    return events


def test_the_waiting_message_is_carried_whole_with_all_its_data(client: TestClient) -> None:
    conversation_id = _long_history(client)
    # Longer than the boundary's verbatim share (10,000 characters).
    long_message = "Please compare these notes carefully. " + "ledger-line " * 1_200
    fake = FakeChatGenerator([text_result(HANDOFF), text_result("Compared.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, long_message)
    assert body["answer"] == "Compared."
    entries = _entries(client, conversation_id)
    original = next(entry for entry in entries if entry["id"] == body["user_entry"]["id"])
    (copy,) = [entry for entry in entries if entry["data"].get("carried_from_entry_id")]
    assert copy["model"] == original["model"]
    carried = dict(copy["data"])
    assert carried.pop("carried_from_entry_id") == original["id"]
    # Every data key rides along: time context, request id, companion keys.
    assert carried == original["data"]
    assert "time_context" in carried
    # The answer request holds the whole message once, unclipped.
    answer_request = _request_text(fake.requests[1])
    assert answer_request.count(long_message.strip()) == 1
    # The boundary itself does not fold it, clipped or otherwise.
    boundary_text = answer_request.split("<compaction>")[-1].split("</compaction>")[0]
    assert "ledger-line" not in boundary_text


def test_a_cut_off_note_is_not_a_note(client: TestClient) -> None:
    conversation_id = _long_history(client)
    fake = FakeChatGenerator(
        [
            text_result(HANDOFF, finish_reason="length"),
            text_result(HANDOFF),
            text_result("Continued."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Next.")
    assert body["answer"] == "Continued."
    entries = _entries(client, conversation_id)
    (boundary,) = [entry for entry in entries if entry["kind"] == KIND_COMPACTION]
    assert boundary["data"]["compaction_status"] == "agent_summary"
    first = next(
        entry
        for entry in entries
        if entry["kind"] == KIND_ASSISTANT and entry["data"].get("compaction_failure")
    )
    assert first["data"]["compaction_failure"] == "output_limit"
    assert first["data"]["finish_reason"] == "length"
    assert "cut off at the output limit" in _request_text(fake.requests[1])


def test_the_note_is_sized_to_the_endpoint_cap_never_above_it(client: TestClient) -> None:
    conversation_id = _long_history(client)
    fake = FakeChatGenerator([text_result(HANDOFF), text_result("Continued.")])
    # A low real cap: the call keeps it, and the note shrinks to fit.
    fake.max_output_tokens = 4_096  # type: ignore[misc]
    client.app.state.agent_chat_generator = fake
    assert _send(client, conversation_id, "Next.")["answer"] == "Continued."
    request = _request_text(fake.requests[0])
    assert 'output_tokens_max="4096"' in request
    assert "one reply of 4096 tokens" in request
    head = request.split("<compaction_request", 1)[1].split(">", 1)[0]
    attrs = dict(item.split("=", 1) for item in head.split() if "=" in item)
    max_chars = int(attrs["full_summary_max_chars"].strip('"'))
    display = int(attrs["display_summary_target_chars"].strip('"'))
    assert max_chars < 4_096 * 2.3
    assert display <= max_chars
    assert f"Never write more than {max_chars} characters" in request


@pytest.mark.parametrize(
    ("finish", "reason"),
    [("length", "output_limit"), ("content_filter", "content_filter"), ("error", "provider_error")],
)
def test_two_unusable_finishes_fall_back_with_the_precise_reason(
    client: TestClient, finish: str, reason: str
) -> None:
    conversation_id = _long_history(client)
    fake = FakeChatGenerator(
        [
            text_result(HANDOFF, finish_reason=finish),
            text_result(HANDOFF, finish_reason=finish),
            text_result("Continued."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    _send(client, conversation_id, "Next.")
    (boundary,) = [
        entry for entry in _entries(client, conversation_id) if entry["kind"] == KIND_COMPACTION
    ]
    assert boundary["data"]["compaction_status"] == "fallback"
    assert boundary["data"]["fallback_reason"] == reason


def test_a_cut_off_tool_call_step_runs_no_tool(client: TestClient) -> None:
    conversation_id = _long_history(client, room=True)
    cut = replace(
        tool_call_result("calculate", {"expression": "1 + 1"}, call_id="cut"),
        finish_reason="length",
    )
    fake = FakeChatGenerator([cut, text_result(HANDOFF), text_result("Continued.")])
    client.app.state.agent_chat_generator = fake
    _send(client, conversation_id, "Next.")
    entries = _entries(client, conversation_id)
    assert not any(
        entry["kind"] == KIND_TOOL_RESULT and entry["data"].get("tool_call_id") == "cut"
        for entry in entries
    )
    failed = next(
        entry
        for entry in entries
        if entry["kind"] == KIND_ASSISTANT and entry["data"].get("compaction_failure")
    )
    assert failed["data"]["compaction_failure"] == "output_limit"


def test_manual_compaction_streams_as_a_compaction_run(
    client: TestClient, owner_engine: Engine
) -> None:
    conversation_id = _conversation(client, "Find the copperkettle receipt.", "Thanks.")
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(HANDOFF)
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/compact",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _sse_events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "run_start"
    assert events[0][1]["purpose"] == "compaction"
    assert "compaction_start" in names
    end = next(data for name, data in events if name == "compaction_end")
    assert end["status"] == "agent_summary"
    assert isinstance(end["entry_id"], int)
    assert events[-1] == ("run_end", {"run_id": events[0][1]["run_id"], "status": "completed"})
    runs = _runs(owner_engine, conversation_id)
    assert runs[-1]["purpose"] == "compaction"
    assert runs[-1]["status"] == "completed"
    assert all(run["purpose"] == "message" for run in runs[:-1])


def test_a_code_only_manual_compaction_streams_only_its_boundary(client: TestClient) -> None:
    conversation_id = _conversation(client, "Hello.")
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(HANDOFF)
    assert client.post(f"{CONVERSATIONS}/{conversation_id}/compact").status_code == 200
    # Nothing is new after that boundary: no run, no model call.
    fake = FakeChatGenerator([])
    client.app.state.agent_chat_generator = fake
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/compact",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response.text
    events = _sse_events(response.text)
    assert [name for name, _ in events] == ["compaction_start", "compaction_end"]
    assert events[1][1]["fallback_reason"] == "nothing_to_summarize"
    assert fake.requests == []


def test_a_stopped_manual_compaction_never_retries_an_answered_message(
    client: TestClient, owner_engine: Engine
) -> None:
    conversation_id = _conversation(client, "Find the copperkettle receipt.")
    client.app.state.agent_chat_generator = _StopAfterCalls(
        [tool_call_result("history_message", {"grep": "copperkettle"}, call_id="h1")],
        owner_engine,
    )
    stopped = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert stopped.status_code != 200
    runs = _runs(owner_engine, conversation_id)
    compaction_run = runs[-1]
    assert compaction_run["purpose"] == "compaction"
    assert compaction_run["status"] == "cancelled"
    entries = _entries(client, conversation_id)
    turn_entries = [entry for entry in entries if entry["data"].get("compaction_run_id")]
    assert turn_entries
    assert not any(entry["kind"] == KIND_COMPACTION for entry in entries)
    # The run settled at the newest entry it wrote, not before the turn.
    assert compaction_run["last_entry_id"] == max(entry["id"] for entry in turn_entries)
    detail = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    assert detail["compaction_run_statuses"] == {str(compaction_run["id"]): "cancelled"}

    # Retry looks past the compaction run: the message was answered.
    retry = client.post(
        f"{CONVERSATIONS}/{conversation_id}/retry",
        json={},
        headers={"Accept": "application/json"},
    )
    assert retry.status_code == 409, retry.text
    assert retry.json()["error"] == "agent_run_not_retryable"

    # The next message never replays the stopped turn's request.
    fake = FakeChatGenerator.from_texts("Here it is.")
    client.app.state.agent_chat_generator = fake
    assert _send(client, conversation_id, "And now?")["answer"] == "Here it is."
    assert "<compaction_request" not in _request_text(fake.requests[0])


def test_retry_after_a_manual_compaction_retries_the_failed_message(
    client: TestClient,
) -> None:
    conversation_id = _conversation(client, "First ask.")
    client.app.state.agent_chat_generator = FakeChatGenerator([])
    failed = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Second ask."},
        headers={"Accept": "application/json"},
    )
    assert failed.json()["run"]["status"] == "failed"
    compactor = FakeChatGenerator.from_texts(HANDOFF)
    client.app.state.agent_chat_generator = compactor
    assert client.post(f"{CONVERSATIONS}/{conversation_id}/compact").status_code == 200
    answerer = FakeChatGenerator.from_texts("Second answer.")
    client.app.state.agent_chat_generator = answerer
    retry = client.post(
        f"{CONVERSATIONS}/{conversation_id}/retry",
        json={},
        headers={"Accept": "application/json"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["user_entry"]["id"] == failed.json()["user_entry"]["id"]
    assert retry.json()["answer"] == "Second answer."
    # The note knew the message was still waiting, and the message was
    # carried past the boundary whole, once.
    assert "Please don't answer the person's latest message yet" in _request_text(
        compactor.requests[0]
    )
    seen = _request_text(answerer.requests[0])
    assert seen.count("Second ask.") == 1
    assert seen.index("</compaction>") < seen.index("Second ask.")
    entries = _entries(client, conversation_id)
    (copy,) = [entry for entry in entries if entry["data"].get("carried_from_entry_id")]
    assert copy["data"]["carried_from_entry_id"] == failed.json()["user_entry"]["id"]


def test_a_manual_compaction_of_an_answered_message_carries_nothing(client: TestClient) -> None:
    conversation_id = _conversation(client, "First ask.")
    fake = FakeChatGenerator.from_texts(HANDOFF)
    client.app.state.agent_chat_generator = fake
    assert client.post(f"{CONVERSATIONS}/{conversation_id}/compact").status_code == 200
    assert "Please don't answer the person's latest message yet" not in _request_text(
        fake.requests[0]
    )
    entries = _entries(client, conversation_id)
    assert not [entry for entry in entries if entry["data"].get("carried_from_entry_id")]


def test_a_json_manual_compaction_has_a_bounded_deadline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.module.agent.service import agent_service

    conversation_id = _conversation(client, "Find the copperkettle receipt.", "Thanks.")
    monkeypatch.setattr(agent_service, "MANUAL_COMPACTION_TIMEOUT_SECONDS", 0.0)
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(HANDOFF, HANDOFF)
    response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["compaction_status"] == "fallback"
    assert response.json()["data"]["fallback_reason"] == "timeout"


def test_an_unexpected_compaction_error_settles_the_card_and_uses_the_envelope(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.module.agent.service.agent_service import AgentService

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(AgentService, "_agent_compaction_draft", broken)
    conversation_id = _conversation(client, "Find the copperkettle receipt.", "Thanks.")
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(HANDOFF)
    response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert response.status_code == 502, response.text
    body = response.json()
    assert body["error"] == "agent_compaction_failed"
    assert set(body) >= {"status", "error", "detail"}
    assert "boom" not in response.text

    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(HANDOFF)
    streamed = client.post(
        f"{CONVERSATIONS}/{conversation_id}/compact",
        headers={"Accept": "text/event-stream"},
    )
    events = _sse_events(streamed.text)
    names = [name for name, _ in events]
    end = next(data for name, data in events if name == "compaction_end")
    assert end["status"] == "ended"
    assert end["compaction_run_id"]
    assert names.index("compaction_end") < names.index("error")
    assert events[-1][1]["status"] == "failed"


def test_a_stopped_auto_compaction_is_not_replayed_by_the_next_run(
    client: TestClient, owner_engine: Engine
) -> None:
    conversation_id = _long_history(client, room=True)
    client.app.state.agent_chat_generator = _StopAfterCalls(
        [tool_call_result("history_message", {"grep": "copperkettle"}, call_id="h1")],
        owner_engine,
    )
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Next."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["run"]["status"] == "cancelled"
    runs = _runs(owner_engine, conversation_id)
    entries = _entries(client, conversation_id)
    turn_ids = [entry["id"] for entry in entries if entry["data"].get("compaction_run_id")]
    assert runs[-1]["last_entry_id"] == max(turn_ids)
    # Retry the stopped message: the stale request never reaches the model;
    # a new compaction turn starts with its own request instead.
    fake = FakeChatGenerator([text_result(HANDOFF), text_result("Continued.")])
    client.app.state.agent_chat_generator = fake
    retry = client.post(
        f"{CONVERSATIONS}/{conversation_id}/retry",
        json={},
        headers={"Accept": "application/json"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["answer"] == "Continued."
    first = _request_text(fake.requests[0])
    assert first.count("<compaction_request") == 1
    assert "h1" not in json.dumps(fake.requests[0].messages)


def test_manual_compaction_after_an_auto_compaction_summarizes_the_replies(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client)
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [text_result(HANDOFF), text_result("It is dated 2021-06-03.")]
    )
    _send(client, conversation_id, "When was it bought?")
    fake = FakeChatGenerator.from_texts(HANDOFF)
    client.app.state.agent_chat_generator = fake
    response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert response.status_code == 200, response.text
    # The reply after the boundary is something to summarize: the agent ran.
    assert response.json()["data"]["compaction_status"] == "agent_summary"
    assert len(fake.requests) == 1


def test_compaction_does_not_repeat_until_new_context_has_joined(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client)
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [text_result(HANDOFF), text_result("First answer.")]
    )
    _send(client, conversation_id, "Question one.")
    # The boundary alone is near the small trigger: a short message adds too
    # little new context for another compaction.
    fake = FakeChatGenerator.from_texts("Second answer.")
    client.app.state.agent_chat_generator = fake
    assert _send(client, conversation_id, "Question two.")["answer"] == "Second answer."
    assert len(fake.requests) == 1
    # Enough new context: the next message compacts again, and makes progress.
    fake = FakeChatGenerator([text_result(HANDOFF), text_result("Third answer.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, conversation_id, "Question three. " + "context " * 400)
    assert body["answer"] == "Third answer."
    boundaries = [
        entry for entry in _entries(client, conversation_id) if entry["kind"] == KIND_COMPACTION
    ]
    assert len(boundaries) == 2


def test_progress_and_budget_helpers() -> None:
    assert min_new_context_tokens(60_000) == 15_000
    # The default display target fits the default trigger unchanged ...
    assert effective_display_chars(15_000, trigger_tokens=60_000, chars_per_token=2.3) == 15_000
    # ... and shrinks on a small one, never below the minimum.
    assert effective_display_chars(15_000, trigger_tokens=8_000, chars_per_token=2.3) == 4_600
    assert effective_display_chars(15_000, trigger_tokens=800, chars_per_token=2.3) == 2_000
    # The note fits the endpoint's own cap and is never given a larger one.
    # An Anthropic endpoint always has a cap; a small one shrinks the note.
    small = compaction_note_budget(
        15_000, chars_per_token=2.3, endpoint_cap=4_096, catalog_cap=64_000
    )
    assert small.max_tokens == 4_096
    assert small.max_chars == small.display_chars == 4_915
    # An uncapped OpenAI-compatible endpoint fits the model catalog's limit.
    known = compaction_note_budget(15_000, chars_per_token=2.3, endpoint_cap=0, catalog_cap=8_192)
    assert known.max_tokens == 8_192
    assert known.max_chars == known.display_chars == 9_830
    # A large cap leaves the configured sizes alone.
    large = compaction_note_budget(
        15_000, chars_per_token=2.3, endpoint_cap=64_000, catalog_cap=None
    )
    assert (large.display_chars, large.max_chars, large.max_tokens) == (15_000, 60_000, 64_000)
    # Uncapped and unknown: the request states the size the note needs.
    unknown = compaction_note_budget(15_000, chars_per_token=2.3, endpoint_cap=0, catalog_cap=None)
    assert (unknown.max_chars, unknown.max_tokens) == (60_000, 45_692)
    assert handoff_failure("stop", HANDOFF) is None
    assert handoff_failure("refusal", HANDOFF) == "refusal"
    assert handoff_failure("stop", "ok") == "empty"


# --- live progress over the stream ------------------------------------------------------


def _stream_message(
    client: TestClient, conversation_id: int, content: str
) -> list[tuple[str, dict[str, Any]]]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response.text
    return _sse_events(response.text)


def _compaction_slice(
    events: list[tuple[str, dict[str, Any]]],
) -> list[tuple[str, dict[str, Any]]]:
    names = [name for name, _ in events]
    return events[names.index("compaction_start") : names.index("compaction_end") + 1]


def test_an_auto_compaction_streams_its_progress_note_and_tool_steps(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client, room=True)
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {"content": "Copperkettle receipt is in file 9.", "subject": "agent"},
                call_id="call_mem",
                reasoning="Keep where the receipt is.",
            ),
            text_result(HANDOFF),
            text_result("Done."),
        ]
    )
    events = _stream_message(client, conversation_id, "Keep going.")
    turn = _compaction_slice(events)
    names = [name for name, _ in turn]
    start = turn[0][1]
    assert start["auto"] is True
    assert start["max_tool_steps"] == SELF_COMPACTION_MAX_TOOL_STEPS
    assert start["max_attempts"] == 2
    assert start["timeout_s"] > 0
    assert start["estimated_tokens"] >= start["trigger_tokens"] > 0
    progress = [data for name, data in turn if name == "compaction_progress"]
    assert [(item["phase"], item["attempt"], item["step"]) for item in progress] == [
        ("working", 1, 1),
        ("working", 1, 2),
        ("saving", 1, None),
    ]
    assert all(item["compaction_run_id"] == start["compaction_run_id"] for item in progress)
    assert progress[0]["tools_offered"] is True
    assert progress[0]["retry_reason"] is None
    assert progress[-1]["fallback"] is False
    assert progress[-1]["fallback_reason"] is None
    # Each step announces itself before its own message starts: the thinking,
    # the tool step, then the note streamed as text deltas.
    first_step = names.index("compaction_progress")
    assert names[first_step + 1] == "message_start"
    assert names.index("reasoning_delta") < names.index("tool_start")
    assert names.index("tool_start") < names.index("tool_end")
    note_step = [index for index, name in enumerate(names) if name == "compaction_progress"][1]
    assert names.index("tool_end") < note_step
    note = "".join(data["delta"] for name, data in turn[note_step:] if name == "message_delta")
    assert note == HANDOFF
    assert names[-2:] == ["compaction_progress", "compaction_end"]
    assert turn[-1][1]["status"] == "agent_summary"
    # The person's answer streams after the boundary, in the same run.
    after = events[events.index(turn[-1]) + 1 :]
    assert "".join(data["delta"] for name, data in after if name == "message_delta") == "Done."
    assert after[-1][0] == "run_end"


def test_a_retried_and_fallen_back_compaction_says_so_while_it_streams(
    client: TestClient,
) -> None:
    conversation_id = _long_history(client)
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [text_result(""), text_result("  "), text_result("Continued.")]
    )
    turn = _compaction_slice(_stream_message(client, conversation_id, "Next."))
    progress = [data for name, data in turn if name == "compaction_progress"]
    # Past the threshold no tools are offered: every step must write the note.
    assert [(item["phase"], item["attempt"], item["step"]) for item in progress] == [
        ("writing_note", 1, 1),
        ("writing_note", 2, 1),
        ("saving", 2, None),
    ]
    assert progress[0]["tools_offered"] is False
    assert progress[1]["retry_reason"] == "empty"
    assert progress[-1]["fallback"] is True
    assert progress[-1]["fallback_reason"] == "empty"
    end = turn[-1][1]
    assert (end["status"], end["fallback_reason"]) == ("fallback", "empty")


def test_a_manual_compaction_streams_the_same_progress(client: TestClient) -> None:
    conversation_id = _conversation(client, "Find the copperkettle receipt.", "Thanks.")
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(HANDOFF)
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/compact",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response.text
    turn = _compaction_slice(_sse_events(response.text))
    assert turn[0][1]["auto"] is False
    phases = [data["phase"] for name, data in turn if name == "compaction_progress"]
    assert phases[0] in {"working", "writing_note"}
    assert phases[-1] == "saving"
    assert "".join(data["delta"] for name, data in turn if name == "message_delta") == HANDOFF
