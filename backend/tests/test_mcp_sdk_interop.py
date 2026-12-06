"""The MCP client against the official SDK's own server, in process.

The fake server in ``mcp_fake`` is hand-written, so these tests keep it
honest: the SDK's ``MCPServer`` Streamable HTTP app runs behind
``httpx2.ASGITransport`` as the inner transport, with the resolver, the
address check, and the guarded transport still in the path. Nothing opens a
socket.
"""

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

import httpx2
import pytest
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from app.infrastructure.mcp.http_client import McpHttpClient
from app.module.mcp.domain.protocol_domain import McpCallRequest, McpEndpoint

URL = "https://mcp.example.com/mcp"
PUBLIC_IP = ipaddress.ip_address("93.184.216.34")


def _server() -> MCPServer:
    server = MCPServer("interop", instructions="Use the tools.")

    @server.tool()
    def get_state(entity: str) -> str:
        """Read the state of an entity."""
        return f"state of {entity}: on"

    @server.tool()
    def check_stock(
        title: str,
        region: Annotated[str, Field(json_schema_extra={"x-mcp-header": "Region"})],
    ) -> str:
        """Count copies in one region."""
        return f"{title}: 3 in {region}"

    return server


def _run(test: Callable[[McpHttpClient, list[httpx2.Request]], Awaitable[Any]]) -> Any:
    server = _server()
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(allowed_hosts=["mcp.example.com"])
    )
    seen: list[httpx2.Request] = []

    class Recording(httpx2.ASGITransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return await super().handle_async_request(request)

    resolved: list[tuple[str, int]] = []
    pinned: list[tuple[str, object]] = []

    def factory(host: str, address: object, _ctx: object) -> httpx2.AsyncBaseTransport:
        pinned.append((host, address))
        return Recording(app=app)

    async def resolver(host: str, port: int) -> tuple[Any, ...]:
        resolved.append((host, port))
        return (PUBLIC_IP,)

    client = McpHttpClient(resolver=resolver, transport_factory=factory)

    async def main() -> Any:
        async with server.session_manager.run():
            return await test(client, seen)

    result = asyncio.run(main())
    # Each test runs one operation: it resolved the name once through the
    # guard and pinned the transport to the vetted address.
    assert resolved == [("mcp.example.com", 443)]
    assert pinned == [("mcp.example.com", PUBLIC_IP)]
    return result


def test_probe_negotiates_the_modern_era_with_the_sdk_server() -> None:
    async def test(client: McpHttpClient, seen: list[httpx2.Request]) -> Any:
        return await client.probe(McpEndpoint(url=URL))

    result = _run(test)
    assert result.discovery.era == "modern"
    assert result.discovery.protocol_version == "2026-07-28"
    assert result.discovery.server_info.get("name") == "interop"
    assert result.discovery.instructions == "Use the tools."
    assert {tool.name for tool in result.tools.tools} == {"get_state", "check_stock"}


@pytest.mark.parametrize(("era", "version"), [("modern", "2026-07-28"), ("legacy", "2025-11-25")])
def test_calls_work_in_both_eras(era: str, version: str) -> None:
    async def test(client: McpHttpClient, seen: list[httpx2.Request]) -> Any:
        return await client.call_tool(
            McpEndpoint(url=URL),
            McpCallRequest(
                era=era,  # type: ignore[arg-type]
                protocol_version=version,
                tool="get_state",
                arguments={"entity": "light.kitchen"},
            ),
        )

    result = _run(test)
    assert result.is_error is False
    assert result.parts[0].text == "state of light.kitchen: on"


def test_header_parameters_are_mirrored_for_the_sdk_server() -> None:
    async def test(client: McpHttpClient, seen: list[httpx2.Request]) -> Any:
        result = await client.call_tool(
            McpEndpoint(url=URL),
            McpCallRequest(
                era="modern",
                protocol_version="2026-07-28",
                tool="check_stock",
                arguments={"title": "Dune", "region": "north"},
            ),
        )
        return result, seen

    result, seen = _run(test)
    assert result.parts[0].text == "Dune: 3 in north"
    calls = [request for request in seen if request.headers.get("mcp-method") == "tools/call"]
    assert [request.headers.get("mcp-param-region") for request in calls] == ["north"]
    # Everything went to the saved URL; the GET listen stream never left the client.
    assert all(str(request.url) == URL for request in seen)
    assert all(request.method != "GET" for request in seen)
