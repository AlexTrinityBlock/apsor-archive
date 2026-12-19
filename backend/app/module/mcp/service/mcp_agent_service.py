"""MCP for the agent: the approved catalog and guarded tool calls.

The agent sees only enabled servers and approved tools that are not off,
with their approved definitions. A call re-checks everything at call time:
the server is enabled, the tool is approved and not off, the person allowed
it or approved this call, the arguments match the approved schema, and the
account is within its per-minute budget. When the tool list is older than its
refresh interval it is listed again first; a changed definition becomes
pending and the call is refused. A listing re-lists every stale server first,
concurrently and within one short overall budget; a server that fails is
listed from its stored catalog. No database session is held during a network
call.
"""

import asyncio
import logging
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from app.module.mcp.domain.address_domain import LanPattern
from app.module.mcp.domain.protocol_domain import (
    CALLS_PER_MINUTE,
    LIST_REFRESH_TIMEOUT_SECONDS,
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
    is_destructive,
    is_read_only,
)
from app.module.mcp.exception.domain_error import (
    McpConfirmationRequiredError,
    McpError,
    McpInvalidArgumentsError,
    McpRateLimitedError,
    McpServerChangedError,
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
    McpSearchableTool,
    McpToolEmbedding,
)
from app.module.mcp.service.connection import decrypt_headers, endpoint_for, lan_patterns
from app.shared.time import utcnow

logger = logging.getLogger(__name__)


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


@dataclass(frozen=True)
class _RefreshTarget:
    """The server configuration a refresh probed; its write applies only to it."""

    server_id: int
    url: str
    headers: dict[str, str]
    updated_at: datetime


def _refresh_seconds(server: McpServerModel) -> int:
    if server.ttl_seconds is None:
        return TOOL_REFRESH_DEFAULT_SECONDS
    return max(TOOL_REFRESH_MIN_SECONDS, min(server.ttl_seconds, TOOL_REFRESH_MAX_SECONDS))


def _is_stale(server: McpServerModel) -> bool:
    refreshed = server.tools_refreshed_at
    return refreshed is None or utcnow() - refreshed > timedelta(seconds=_refresh_seconds(server))


def _cooling_down(server: McpServerModel) -> bool:
    """A listing does not ask a server again soon after a failed refresh.

    A failure or a timeout records ``last_test_status="error"``; for
    ``TOOL_REFRESH_MIN_SECONDS`` after it, listings use the stored catalog
    (with the failure note) instead of waiting on the server again.
    """
    tested = server.last_tested_at
    return (
        server.last_test_status == "error"
        and tested is not None
        and utcnow() - tested < timedelta(seconds=TOOL_REFRESH_MIN_SECONDS)
    )


def _refreshed_since(server: McpServerModel, moment: datetime | None) -> bool:
    refreshed = server.tools_refreshed_at
    return moment is not None and refreshed is not None and refreshed >= moment


def _unchanged(server: McpServerModel, target: _RefreshTarget) -> bool:
    """Whether the server is still enabled with the configuration that was probed."""
    return server.enabled and server.url == target.url and server.updated_at == target.updated_at


def _approved_current(tool: McpServerToolModel) -> bool:
    """The tool is approved at exactly its current definition."""
    return (
        tool.state == "active"
        and tool.approved_hash is not None
        and tool.approved_hash == tool.definition_hash
    )


