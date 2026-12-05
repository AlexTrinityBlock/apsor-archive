"""MCP for the agent: the approved catalog and guarded tool calls.

The agent sees only enabled servers and approved tools that are not off,
with their approved definitions. A call re-checks everything at call time:
the server is enabled, the tool is approved and not off, the person allowed
it or approved this call, the arguments match the approved schema, and the
account is within its per-minute budget. When the tool list is older than its
refresh interval it is listed again first; a changed definition becomes
pending and the call is refused. No database session is held during a
network call.
"""

import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.module.mcp.domain.address_domain import LanPattern
from app.module.mcp.domain.protocol_domain import (
    CALLS_PER_MINUTE,
    TOOL_REFRESH_DEFAULT_SECONDS,
    TOOL_REFRESH_MAX_SECONDS,
    TOOL_REFRESH_MIN_SECONDS,
    McpCallRequest,
    McpCallResult,
    McpEndpoint,
    ProtocolEra,
)
from app.module.mcp.domain.tool_domain import (
    argument_errors,
    canonical_json,
    effective_permission,
    header_params,
    is_destructive,
    is_read_only,
)
from app.module.mcp.exception.domain_error import (
    McpConfirmationRequiredError,
    McpError,
    McpInvalidArgumentsError,
    McpRateLimitedError,
    McpServerDisabledError,
    McpServerNotFoundError,
    McpToolNotFoundError,
    McpToolOffError,
    McpToolPendingError,
)
from app.module.mcp.model.mcp_model import McpServerModel, McpServerToolModel
from app.module.mcp.protocol.mcp_protocol import (
    McpConnectorProtocol,
    McpLanStoreScope,
    McpServerStoreScope,
    SecretBoxProtocol,
)
from app.module.mcp.schema.mcp_agent_schema import (
    McpAgentCallResult,
    McpAgentContentPart,
    McpAgentServer,
    McpAgentTool,
)
from app.module.mcp.service.connection import decrypt_headers, endpoint_for, lan_patterns
from app.shared.time import utcnow


