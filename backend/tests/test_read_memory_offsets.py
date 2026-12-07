"""read_memory (archive-tools-v40): offsets, per-item limits, memory_walk, kinds, repair.

The asked-for memory is read from ``offset`` and every other memory from 0,
each at most ``show_char_length`` characters with its own ``total_chars`` and
``truncated``; ``memory_walk`` is a signed neighbour count (negative earlier,
positive newer); ``memory_id`` is an integer only, refused before any
conversion; a missing id names the other scope when that scope has it.
"""

from typing import Any, cast

from fastapi.testclient import TestClient

from app.module.agent.test.fake_chat_generator import text_result, tool_call_result
from tests.helpers import create_memory

MEMORIES = "/api/v1/memories"
CONVERSATIONS = "/api/v1/agent/conversations"


def _memory(client: TestClient, content: str, occurred_at: str) -> int:
    created = create_memory(client, content, occurred_at)
    return int(cast(dict[str, Any], created["memory"])["memory_id"])


def _reads(client: TestClient, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run read_memory calls in one agent turn and return their result entries."""
    from app.module.agent.test.fake_chat_generator import FakeChatGenerator

    steps = [tool_call_result("read_memory", call, call_id=f"c{n}") for n, call in enumerate(calls)]
    client.app.state.agent_chat_generator = FakeChatGenerator([*steps, text_result("Done.")])
    conversation = client.post(CONVERSATIONS, json={"title": "Reads"}).json()
    response = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": "Go."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return [entry for entry in response.json()["entries"] if entry["kind"] == "pi.tool-result"]


def _model_text(entry: dict[str, Any]) -> str:
    return " ".join(str(part.get("content", "")) for part in entry["model"])


def test_offset_reads_only_the_target_and_neighbours_start_at_zero(
    client: TestClient,
) -> None:
    first = _memory(client, "Alpha " * 50, "2026-03-01T09:00:00Z")
    target = _memory(client, "Bravo " * 50, "2026-03-02T09:00:00Z")
    newer = _memory(client, "Charlie " * 50, "2026-03-03T09:00:00Z")
    (walk_back, walk_on, plain) = _reads(
        client,
        [
            {"memory_id": target, "offset": 6, "show_char_length": 12, "memory_walk": -1},
            {"memory_id": target, "show_char_length": 12, "memory_walk": 2},
            {"memory_id": target},
        ],
    )
    data = walk_back["data"]
    assert data["target"]["content"] == "Bravo Bravo "
    assert data["target"]["offset_start"] == 6 and data["target"]["next_offset"] == 18
    assert data["target"]["kind"] == "memory" and data["target"]["mode"] == "offset"
    assert data["neighbors_before"] == [first] and data["neighbors_after"] == []
    (neighbour,) = data["neighbors"]
    # A neighbour always starts at 0, clipped at show_char_length on its own.
    assert neighbour["content"] == "Alpha Alpha "
    assert neighbour["direction"] == "before" and neighbour["truncated"] is True
    assert neighbour["total_chars"] == len(("Alpha " * 50).strip())
    assert 'direction="before"' in _model_text(walk_back)

    assert walk_on["data"]["neighbors_after"] == [newer]
    assert walk_on["data"]["neighbors_before"] == []
    # The default reads no neighbours (memory_walk 0).
    assert plain["data"]["neighbors"] == [] and plain["data"]["memory_walk"] == 0


def test_memory_id_is_an_integer_and_memory_range_is_gone(client: TestClient) -> None:
    target = _memory(client, "Delta note.", "2026-03-04T09:00:00Z")
    (as_text, as_bool, old_range) = _reads(
        client,
        [
            {"memory_id": str(target)},
            {"memory_id": True},
            {"memory_id": target, "memory_range": 2},
        ],
    )
    assert as_text["data"]["error_code"] == "memory_id_type_error"
    assert f"pass memory_id={target}" in as_text["data"]["detail"]
    assert as_bool["data"]["error_code"] == "memory_id_type_error"
    assert old_range["data"]["error_code"] == "invalid_tool_arguments"
    assert "memory_walk" in old_range["data"]["detail"]
    assert "negative" in old_range["data"]["detail"]


def test_a_missing_id_names_the_scope_that_has_it(client: TestClient) -> None:
    archive = _memory(client, "Echo note.", "2026-03-05T09:00:00Z")
    agent = client.post(MEMORIES, params={"subject": "agent"}, json={"content": "My own note."})
    assert agent.status_code in (200, 201), agent.text
    agent_id = int(agent.json()["memory"]["memory_id"])
    (wrong_scope, wrong_other, nowhere) = _reads(
        client,
        [
            {"memory_id": agent_id},
            {"memory_id": archive, "scope": "self"},
            {"memory_id": 987_654},
        ],
    )
    assert wrong_scope["data"]["error_code"] == "memory_not_found"
    assert 'scope "self"' in wrong_scope["data"]["detail"]
    assert wrong_other["data"]["error_code"] == "memory_not_found"
    assert 'is in scope "archive"' in wrong_other["data"]["detail"]
    assert nowhere["data"]["error_code"] == "memory_not_found"
    assert "is in scope" not in nowhere["data"]["detail"]


def test_self_scope_honours_trace_history(client: TestClient) -> None:
    first = client.post(MEMORIES, params={"subject": "agent"}, json={"content": "Old plan."})
    old_id = int(first.json()["memory"]["memory_id"])
    second = client.post(
        MEMORIES,
        params={"subject": "agent"},
        json={"content": "New plan.", "supersedes": [old_id]},
    )
    assert second.status_code in (200, 201), second.text
    new_id = int(second.json()["memory"]["memory_id"])
    (traced, untraced) = _reads(
        client,
        [
            {"memory_id": new_id, "scope": "self"},
            {"memory_id": new_id, "scope": "self", "trace_history": False},
        ],
    )
    assert traced["data"]["chain_ids"] == [old_id]
    assert untraced["data"]["chain_ids"] == []
    assert 'kind="memory"' in _model_text(traced)
