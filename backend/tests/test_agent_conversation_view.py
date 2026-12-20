"""``GET /conversations/{id}/view`` composes the reads that open a conversation."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_calls_result,
)
from tests.conftest import UserClient

CONVERSATIONS = "/api/v1/agent/conversations"


def _get(client: TestClient, path: str, **params: Any) -> Any:
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _waiting_conversation(client: TestClient) -> int:
    """A conversation whose run waits on one save_memory approval."""
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    (
                        "save_memory",
                        {"content": "The view note.", "supersedes": [], "user_confirmed": True},
                    )
                ],
                call_ids=["call_view_memory"],
            ),
            text_result("Saved."),
        ]
    )
    created = client.post(CONVERSATIONS, json={"title": "View"})
    assert created.status_code == 201, created.text
    conversation_id = int(created.json()["id"])
    turn = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Remember the view note."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    assert turn.json()["run"]["status"] == "waiting"
    return conversation_id


def test_view_equals_the_individual_endpoints(client: TestClient) -> None:
    conversation_id = _waiting_conversation(client)
    base = f"{CONVERSATIONS}/{conversation_id}"

    view = _get(client, f"{base}/view", limit=200)

    assert set(view) == {
        "conversation",
        "active_run",
        "pending_approvals",
        "expired_approvals",
        "web_sources",
    }
    assert view["conversation"] == _get(client, base, limit=200)
    assert view["active_run"] == _get(client, f"{base}/active-run")
    assert view["pending_approvals"] == _get(client, f"{base}/approvals", status="pending")
    assert view["expired_approvals"] == _get(client, f"{base}/approvals", status="expired")
    assert view["web_sources"] == _get(client, f"{base}/web-sources")
    # The waiting run and its approval are really there, not two empty answers.
    assert view["active_run"]["run"]["status"] == "waiting"
    assert [item["tool_name"] for item in view["pending_approvals"]["resources"]] == ["save_memory"]
    assert view["expired_approvals"]["resources"] == []


def test_view_of_a_new_conversation_is_empty_but_complete(client: TestClient) -> None:
    client.app.state.agent_chat_generator = FakeChatGenerator([])
    created = client.post(CONVERSATIONS, json={"title": "Fresh"}).json()
    view = _get(client, f"{CONVERSATIONS}/{created['id']}/view")
    assert view["conversation"]["id"] == created["id"]
    assert [entry["kind"] for entry in view["conversation"]["entries"]] == ["pi.system"]
    assert view["active_run"] == {"run": None}
    empty = {"total_results": 0, "start_index": 0, "items_per_page": 0, "resources": []}
    assert view["pending_approvals"] == empty
    assert view["expired_approvals"] == empty
    assert view["web_sources"] == []


def test_view_respects_the_page_limit(client: TestClient) -> None:
    conversation_id = _waiting_conversation(client)
    view = _get(client, f"{CONVERSATIONS}/{conversation_id}/view", limit=1)
    assert len(view["conversation"]["entries"]) == 1
    assert view["conversation"]["entries_has_previous"] is True


def test_view_of_another_accounts_conversation_is_not_found(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    conversation_id = _waiting_conversation(client)
    other = user_client_factory()
    response = other.client.get(f"{CONVERSATIONS}/{conversation_id}/view")
    assert response.status_code == 404, response.text
    assert response.json()["error"] == "agent_conversation_not_found"


def test_view_of_a_missing_conversation_is_not_found(client: TestClient) -> None:
    response = client.get(f"{CONVERSATIONS}/999999/view")
    assert response.status_code == 404, response.text


def test_view_and_detail_read_in_one_owner_session(client: TestClient, monkeypatch: Any) -> None:
    conversation_id = _waiting_conversation(client)
    database = client.app.state.db
    opened: list[int] = []
    original = database.user_session

    def counting(user_id: int, role: str) -> Any:
        opened.append(user_id)
        return original(user_id, role)

    monkeypatch.setattr(database, "user_session", counting)
    _get(client, f"{CONVERSATIONS}/{conversation_id}/view")
    assert len(opened) == 1
    opened.clear()
    _get(client, f"{CONVERSATIONS}/{conversation_id}", limit=50)
    assert len(opened) == 1
