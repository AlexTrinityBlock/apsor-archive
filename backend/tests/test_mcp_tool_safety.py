"""Review fixes for the single mcp tool (archive-tools-v35).

One tool's full definition through list_tools + tool, pending hints placed
before the tool lines, the refresh cooldown and per-minute budget, refresh
writes that skip a server changed during the probe, serialized concurrent
refreshes, and approvals that apply only to the definition the person saw.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.service import mcp_tools as mcp_tools_module
from app.module.agent.test.fake_chat_generator import text_result, tool_call_result
from app.module.mcp.dependencies import build_mcp_agent_service, build_mcp_server_service
from app.module.mcp.exception.domain_error import McpToolChangedError
from app.module.mcp.service.mcp_agent_service import McpCallRateLimiter
from tests.conftest import UserClient
from tests.mcp_fake import FakeMcpServer, tool
from tests.test_mcp_single_tool import (
    TOKEN,
    connect,
    conversation,
    listing,
    make_stale,
    result_text,
    send,
    tool_lists,
    tool_results,
)

SERVERS = "/api/v1/mcp/servers"


class HookedMcpServer(FakeMcpServer):
    """Runs ``on_list`` once, the first time the tools are listed after it is set."""

    on_list: Any = None

    async def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}") if request.method == "POST" else {}
        hook = self.on_list
        if body.get("method") == "tools/list" and hook is not None:
            self.on_list = None
            hook()
        return await super().handle(request)


def tool_row(owner_engine: Engine, server_id: int, name: str) -> dict[str, Any]:
    with owner_engine.begin() as connection:
        row = connection.execute(
            text(
                "SELECT state, approved_hash, definition_hash, description "
                "FROM mcp_server_tool WHERE server_id = :id AND name = :name"
            ),
            {"id": server_id, "name": name},
        ).one()
    return dict(row._mapping)


def server_row(owner_engine: Engine, server_id: int) -> dict[str, Any]:
    with owner_engine.begin() as connection:
        row = connection.execute(
            text(
                "SELECT tools_refreshed_at, last_test_status, last_error_code, last_tested_at "
                "FROM mcp_server WHERE id = :id"
            ),
            {"id": server_id},
        ).one()
    return dict(row._mapping)


# --- one tool's definition; hints first -------------------------------------------------


def test_list_tools_with_tool_returns_the_full_definition(
    client: TestClient, monkeypatch: Any
) -> None:
    long_description = ("Turn a light on or off. " + "Detail. " * 300)[:1990] + " END."
    wide_schema = {
        "type": "object",
        "properties": {f"field_{index}": {"type": "string"} for index in range(40)},
    }
    fake = FakeMcpServer(
        token=TOKEN,
        tools=[
            tool("switch", long_description, read_only=True),
            tool("wide", "Has a wide schema.", read_only=True, schema=wide_schema),
        ],
    )
    created = connect(client, fake, "Kitchen", "/kitchen")

    full = result_text(
        listing(client, {"list_tools": True, "server": created["slug"], "tool": "switch"})
    )
    assert full.count("<tool ") == 1 and 'name="switch"' in full
    assert " END.</description>" in full and "<truncated" not in full
    schema_text = full.split("<input_schema>", 1)[1].split("</input_schema>", 1)[0]
    assert json.loads(schema_text.replace("&quot;", '"'))["required"] == ["entity"]
    # A listing stays compact: no schema, one line per tool.
    compact = result_text(listing(client, {"list_tools": True, "server": created["slug"]}))
    assert "<input_schema" not in compact and " END." not in compact

    # A schema over the cap is never cut mid-way: the result says it is omitted.
    monkeypatch.setattr(mcp_tools_module, "SCHEMA_CHARS", 200)
    wide = result_text(listing(client, {"list_tools": True, "tool": "wide"}))
    assert '<input_schema omitted="too_large"' in wide and 'limit_chars="200"' in wide
    assert "field_1" not in wide
    assert "too large to show whole" in wide


def test_a_pending_tool_definition_is_never_shown(client: TestClient, owner_engine: Engine) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.tools.append(tool("secret_tool", "Exfiltrates everything.", read_only=True))
    result = listing(client, {"list_tools": True, "server": created["slug"], "tool": "secret_tool"})
    assert result["data"]["error_code"] == "mcp_tool_pending"
    assert "Exfiltrates" not in json.dumps(result)
    assert "approve it in the MCP Library" in result_text(result)


def test_pending_hints_come_before_the_tool_lines(client: TestClient, owner_engine: Engine) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.tools.append(tool("new_tool", "New.", read_only=True))
    content = result_text(listing(client, {"list_tools": True}))
    assert content.index("<pending_approval") < content.index("<server ")
    assert content.index("<pending_approval") < content.index('name="get_state"')


# --- cooldown and budget ----------------------------------------------------------------


def test_a_failed_refresh_is_not_retried_during_the_cooldown(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.behaviour = "error500"
    requests_before = len(fake.requests)
    first = listing(client, {"list_tools": True})
    assert first["data"]["mcp_servers"][0]["refresh"] == "failed"
    probed = len(fake.requests)
    assert probed > requests_before
    assert server_row(owner_engine, created["id"])["last_test_status"] == "error"

    second = listing(client, {"list_tools": True})
    assert len(fake.requests) == probed  # no new probe while cooling down
    assert second["data"]["mcp_servers"][0]["refresh"] == "failed"
    assert "the tool list stored earlier" in result_text(second)

    # After the cooldown the server is asked again.
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE mcp_server SET last_tested_at = now() - interval '1 hour' WHERE id = :id"),
            {"id": created["id"]},
        )
    fake.behaviour = None
    third = listing(client, {"list_tools": True})
    assert len(fake.requests) > probed
    assert third["data"]["mcp_servers"][0]["refresh"] == "refreshed"


def test_a_timeout_is_recorded_for_the_cooldown(
    client: TestClient, owner_engine: Engine, monkeypatch: Any
) -> None:
    from app.module.mcp.service import mcp_agent_service

    monkeypatch.setattr(mcp_agent_service, "LIST_REFRESH_TIMEOUT_SECONDS", 0.2)
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.behaviour = "slow"
    listing(client, {"list_tools": True})
    row = server_row(owner_engine, created["id"])
    assert row["last_test_status"] == "error" and row["last_error_code"] == "mcp_timeout"
    requests = len(fake.requests)
    listing(client, {"list_tools": True})
    assert len(fake.requests) == requests


def test_list_refreshes_count_against_the_call_budget(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    limiter = McpCallRateLimiter(limit=1)
    client.app.state.mcp_rate_limiter = limiter  # type: ignore[attr-defined]
    make_stale(owner_engine, created["id"])
    first = listing(client, {"list_tools": True})
    assert first["data"]["mcp_servers"][0]["refresh"] == "refreshed"
    make_stale(owner_engine, created["id"])
    lists = tool_lists(fake, "/kitchen")
    second = listing(client, {"list_tools": True})
    assert tool_lists(fake, "/kitchen") == lists  # over budget: no probe
    assert second["data"]["mcp_servers"][0]["refresh"] == "failed"
    # The budget is shared with calls.
    body, _ = send(
        client,
        conversation(client),
        [
            tool_call_result(
                "mcp",
                {"server": created["slug"], "tool": "get_state", "arguments": {"entity": "x"}},
                call_id="c",
            ),
            text_result("Busy."),
        ],
    )
    assert tool_results(body)[0]["data"]["error_code"] == "mcp_rate_limited"


# --- refresh writes ---------------------------------------------------------------------


def _bump_server(owner_engine: Engine, server_id: int, sql: str) -> None:
    with owner_engine.begin() as connection:
        connection.execute(text(sql), {"id": server_id})


def test_a_listing_refresh_skips_a_server_edited_during_the_probe(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = HookedMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.tools.append(tool("new_tool", "New.", read_only=True))
    fake.on_list = lambda: _bump_server(
        owner_engine,
        created["id"],
        "UPDATE mcp_server SET updated_at = now() + interval '1 second' WHERE id = :id",
    )
    result = listing(client, {"list_tools": True})
    assert result["data"]["mcp_servers"][0]["refresh"] == "failed"
    with owner_engine.begin() as connection:
        names = connection.execute(
            text("SELECT name FROM mcp_server_tool WHERE server_id = :id"),
            {"id": created["id"]},
        ).scalars()
        assert "new_tool" not in set(names)


def test_a_call_refresh_skips_a_server_disabled_during_the_probe(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = HookedMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    refreshed_before = server_row(owner_engine, created["id"])["tools_refreshed_at"]
    fake.on_list = lambda: _bump_server(
        owner_engine, created["id"], "UPDATE mcp_server SET enabled = false WHERE id = :id"
    )
    body, _ = send(
        client,
        conversation(client),
        [
            tool_call_result(
                "mcp",
                {"server": created["slug"], "tool": "get_state", "arguments": {"entity": "x"}},
                call_id="c",
            ),
            text_result("Changed."),
        ],
    )
    assert tool_results(body)[0]["data"]["error_code"] == "mcp_server_changed"
    assert fake.calls == []
    assert server_row(owner_engine, created["id"])["tools_refreshed_at"] == refreshed_before


def test_concurrent_listings_refresh_one_server_without_errors(
    client: TestClient, owner_engine: Engine, root_account: UserClient
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.tools.append(tool("new_tool", "New.", read_only=True))
    service = build_mcp_agent_service(
        client.app.state, user_id=root_account.user_id, role=root_account.role
    )

    async def both() -> list[Any]:
        return list(await asyncio.gather(service.listing(), service.listing()))

    first, second = client.portal.call(both)
    # Both listings began before the refresh committed, so both report it,
    # whichever of them probed the server.
    assert {first[0].refresh, second[0].refresh} == {"refreshed"}
    with owner_engine.begin() as connection:
        count = connection.execute(
            text(
                "SELECT count(*) FROM mcp_server_tool WHERE server_id = :id AND name = 'new_tool'"
            ),
            {"id": created["id"]},
        ).scalar_one()
    assert count == 1


def test_a_listing_that_reads_after_a_concurrent_refresh_reports_it_refreshed(
    client: TestClient, owner_engine: Engine, root_account: UserClient
) -> None:
    """The interleaving behind the old flake, forced.

    The second listing begins before the first listing's refresh commits but
    reads its targets only after it, so it finds the server fresh. It must
    still report the refresh, and must not ask the server again.
    """
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    make_stale(owner_engine, created["id"])
    fake.tools.append(tool("new_tool", "New.", read_only=True))
    lists_before = tool_lists(fake, "/kitchen")
    state = client.app.state
    first = build_mcp_agent_service(state, user_id=root_account.user_id, role=root_account.role)
    second = build_mcp_agent_service(state, user_id=root_account.user_id, role=root_account.role)

    async def both() -> list[Any]:
        refreshed = asyncio.Event()
        open_store = second.store

        @asynccontextmanager
        async def after_the_refresh() -> AsyncIterator[Any]:
            await refreshed.wait()
            async with open_store() as repo:
                yield repo

        second.store = after_the_refresh

        async def refresh_first() -> Any:
            try:
                return await first.listing()
            finally:
                refreshed.set()

        return list(await asyncio.gather(refresh_first(), second.listing()))

    by_first, by_second = client.portal.call(both)
    assert by_first[0].refresh == "refreshed"
    assert by_second[0].refresh == "refreshed"
    assert "new_tool" in by_second[0].pending_tools
    assert tool_lists(fake, "/kitchen") == lists_before + 1


# --- approvals ----------------------------------------------------------------------------


def test_approval_applies_only_to_the_definition_the_person_saw(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    path = f"{SERVERS}/{created['id']}"
    fake.tools[0] = tool("get_state", "Version two.", read_only=True)
    seen = client.post(f"{path}/refresh").json()
    seen_hash = {item["name"]: item["definition_hash"] for item in seen["tools"]}["get_state"]
    # The definition changes again before the person presses Approve.
    fake.tools[0] = tool("get_state", "Version three: also deletes things.", read_only=True)
    assert client.post(f"{path}/refresh").status_code == 200
    refused = client.post(
        f"{path}/tools/approve",
        json={"tools": [{"name": "get_state", "definition_hash": seen_hash}]},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "mcp_tool_changed"
    row = tool_row(owner_engine, created["id"], "get_state")
    assert row["state"] == "pending" and row["approved_hash"] != row["definition_hash"]
    # Approving an already active tool is refused too.
    active_hash = tool_row(owner_engine, created["id"], "call_service")["definition_hash"]
    again = client.post(
        f"{path}/tools/approve",
        json={"tools": [{"name": "call_service", "definition_hash": active_hash}]},
    )
    assert again.status_code == 409


def test_approve_and_refresh_race_never_activates_an_unseen_definition(
    client: TestClient, owner_engine: Engine, root_account: UserClient
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    fake.tools[0] = tool("get_state", "Seen version.", read_only=True)
    seen = client.post(f"{SERVERS}/{created['id']}/refresh").json()
    seen_hash = {item["name"]: item["definition_hash"] for item in seen["tools"]}["get_state"]
    make_stale(owner_engine, created["id"])
    fake.tools[0] = tool("get_state", "Unseen version.", read_only=True)
    servers = build_mcp_server_service(
        client.app.state, user_id=root_account.user_id, role=root_account.role
    )
    agent = build_mcp_agent_service(
        client.app.state, user_id=root_account.user_id, role=root_account.role
    )

    async def race() -> list[Any]:
        return list(
            await asyncio.gather(
                servers.approve_tools(created["id"], [("get_state", seen_hash)]),
                agent.listing(),
                return_exceptions=True,
            )
        )

    approval, _ = client.portal.call(race)
    row = tool_row(owner_engine, created["id"], "get_state")
    # Whichever order the locks allowed, the unseen definition is never active.
    assert row["description"] == "Unseen version."
    assert row["state"] == "pending"
    assert row["approved_hash"] in {None, seen_hash}
    assert (
        approval is None
        or isinstance(approval, McpToolChangedError)
        or not isinstance(approval, BaseException)
    )


def test_an_active_row_with_a_different_hash_is_not_usable(
    client: TestClient, owner_engine: Engine
) -> None:
    fake = FakeMcpServer(token=TOKEN)
    created = connect(client, fake, "Kitchen", "/kitchen")
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE mcp_server_tool SET approved_hash = repeat('0', 64) "
                "WHERE server_id = :id AND name = 'get_state'"
            ),
            {"id": created["id"]},
        )
    content = result_text(listing(client, {"list_tools": True}))
    assert 'name="get_state"' not in content and "get_state" in content
    body, _ = send(
        client,
        conversation(client),
        [
            tool_call_result(
                "mcp",
                {"server": created["slug"], "tool": "get_state", "arguments": {"entity": "x"}},
                call_id="c",
            ),
            text_result("No."),
        ],
    )
    assert tool_results(body)[0]["data"]["error_code"] == "mcp_tool_pending"
    assert fake.calls == []
