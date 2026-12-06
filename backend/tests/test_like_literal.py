"""LIKE wildcards in a user's query match literally everywhere a substring is searched.

Every substring search uses SQLAlchemy's documented ``icontains(...,
autoescape=True)``, which escapes ``%``, ``_``, and the escape character itself
and renders ``ILIKE ... ESCAPE '/'`` on PostgreSQL.
"""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import column
from sqlalchemy.dialects import postgresql

from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import UserClient
from tests.helpers import create_text


def test_icontains_autoescape_renders_an_escaped_ilike() -> None:
    compiled = (
        column("name")
        .icontains("5%_/x", autoescape=True)
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert str(compiled) == "name ILIKE '%%' || '5/%%/_//x' || '%%' ESCAPE '/'"


def _fuzzy(client: TestClient, query: str) -> list[str]:
    response = client.get("/api/v1/paths", params={"path": "/", "fuzzy_search": query})
    assert response.status_code == 200, response.text
    return [item["raw_file_path"] for item in response.json()["files"]]


def test_fuzzy_path_search_treats_percent_and_underscore_literally(client: TestClient) -> None:
    create_text(client, "/likes/100%_done.txt", "First file.")
    create_text(client, "/likes/1000 done.txt", "Second file.")
    create_text(client, "/likes/100x-done.txt", "Third file.")

    assert _fuzzy(client, "%_") == ["/likes/100%_done.txt"]
    assert _fuzzy(client, "0%") == ["/likes/100%_done.txt"]
    assert "/likes/1000 done.txt" not in _fuzzy(client, "0%")


def test_user_search_treats_underscore_literally(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice", display_name="Alice")
    user_client_factory("ann_lee", display_name="Ann")
    user_client_factory("annxlee", display_name="Annx")

    found = alice.client.get("/api/v1/users/search", params={"q": "n_l"})
    assert found.status_code == 200, found.text
    assert [entry["username"] for entry in found.json()["accounts"]] == ["ann_lee"]
    percent = alice.client.get("/api/v1/users/search", params={"q": "n%e"})
    assert percent.json()["accounts"] == []


def _read_file_grep(client: TestClient, file_id: int, grep: str) -> dict[str, Any]:
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result("read_file", {"file_id": file_id, "grep": grep}, call_id="call_g"),
            text_result("ok"),
        ]
    )
    created = client.post("/api/v1/agent/conversations", json={"title": "Grep"})
    assert created.status_code == 201, created.text
    turn = client.post(
        f"/api/v1/agent/conversations/{created.json()['id']}/messages",
        json={"content": "Find it."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    result = next(
        entry
        for entry in turn.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "read_file"
    )
    data: dict[str, Any] = result["data"]
    return data


def test_read_file_grep_treats_percent_and_underscore_literally(client: TestClient) -> None:
    created = create_text(client, "/likes/sale.txt", "The discount was 50 percent off.")
    file_id = int(created["id"])

    assert _read_file_grep(client, file_id, "50%")["matches"] == []
    assert _read_file_grep(client, file_id, '"5_ percent"')["matches"] == []
    hit = _read_file_grep(client, file_id, "50 percent")
    assert len(hit["matches"]) == 1
