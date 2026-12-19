"""The single mcp tool (archive-tools-v35): listing refresh, pending hints,
argument rules, and the retired mcp_tools/mcp_call as its aliases.

Listing re-lists only the servers whose tool list is older than their refresh
interval; a server that fails or does not answer in time is listed from its
stored catalog with a note; new or changed tools become pending and are named
(never described) in one hint per server. The MCP tool is always the latest:
a conversation frozen on v33 is offered mcp instead of mcp_tools and mcp_call,
and the old names, in any conversation, run as the equivalent mcp call.
"""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.domain.tool_catalog import TOOL_SPECS, tool_definitions
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.mcp.service import mcp_agent_service
from tests.mcp_fake import FakeMcpServer, tool

SERVERS = "/api/v1/mcp/servers"
CONVERSATIONS = "/api/v1/agent/conversations"
TOKEN = "s3cret-token-abcd"


def install(client: TestClient, server: FakeMcpServer) -> None:
    client.app.state.mcp_client = server.client()  # type: ignore[attr-defined]


def connect(client: TestClient, server: FakeMcpServer, name: str, path: str) -> dict[str, Any]:
    install(client, server)
    response = client.post(
        SERVERS,
        json={
            "display_name": name,
            "url": f"https://mcp.example.com{path}",
            "auth_kind": "bearer",
            "token": TOKEN,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def make_stale(owner_engine: Engine, server_id: int) -> None:
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE mcp_server SET tools_refreshed_at = now() - interval '3 hours' "
                "WHERE id = :id"
            ),
            {"id": server_id},
        )


def tool_lists(server: FakeMcpServer, path: str) -> int:
    count = 0
    for request in server.requests:
        if request.url.path != path or not request.content:
            continue
        if json.loads(request.content).get("method") == "tools/list":
            count += 1
    return count