class McpCallRateLimiter:
    """Per-account sliding window of tool calls, shared by the process."""

    def __init__(self, limit: int = CALLS_PER_MINUTE, window_seconds: float = 60.0) -> None:
        self.limit = limit
        self.window = window_seconds
        self._calls: dict[int, deque[float]] = {}

    def acquire(self, user_id: int, *, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        calls = self._calls.setdefault(user_id, deque())
        while calls and moment - calls[0] >= self.window:
            calls.popleft()
        if len(calls) >= self.limit:
            return False
        calls.append(moment)
        return True


@dataclass(frozen=True)
class _CallPlan:
    server_id: int
    slug: str
    server_name: str
    tool: str
    url: str
    headers: dict[str, str]
    era: ProtocolEra
    version: str
    updated_at: datetime
    stale: bool
    approved_hash: str
    input_schema: dict[str, Any]


def _refresh_seconds(server: McpServerModel) -> int:
    if server.ttl_seconds is None:
        return TOOL_REFRESH_DEFAULT_SECONDS
    return max(TOOL_REFRESH_MIN_SECONDS, min(server.ttl_seconds, TOOL_REFRESH_MAX_SECONDS))


def _visible(tool: McpServerToolModel, server: McpServerModel) -> bool:
    return tool.state == "active" and _permission(tool, server) != "off"


def _permission(tool: McpServerToolModel, server: McpServerModel) -> str:
    return effective_permission(
        tool.permission,
        read_only=is_read_only(tool.annotations),
        ask_before_changes=server.ask_before_changes,
    )


class McpAgentService:
    """The account's MCP tools as the agent may use them."""

    def __init__(
        self,
        *,
        user_id: int,
        store: McpServerStoreScope,
        lan_store: McpLanStoreScope,
        connector: McpConnectorProtocol,
        secrets: SecretBoxProtocol,
        rate_limiter: McpCallRateLimiter,
    ) -> None:
        self.user_id = user_id
        self.store = store
        self.lan_store = lan_store
        self.connector = connector
        self.secrets = secrets
        self.rate_limiter = rate_limiter

    async def catalog(self) -> list[McpAgentServer]:
        """Enabled servers with their usable (approved, not off) tools."""
        async with self.store() as repo:
            servers = [server for server in await repo.list_servers() if server.enabled]
            tools = await repo.list_tools([server.id for server in servers])
            result: list[McpAgentServer] = []
            for server in servers:
                own = [tool for tool in tools if tool.server_id == server.id]
                visible = tuple(
                    McpAgentTool(
                        name=tool.name,
                        title=tool.title,
                        description=tool.description,
                        read_only=is_read_only(tool.annotations),
                        destructive=is_destructive(tool.annotations),
                        permission="allow" if _permission(tool, server) == "allow" else "ask",
                        input_schema=tool.input_schema,
                    )
                    for tool in own
                    if _visible(tool, server)
                )
                result.append(
                    McpAgentServer(
                        slug=server.slug,
                        name=server.display_name,
                        tools=visible,
                        pending_count=sum(1 for tool in own if tool.state == "pending"),
                    )
                )
            return result

    async def has_usable_tools(self) -> bool:
        return any(server.tools for server in await self.catalog())

    async def needs_confirmation(self, server_slug: str, tool_name: str) -> bool:
        """Whether a call must wait for the person's approval.

        An unknown, disabled, pending, or switched-off tool needs no approval
        card: the call itself fails with a clear tool error.
        """
        async with self.store() as repo:
            server = await repo.get_server_by_slug(server_slug)
            if server is None or not server.enabled:
                return False
            tool = await repo.get_tool(server.id, tool_name)
            if tool is None or not _visible(tool, server):
                return False
            return _permission(tool, server) == "ask"

    async def call(
        self,
        server_slug: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        approved: bool,
    ) -> McpAgentCallResult:
        plan = await self._plan(server_slug, tool_name, arguments, approved=approved)
        if not self.rate_limiter.acquire(self.user_id):
            raise McpRateLimitedError()
        patterns = await self._lan_patterns()
        endpoint = endpoint_for(
            plan.url,
            plan.headers,
            patterns,
            session_key=f"{self.user_id}:{plan.server_id}:{plan.updated_at.isoformat()}",
        )
        if plan.stale:
            await self._refresh(plan, endpoint)
        params = (header_params(plan.input_schema) or ()) if plan.era == "modern" else ()
        result = await self.connector.call_tool(
            endpoint,
            McpCallRequest(
                era=plan.era,
                protocol_version=plan.version,
                tool=plan.tool,
                arguments=arguments,
                header_params=params,
            ),
        )
        return _agent_result(plan, result)

    async def _plan(
        self,
        server_slug: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        approved: bool,
    ) -> _CallPlan:
        async with self.store() as repo:
            server = await repo.get_server_by_slug(server_slug)
            if server is None:
                raise McpServerNotFoundError(
                    f"No MCP server is called {server_slug!r}; list them with mcp_tools."
                )
            if not server.enabled:
                raise McpServerDisabledError()
            tool = await repo.get_tool(server.id, tool_name)
            if tool is None:
                raise McpToolNotFoundError(
                    f"Server {server_slug!r} has no tool {tool_name!r}; list them with mcp_tools."
                )
            if tool.state == "pending" or tool.approved_hash is None:
                raise McpToolPendingError()
            permission = _permission(tool, server)
            if permission == "off":
                raise McpToolOffError()
            if permission == "ask" and not approved:
                raise McpConfirmationRequiredError()
            errors = argument_errors(tool.input_schema, arguments)
            if errors:
                raise McpInvalidArgumentsError(
                    "The arguments do not match the tool's input schema: " + "; ".join(errors),
                    schema_json=canonical_json(tool.input_schema),
                )
            refreshed = server.tools_refreshed_at
            stale = refreshed is None or utcnow() - refreshed > timedelta(
                seconds=_refresh_seconds(server)
            )
            return _CallPlan(
                server_id=server.id,
                slug=server.slug,
                server_name=server.display_name,
                tool=tool.name,
                url=server.url,
                headers=decrypt_headers(self.secrets, server),
                era=server.protocol_era,  # type: ignore[arg-type]
                version=server.protocol_version,
                updated_at=server.updated_at,
                stale=stale,
                approved_hash=tool.approved_hash,
                input_schema=dict(tool.input_schema),
            )

    async def _refresh(self, plan: _CallPlan, endpoint: McpEndpoint) -> None:
        """List the tools again; refuse the call if this tool changed or vanished."""
        now = utcnow()
        try:
            probe = await self.connector.probe(endpoint)
        except McpError as exc:
            async with self.store() as repo:
                server = await repo.get_server(plan.server_id)
                if server is not None:
                    await repo.touch(
                        server,
                        last_tested_at=now,
                        last_test_status="error",
                        last_error_code=exc.code,
                    )
            raise
        async with self.store() as repo:
            server = await repo.get_server(plan.server_id)
            if server is None:
                raise McpServerNotFoundError()
            await repo.touch(
                server,
                tools_refreshed_at=now,
                ttl_seconds=probe.ttl_seconds,
                last_tested_at=now,
                last_test_status="ok",
                last_error_code=None,
            )
            await repo.replace_tools(server, probe.tools.tools, approve_all=False, now=now)
            tool = await repo.get_tool(plan.server_id, plan.tool)
        if tool is None:
            raise McpToolNotFoundError()
        if tool.definition_hash != plan.approved_hash:
            raise McpToolPendingError()

    async def _lan_patterns(self) -> tuple[LanPattern, ...]:
        async with self.lan_store() as lan:
            return lan_patterns([host.pattern for host in await lan.list_hosts()])


def _agent_result(plan: _CallPlan, result: McpCallResult) -> McpAgentCallResult:
    return McpAgentCallResult(
        server_slug=plan.slug,
        server_name=plan.server_name,
        tool=plan.tool,
        is_error=result.is_error,
        parts=tuple(
            McpAgentContentPart(
                kind=part.kind,
                text=part.text,
                uri=part.uri,
                name=part.name,
                mime_type=part.mime_type,
            )
            for part in result.parts
        ),
        structured_content=result.structured_content,
    )


__all__ = ["McpAgentService", "McpCallRateLimiter"]
