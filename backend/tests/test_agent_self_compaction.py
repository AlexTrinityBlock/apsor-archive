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
from typing import Any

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
from app.module.agent.domain.self_compaction_domain import (
    SELF_COMPACTION_MAX_TOOL_STEPS,
    compaction_turn_counts,
    fallback_summary,
    is_compaction_turn_entry,
    is_usable_handoff,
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


def _long_history(client: TestClient, *, room: bool = False) -> int:
    """A conversation whose active context is past the compaction trigger.

    With ``room`` the trigger is half of a threshold the history stays well
    below, so the compaction turn may still use its tools.
    """
    words = 400
    extra = ["More context. " + "notes " * 3_000 for _ in range(2)] if room else []
    conversation_id = _conversation(
        client,
        "Find the copperkettle receipt. " + "background " * words,
        *extra,
        "And the warranty card. " + "details " * words,
    )
    if room:
        _small_threshold(client, 40_000, 50)
    else:
        _small_threshold(client)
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
    assert "Do not answer the person's latest message now" in first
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
    assert data["folded_turns"] == 3
    assert data["compaction_request_entry_ids"] == [requests[0]["id"]]
    handoff = next(entry for entry in entries if entry["id"] == data["handoff_entry_id"])
    assert handoff["kind"] == KIND_ASSISTANT
    assert handoff["data"]["compaction_run_id"] == run_key
    # The latest request is copied verbatim into the boundary.
    assert "When was it bought?" in boundary["model"][0]["content"]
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
    # asking conversation's own active context.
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
    assert "Do not answer the person's latest message now" not in prompt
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
        display_chars=15_000, max_chars=60_000, pending_user_turn=True
    )
    for needle in ("save_memory", "text_edit", "history_message", "[history:", "[memory:"):
        assert needle in prompt, needle
    assert 'tool_steps_max="4"' in prompt
    assert "attempt" in render_compaction_retry("empty")
    assert not is_usable_handoff("   ok   ")
    assert is_usable_handoff("A handoff with enough words to use.")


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