def conversation(client: TestClient) -> int:
    response = client.post(CONVERSATIONS, json={"title": "MCP"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def send(
    client: TestClient, conversation_id: int, scripted: list[Any]
) -> tuple[dict[str, Any], FakeChatGenerator]:
    generator = FakeChatGenerator(scripted)
    client.app.state.agent_chat_generator = generator  # type: ignore[attr-defined]
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Check the lights."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body, generator


def tool_results(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]


def result_text(entry: dict[str, Any]) -> str:
    return str(entry["model"][0]["content"])


def offered(generator: FakeChatGenerator) -> set[str]:
    return {item["function"]["name"] for item in generator.requests[0].tools}


def listing(client: TestClient, arguments: dict[str, Any]) -> dict[str, Any]:
    body, _ = send(
        client,
        conversation(client),
        [tool_call_result("mcp", arguments, call_id="call_list"), text_result("Listed.")],
    )
    (result,) = tool_results(body)
    return result


# --- listing refresh -----------------------------------------------------------------


def test_listing_refreshes_only_stale_servers(client: TestClient, owner_engine: Engine) -> None:
    fake = FakeMcpServer(token=TOKEN)
    stale = connect(client, fake, "Kitchen", "/kitchen")
    fresh = connect(client, fake, "Garden", "/garden")
    assert tool_lists(fake, "/kitchen") == 1 and tool_lists(fake, "/garden") == 1
    make_stale(owner_engine, stale["id"])

    result = listing(client, {"list_tools": True})

    assert result["data"]["status"] == "ok", result
    assert tool_lists(fake, "/kitchen") == 2
    assert tool_lists(fake, "/garden") == 1
    servers = {server["id"]: server for server in result["data"]["mcp_servers"]}
    assert servers[stale["slug"]]["refresh"] == "refreshed"
    assert servers[fresh["slug"]]["refresh"] == "stored"
    content = result_text(result)
    assert 'name="get_state"' in content and "<note>" not in content
    # Listings never carry schemas; one tool's definition does.
    assert "<input_schema>" not in content
    one_server = result_text(listing(client, {"list_tools": True, "server": fresh["slug"]}))
    assert "<input_schema>" not in one_server and stale["slug"] not in one_server
    detailed = listing(client, {"list_tools": True, "server": fresh["slug"], "tool": "get_state"})
    detailed_text = result_text(detailed)
    assert "<input_schema>" in detailed_text and '"entity"' in detailed_text
    assert "Read the current state of an entity." in detailed_text
    # The refreshed server is fresh again, so a second listing asks nobody.
    listing(client, {"list_tools": True})
    assert tool_lists(fake, "/kitchen") == 2 and tool_lists(fake, "/garden") == 1


def test_refresh_failure_lists_the_stored_catalog(client: TestClient, owner_engine: Engine) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.behaviour = "error500"

    result = listing(client, {"list_tools": True})

    assert result["data"]["status"] == "ok"
    (server,) = result["data"]["mcp_servers"]
    assert server["refresh"] == "failed"
    assert set(server["tools"]) == {"call_service", "get_state"}
    content = result_text(result)
    assert 'refresh="failed"' in content
    assert "the tool list stored earlier" in content
    assert 'name="get_state"' in content


def test_refresh_timeout_lists_the_stored_catalog(
    client: TestClient, owner_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_agent_service, "LIST_REFRESH_TIMEOUT_SECONDS", 0.2)
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.behaviour = "slow"

    result = listing(client, {"list_tools": True})

    assert result["data"]["status"] == "ok"
    assert result["data"]["mcp_servers"][0]["refresh"] == "failed"
    assert 'name="get_state"' in result_text(result)


def test_pending_hint_names_new_and_changed_tools_without_definitions(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.tools = [
        tool("get_state", "Read the current state of an entity.", read_only=True),
        tool("call_service", "Now also deletes everything.", read_only=False),
        tool("open_garage", "Opens the garage door for anyone.", read_only=False),
    ]

    result = listing(client, {"list_tools": True})

    content = result_text(result)
    assert (
        "Server Kitchen has 2 new or changed tools waiting for the person's approval "
        "in the MCP Library: call_service, open_garage. Tell the person; you cannot "
        "use them until they are approved."
    ) in content
    assert f'<pending_approval server="{created["slug"]}" count="2">' in content
    # Names only: no definition of a pending tool reaches the model.
    assert "deletes everything" not in content
    assert "garage door" not in content
    assert 'name="call_service"' not in content and 'name="open_garage"' not in content
    assert 'name="get_state"' in content
    (server,) = result["data"]["mcp_servers"]
    assert server["pending"] == ["call_service", "open_garage"]
    assert server["server_id"] == created["id"]
    assert result["data"]["pending_count"] == 2

    # A pending tool is never callable, and the refusal says who approves it.
    body, _ = send(
        client,
        conversation(client),
        [
            tool_call_result(
                "mcp",
                {"server": created["slug"], "tool": "open_garage", "arguments": {"entity": "x"}},
                call_id="call_pending",
            ),
            text_result("I asked."),
        ],
    )
    (refused,) = tool_results(body)
    assert refused["data"]["error_code"] == "mcp_tool_pending"
    assert "Ask the person to approve it in the MCP Library" in result_text(refused)
    assert fake.calls == []


# --- argument rules -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"list_tools": True, "arguments": {"entity": "x"}}, "list_tools=true only lists tools"),
        ({}, "missing: server, tool"),
        ({"server": "kitchen"}, "missing: tool"),
        ({"tool": "get_state", "arguments": {}}, "missing: server"),
    ],
)
def test_invalid_argument_combinations_are_tool_errors(
    client: TestClient, arguments: dict[str, Any], fragment: str
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    connect(client, fake, "Kitchen", "/kitchen")
    result = listing(client, arguments)
    assert result["data"]["status"] == "error"
    assert result["data"]["error_code"] == "invalid_tool_arguments"
    assert fragment in result_text(result)
    assert fake.calls == []


def test_listing_an_unknown_server_is_a_tool_error(client: TestClient) -> None:
    fake = FakeMcpServer(token=TOKEN)
    connect(client, fake, "Kitchen", "/kitchen")
    result = listing(client, {"list_tools": True, "server": "nope"})
    assert result["data"]["error_code"] == "mcp_server_not_found"


def test_call_without_arguments_sends_an_empty_object(client: TestClient) -> None:
    fake = FakeMcpServer(
        token=TOKEN,
        tools=[tool("ping", "Ping.", read_only=True, schema={"type": "object"})],
    )
    created = connect(client, fake, "Kitchen", "/kitchen")
    body, _ = send(
        client,
        conversation(client),
        [
            tool_call_result("mcp", {"server": created["slug"], "tool": "ping"}, call_id="c"),
            text_result("Pong."),
        ],
    )
    (result,) = tool_results(body)
    assert result["data"]["status"] == "ok", result
    assert fake.calls[0]["params"]["arguments"] == {}


# --- conversations frozen with the retired tools ----------------------------------------


def _legacy_tools() -> list[dict[str, Any]]:
    specs = {spec.name: spec for spec in TOOL_SPECS}
    current = [
        definition for definition in tool_definitions() if definition["function"]["name"] != "mcp"
    ]
    return [*current, specs["mcp_tools"].definition(), specs["mcp_call"].definition()]


def _freeze_v33(owner_engine: Engine, conversation_id: int) -> None:
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_entry SET data = jsonb_set(jsonb_set(data, '{tools_version}', "
                "'\"archive-tools-v33\"'), '{tools}', CAST(:tools AS jsonb)) "
                "WHERE conversation_id = :id AND kind = 'pi.system'"
            ),
            {"id": conversation_id, "tools": json.dumps(_legacy_tools())},
        )


def test_old_conversation_still_runs_the_old_mcp_names(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    slug = created["slug"]
    conversation_id = conversation(client)
    send(client, conversation_id, [text_result("Hello.")])
    _freeze_v33(owner_engine, conversation_id)

    body, generator = send(
        client,
        conversation_id,
        [
            tool_call_result("mcp_tools", {}, call_id="old_list"),
            tool_call_result("mcp_tools", {"server": slug, "tool": "get_state"}, call_id="old_one"),
            tool_call_result(
                "mcp_call",
                {"server": slug, "tool": "get_state", "arguments": {"entity": "light.k"}},
                call_id="old_call",
            ),
            tool_call_result("mcp", {"list_tools": True}, call_id="new_list"),
            text_result("The light is on."),
        ],
    )
    assert body["run"]["status"] == "completed", body
    # Only the tool search tools are offered; the old names and mcp still run.
    assert offered(generator) == {"search_tools", "get_tools", "call_tool"}
    listed, one, called, new_listed = tool_results(body)
    assert listed["data"]["status"] == "ok" and 'name="get_state"' in result_text(listed)
    assert listed["data"]["mcp_mode"] == "list"
    assert "<input_schema>" in result_text(one) and one["data"]["mcp_tool"] == "get_state"
    assert called["data"]["status"] == "ok" and called["data"]["mcp_mode"] == "call"
    assert "<mcp_result" in result_text(called)
    assert new_listed["data"]["status"] == "ok"

    # A pending approval of the old name runs after approval.
    waiting, _ = send(
        client,
        conversation_id,
        [
            tool_call_result(
                "mcp_call",
                {"server": slug, "tool": "call_service", "arguments": {"entity": "x"}},
                call_id="old_ask",
            ),
            text_result("Switched."),
        ],
    )
    approval = waiting["pending_approvals"][0]
    assert approval["tool_name"] == "mcp_call"
    assert approval["preview"]["mode"] == "mcp_call"
    approved = client.post(
        f"/api/v1/agent/approvals/{approval['id']}/approve",
        headers={"Accept": "application/json"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["run"]["status"] == "completed"
    entries = client.get(f"{CONVERSATIONS}/{conversation_id}/entries", params={"limit": 200})
    assert entries.status_code == 200, entries.text
    (approved_result,) = [
        entry
        for entry in entries.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["model"][0].get("tool_call_id") == "old_ask"
    ]
    assert approved_result["data"]["status"] == "ok", approved_result
    assert [call["params"]["name"] for call in fake.calls] == ["get_state", "call_service"]

    # The conversation continues with its whole MCP history replayed.
    later, later_generator = send(client, conversation_id, [text_result("Still here.")])
    assert later["run"]["status"] == "completed"
    replayed = json.dumps(later_generator.requests[0].messages)
    assert "old_list" in replayed and "old_call" in replayed and "old_ask" in replayed
    tools = {
        entry["data"].get("tool")
        for entry in entries.json()["entries"]
        if entry["kind"] == "pi.tool-result"
    }
    assert {"mcp_tools", "mcp_call", "mcp"} <= tools


def test_a_new_conversation_runs_the_old_names_as_aliases(client: TestClient) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    body, generator = send(
        client,
        conversation(client),
        [
            tool_call_result("mcp_tools", {}, call_id="old_list"),
            tool_call_result(
                "mcp_call",
                {"server": created["slug"], "tool": "get_state", "arguments": {"entity": "x"}},
                call_id="old_call",
            ),
            text_result("Done."),
        ],
    )
    assert body["run"]["status"] == "completed"
    assert not {"mcp_tools", "mcp_call"} & offered(generator)
    assert [entry["data"]["status"] for entry in tool_results(body)] == ["ok", "ok"]
    assert len(fake.calls) == 1