def _visible(tool: McpServerToolModel, server: McpServerModel) -> bool:
    return _approved_current(tool) and _permission(tool, server) != "off"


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

    async def catalog(self, *, refreshed_since: datetime | None = None) -> list[McpAgentServer]:
        """Enabled servers with their usable (approved, not off) tools.

        A server whose tools were listed from it at or after
        ``refreshed_since`` is marked ``refresh="refreshed"``.
        """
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
                waiting = sorted(tool.name for tool in own if not _approved_current(tool))
                result.append(
                    McpAgentServer(
                        slug=server.slug,
                        name=server.display_name,
                        tools=visible,
                        pending_count=len(waiting),
                        server_id=server.id,
                        pending_tools=tuple(waiting),
                        refresh=(
                            "refreshed" if _refreshed_since(server, refreshed_since) else "stored"
                        ),
                    )
                )
            return result

    async def listing(
        self,
        server_slug: str | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> list[McpAgentServer]:
        """The catalog after re-listing every listed server whose list is stale.

        Stale servers are probed concurrently within ``timeout_seconds`` in
        all (``LIST_REFRESH_TIMEOUT_SECONDS`` by default); new or changed tools
        become pending as on every refresh. Each probe counts against the
        account's per-minute MCP budget. A server that fails, does not answer
        in time, is over budget, or failed within the last
        ``TOOL_REFRESH_MIN_SECONDS`` keeps its stored catalog and is marked
        ``refresh="failed"``; a failure or timeout is recorded so the next
        listings do not wait on it again. Sessions are opened only between
        the network calls.

        A server is reported ``refreshed`` when its tools were listed from it
        after this listing began, whichever listing did it. Concurrent
        listings of one stale server therefore agree: a listing that reads
        its targets only after another listing's refresh committed finds the
        server fresh, serves the same new catalog, and says so.
        """
        started = utcnow()
        due, cooling = await self._refresh_targets(server_slug)
        outcome: dict[int, Literal["refreshed", "failed"]] = dict.fromkeys(cooling, "failed")
        allowed: list[_RefreshTarget] = []
        for target in due:
            if self.rate_limiter.acquire(self.user_id):
                allowed.append(target)
            else:
                outcome[target.server_id] = "failed"
        if allowed:
            outcome.update(await self._refresh_concurrently(allowed, timeout_seconds))
        servers = await self.catalog(refreshed_since=started)
        if server_slug is not None:
            servers = [server for server in servers if server.slug == server_slug]
        return [
            replace(server, refresh="failed")
            if server.refresh != "refreshed" and outcome.get(server.server_id) == "failed"
            else server
            for server in servers
        ]

    async def _refresh_concurrently(
        self,
        targets: list[_RefreshTarget],
        timeout_seconds: float | None,
    ) -> dict[int, Literal["refreshed", "failed"]]:
        started = utcnow()
        patterns = await self._lan_patterns()
        tasks = {
            target.server_id: asyncio.create_task(self._refresh_listed(target, patterns))
            for target in targets
        }
        budget = LIST_REFRESH_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        done, late = await asyncio.wait(tasks.values(), timeout=budget)
        for task in late:
            task.cancel()
        if late:
            await asyncio.gather(*late, return_exceptions=True)
        outcome: dict[int, Literal["refreshed", "failed"]] = {}
        timed_out: list[_RefreshTarget] = []
        for target in targets:
            task = tasks[target.server_id]
            if task in done and not task.cancelled() and task.exception() is None:
                outcome[target.server_id] = "refreshed"
            elif task in done:
                outcome[target.server_id] = "failed"
            else:
                timed_out.append(target)
        if timed_out:
            outcome.update(await self._record_timeouts(timed_out, started))
        return outcome

    async def _record_timeouts(
        self,
        targets: list[_RefreshTarget],
        started: datetime,
    ) -> dict[int, Literal["refreshed", "failed"]]:
        """Re-read servers whose refresh was cancelled; record the timeout.

        A refresh that committed just before its cancellation is reported as
        refreshed. Otherwise the timeout is recorded (when the server still
        has the probed configuration) so the cooldown applies.
        """
        now = utcnow()
        outcome: dict[int, Literal["refreshed", "failed"]] = {}
        async with self.store() as repo:
            for target in targets:
                server = await repo.lock_server(target.server_id)
                refreshed = server.tools_refreshed_at if server is not None else None
                if refreshed is not None and refreshed >= started:
                    outcome[target.server_id] = "refreshed"
                    continue
                outcome[target.server_id] = "failed"
                if server is not None and _unchanged(server, target):
                    await repo.touch(
                        server,
                        last_tested_at=now,
                        last_test_status="error",
                        last_error_code="mcp_timeout",
                    )
        return outcome

    async def _refresh_targets(
        self, server_slug: str | None
    ) -> tuple[list[_RefreshTarget], list[int]]:
        """Stale servers to probe, and stale servers still cooling down after a failure."""
        async with self.store() as repo:
            servers = [
                server
                for server in await repo.list_servers()
                if server.enabled
                and (server_slug is None or server.slug == server_slug)
                and _is_stale(server)
            ]
            due = [
                _RefreshTarget(
                    server_id=server.id,
                    url=server.url,
                    headers=decrypt_headers(self.secrets, server),
                    updated_at=server.updated_at,
                )
                for server in servers
                if not _cooling_down(server)
            ]
            cooling = [server.id for server in servers if _cooling_down(server)]
            return due, cooling

    async def _refresh_listed(
        self, target: _RefreshTarget, patterns: tuple[LanPattern, ...]
    ) -> None:
        endpoint = endpoint_for(target.url, target.headers, patterns)
        try:
            await self._refresh_server(target, endpoint)
        except McpError as exc:
            logger.info("mcp listing refresh failed for server %s: %s", target.server_id, exc.code)
            raise
        except Exception:
            logger.warning("mcp listing refresh failed for server %s", target.server_id)
            raise

    async def searchable_tools(self) -> list[McpSearchableTool]:
        """The usable tools (as ``catalog()`` shows them) with their stored vectors.

        Read from the stored catalog in one short owner session; no server is
        asked, so a search never waits on the network.
        """
        async with self.store() as repo:
            servers = [server for server in await repo.list_servers() if server.enabled]
            by_id = {server.id: server for server in servers}
            tools = await repo.list_tools(list(by_id))
            return [
                McpSearchableTool(
                    server_slug=by_id[tool.server_id].slug,
                    name=tool.name,
                    title=tool.title,
                    description=tool.description,
                    permission=(
                        "allow" if _permission(tool, by_id[tool.server_id]) == "allow" else "ask"
                    ),
                    read_only=is_read_only(tool.annotations),
                    destructive=is_destructive(tool.annotations),
                    definition_hash=tool.definition_hash,
                    input_schema=tool.input_schema,
                    embedding=list(tool.embedding) if tool.embedding is not None else None,
                    embedding_model=tool.embedding_model,
                    embedding_hash=tool.embedding_hash,
                )
                for tool in tools
                if _visible(tool, by_id[tool.server_id])
            ]

    async def store_tool_embeddings(self, items: Sequence[McpToolEmbedding]) -> None:
        """Store tool search vectors in one owner session, each guarded by its hash.

        A tool whose definition changed (or that vanished) since it was read
        is skipped; its next search embeds the new definition.
        """
        if not items:
            return
        async with self.store() as repo:
            servers = {server.slug: server.id for server in await repo.list_servers()}
            for item in items:
                server_id = servers.get(item.server_slug)
                if server_id is None:
                    continue
                await repo.store_tool_embedding(
                    server_id,
                    item.name,
                    definition_hash=item.definition_hash,
                    embedding=item.embedding,
                    model=item.model,
                )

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
        endpoint = endpoint_for(plan.url, plan.headers, patterns)
        if plan.stale:
            await self._refresh(plan, endpoint)
        result = await self.connector.call_tool(
            endpoint,
            McpCallRequest(
                era=plan.era,
                protocol_version=plan.version,
                tool=plan.tool,
                arguments=arguments,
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
                    f"No MCP server is called {server_slug!r}; list the servers and their "
                    "tools first."
                )
            if not server.enabled:
                raise McpServerDisabledError()
            tool = await repo.get_tool(server.id, tool_name)
            if tool is None:
                raise McpToolNotFoundError(
                    f"Server {server_slug!r} has no tool {tool_name!r}; list its tools first."
                )
            if not _approved_current(tool) or tool.approved_hash is None:
                raise McpToolPendingError(
                    server_id=server.id, server_slug=server.slug, tool=tool.name
                )
            permission = _permission(tool, server)
            if permission == "off":
                raise McpToolOffError()
            if permission == "ask" and not approved:
                raise McpConfirmationRequiredError()
            input_schema = dict(tool.input_schema)
            plan = _CallPlan(
                server_id=server.id,
                slug=server.slug,
                server_name=server.display_name,
                tool=tool.name,
                url=server.url,
                headers=decrypt_headers(self.secrets, server),
                era=server.protocol_era,  # type: ignore[arg-type]
                version=server.protocol_version,
                updated_at=server.updated_at,
                stale=_is_stale(server),
                approved_hash=tool.approved_hash,
            )
        # Checked after the store closes, so no transaction stays open while the
        # (bounded) schema check runs.
        errors = argument_errors(input_schema, arguments)
        if errors:
            raise McpInvalidArgumentsError(
                "The arguments do not match the tool's input schema: " + "; ".join(errors),
                schema_json=canonical_json(input_schema),
            )
        return plan

    async def _refresh(self, plan: _CallPlan, endpoint: McpEndpoint) -> None:
        """List the tools again; refuse the call if this tool changed or vanished."""
        target = _RefreshTarget(
            server_id=plan.server_id,
            url=plan.url,
            headers=plan.headers,
            updated_at=plan.updated_at,
        )
        await self._refresh_server(target, endpoint)
        async with self.store() as repo:
            tool = await repo.get_tool(plan.server_id, plan.tool)
        if tool is None:
            raise McpToolNotFoundError()
        if not _approved_current(tool) or tool.definition_hash != plan.approved_hash:
            raise McpToolPendingError(
                server_id=plan.server_id, server_slug=plan.slug, tool=plan.tool
            )

    async def _refresh_server(self, target: _RefreshTarget, endpoint: McpEndpoint) -> None:
        """Probe one server and store its tool list; new or changed tools become pending.

        The write locks the server row (the per-server mutex) and applies only
        while the server is still enabled with the probed URL and settings
        (``mcp_server_changed`` otherwise). A refresh that another listing
        committed after this probe began is kept as it is.
        """
        started = utcnow()
        try:
            probe = await self.connector.probe(endpoint)
        except McpError as exc:
            async with self.store() as repo:
                server = await repo.lock_server(target.server_id)
                if server is not None and _unchanged(server, target):
                    await repo.touch(
                        server,
                        last_tested_at=utcnow(),
                        last_test_status="error",
                        last_error_code=exc.code,
                    )
            raise
        async with self.store() as repo:
            server = await repo.lock_server(target.server_id)
            if server is None:
                raise McpServerNotFoundError()
            if not _unchanged(server, target):
                raise McpServerChangedError()
            refreshed = server.tools_refreshed_at
            if refreshed is not None and refreshed >= started:
                return
            now = utcnow()
            await repo.touch(
                server,
                tools_refreshed_at=now,
                ttl_seconds=probe.ttl_seconds,
                last_tested_at=now,
                last_test_status="ok",
                last_error_code=None,
            )
            await repo.replace_tools(server, probe.tools.tools, approve_all=False, now=now)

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
        server_id=plan.server_id,
    )


__all__ = ["McpAgentService", "McpCallRateLimiter"]
