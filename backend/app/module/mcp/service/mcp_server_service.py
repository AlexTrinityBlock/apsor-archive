"""The MCP Library: one account's remote MCP servers.

A server is only stored after the backend itself reached it, finished the
MCP handshake, and listed its tools: the create and update routes re-run the
test server-side and never trust a client-side "tested" flag. Network calls
happen between short owner-scoped transactions, never inside one.
"""

from collections.abc import Sequence
from datetime import datetime
from urllib.parse import urlsplit

from app.module.mcp.domain.address_domain import LanPattern
from app.module.mcp.domain.config_domain import (
    display_url,
    entry_payload,
    parse_config,
    slugify,
    unique_slug,
)
from app.module.mcp.domain.protocol_domain import (
    MAX_SERVERS_PER_ACCOUNT,
    McpProbeResult,
)
from app.module.mcp.domain.tool_domain import (
    allow_permitted,
    effective_permission,
    is_destructive,
    is_read_only,
)
from app.module.mcp.exception.domain_error import (
    McpError,
    McpPermissionInvalidError,
    McpServerNotFoundError,
    McpToolChangedError,
    McpToolNotFoundError,
    McpTooManyServersError,
)
from app.module.mcp.model.mcp_model import McpServerModel, McpServerToolModel
from app.module.mcp.protocol.mcp_protocol import (
    McpConnectorProtocol,
    McpLanStoreScope,
    McpServerStoreScope,
    SecretBoxProtocol,
)
from app.module.mcp.schema.mcp_schema import (
    McpConfigParseSchema,
    McpConnectionInputSchema,
    McpParsedEntrySchema,
    McpServerDetailSchema,
    McpServerPatchSchema,
    McpServerSchema,
    McpTestRequestSchema,
    McpTestResultSchema,
    McpTestToolSchema,
    McpToolSchema,
)
from app.module.mcp.service.connection import (
    ResolvedConnection,
    decrypt_headers,
    encrypt_headers,
    endpoint_for,
    lan_patterns,
    resolve_connection,
)
from app.shared.time import utcnow

_TEST_TOOL_DESCRIPTION_CHARS = 300


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    return parts.scheme.lower(), (parts.hostname or "").lower(), parts.port


class McpServerService:
    """CRUD, connection tests, and tool approval for one account."""

    def __init__(
        self,
        *,
        user_id: int,
        store: McpServerStoreScope,
        lan_store: McpLanStoreScope,
        connector: McpConnectorProtocol,
        secrets: SecretBoxProtocol,
    ) -> None:
        self.user_id = user_id
        self.store = store
        self.lan_store = lan_store
        self.connector = connector
        self.secrets = secrets

    # -- reads -----------------------------------------------------------------

    async def list_servers(self) -> list[McpServerSchema]:
        async with self.store() as repo:
            servers = await repo.list_servers()
            tools = await repo.list_tools([server.id for server in servers])
            return [_server_schema(server, _tools_of(tools, server.id)) for server in servers]

    async def get_server(self, server_id: int) -> McpServerDetailSchema:
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            tools = await repo.list_tools([server.id])
            return _detail_schema(server, tools)

    @staticmethod
    def parse_config(config_json: str) -> McpConfigParseSchema:
        parsed = parse_config(config_json)
        return McpConfigParseSchema(
            entries=[
                McpParsedEntrySchema.model_validate(entry_payload(entry))
                for entry in parsed.entries
            ]
        )

    # -- connection tests ------------------------------------------------------

    async def test_connection(self, payload: McpTestRequestSchema) -> McpTestResultSchema:
        """Test without saving. Every failure is a result, never an HTTP error."""
        resolved: ResolvedConnection | None = None
        try:
            stored_headers, stored_name, stored_url = await self._stored(payload.server_id)
            resolved = self._resolve(payload, stored_headers, stored_name, stored_url)
            probe = await self._probe(resolved)
        except McpError as exc:
            return McpTestResultSchema(
                ok=False,
                error_code=exc.code,
                http_status=exc.http_status,
                detail=str(exc),
                display_name=resolved.display_name if resolved else None,
                display_url=display_url(resolved.url) if resolved else None,
            )
        return _test_result(resolved, probe)

    async def create_server(self, payload: McpConnectionInputSchema) -> McpServerDetailSchema:
        async with self.store() as repo:
            if await repo.count_servers() >= MAX_SERVERS_PER_ACCOUNT:
                raise McpTooManyServersError()
        resolved = resolve_connection(payload)
        probe = await self._probe(resolved)
        now = utcnow()
        async with self.store() as repo:
            slug = unique_slug(slugify(resolved.display_name), await repo.slugs())
            server = McpServerModel(
                slug=slug,
                display_name=resolved.display_name,
                url=resolved.url,
                transport="streamable_http",
                auth_kind=resolved.auth_kind,
                headers_encrypted=encrypt_headers(self.secrets, resolved.headers),
                header_names=resolved.header_names,
                key_hint=resolved.key_hint,
                enabled=True,
                ask_before_changes=True,
                created_at=now,
                updated_at=now,
                **_probe_fields(probe, now),
            )
            server = await repo.add_server(server)
            await repo.replace_tools(server, probe.tools.tools, approve_all=True, now=now)
            return _detail_schema(server, await repo.list_tools([server.id]))

    async def update_server(
        self,
        server_id: int,
        payload: McpConnectionInputSchema,
    ) -> McpServerDetailSchema:
        stored_headers, stored_name, stored_url = await self._stored(server_id)
        resolved = self._resolve(payload, stored_headers, stored_name, stored_url)
        probe = await self._probe(resolved)
        now = utcnow()
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            await repo.touch(
                server,
                display_name=resolved.display_name,
                url=resolved.url,
                auth_kind=resolved.auth_kind,
                headers_encrypted=encrypt_headers(self.secrets, resolved.headers),
                header_names=resolved.header_names,
                key_hint=resolved.key_hint,
                updated_at=now,
                **_probe_fields(probe, now),
            )
            await repo.replace_tools(server, probe.tools.tools, approve_all=False, now=now)
            return _detail_schema(server, await repo.list_tools([server.id]))

    async def refresh_server(self, server_id: int) -> McpServerDetailSchema:
        """Test a saved server again; a failure is recorded, not raised."""
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            url = server.url
            headers = decrypt_headers(self.secrets, server)
        patterns = await self._lan_patterns()
        now = utcnow()
        probe: McpProbeResult | None = None
        failure: McpError | None = None
        try:
            probe = await self.connector.probe(endpoint_for(url, headers, patterns))
        except McpError as exc:
            failure = exc
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            if probe is not None:
                await repo.touch(server, **_probe_fields(probe, now))
                await repo.replace_tools(server, probe.tools.tools, approve_all=False, now=now)
            else:
                await repo.touch(
                    server,
                    last_tested_at=now,
                    last_test_status="error",
                    last_error_code=failure.code if failure else "mcp_error",
                )
            return _detail_schema(server, await repo.list_tools([server.id]))

    # -- small edits -----------------------------------------------------------

    async def patch_server(
        self,
        server_id: int,
        payload: McpServerPatchSchema,
    ) -> McpServerDetailSchema:
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            values: dict[str, object] = {}
            if payload.display_name is not None:
                values["display_name"] = payload.display_name.strip() or server.display_name
            if payload.enabled is not None:
                values["enabled"] = payload.enabled
            if payload.ask_before_changes is not None:
                values["ask_before_changes"] = payload.ask_before_changes
            if values:
                values["updated_at"] = utcnow()
                await repo.touch(server, **values)
            return _detail_schema(server, await repo.list_tools([server.id]))

    async def delete_server(self, server_id: int) -> None:
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            await repo.delete_server(server)

    async def set_tool_permission(
        self,
        server_id: int,
        tool_name: str,
        permission: str,
    ) -> McpServerDetailSchema:
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            tool = await repo.get_tool(server.id, tool_name)
            if tool is None:
                raise McpToolNotFoundError()
            if permission == "allow" and not allow_permitted(
                is_read_only(tool.annotations), server.ask_before_changes
            ):
                raise McpPermissionInvalidError()
            tool.permission = permission
            tool.updated_at = utcnow()
            await repo.touch(server)
            return _detail_schema(server, await repo.list_tools([server.id]))

    async def approve_tools(
        self,
        server_id: int,
        tools: Sequence[tuple[str, str]],
    ) -> McpServerDetailSchema:
        """Approve pending tools at the definitions the person reviewed.

        ``tools`` pairs each tool name with the ``definition_hash`` shown to
        the person. The server and tool rows are locked, so a refresh cannot
        change a definition between the check and the write; if any named
        tool is no longer pending at that exact definition, nothing is
        approved (``mcp_tool_changed``).
        """
        async with self.store() as repo:
            server = await repo.lock_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            current = {tool.name: tool for tool in await repo.lock_tools(server.id)}
            now = utcnow()
            chosen = []
            for name, definition_hash in tools:
                tool = current.get(name)
                if tool is None:
                    raise McpToolNotFoundError()
                if tool.state != "pending" or tool.definition_hash != definition_hash:
                    raise McpToolChangedError()
                chosen.append(tool)
            for tool in chosen:
                tool.approved_hash = tool.definition_hash
                tool.state = "active"
                tool.updated_at = now
            await repo.touch(server)
            return _detail_schema(server, await repo.list_tools([server.id]))

    # -- helpers ---------------------------------------------------------------

    async def _stored(
        self,
        server_id: int | None,
    ) -> tuple[dict[str, str] | None, str | None, str | None]:
        if server_id is None:
            return None, None, None
        async with self.store() as repo:
            server = await repo.get_server(server_id)
            if server is None:
                raise McpServerNotFoundError()
            return decrypt_headers(self.secrets, server), server.display_name, server.url

    @staticmethod
    def _resolve(
        payload: McpConnectionInputSchema,
        stored_headers: dict[str, str] | None,
        stored_name: str | None,
        stored_url: str | None,
    ) -> ResolvedConnection:
        """Stored secrets are only reused for the origin they were saved for."""
        reuse = stored_headers
        if stored_url is not None and payload.url and payload.config_json is None:
            try:
                same = _origin(payload.url.strip()) == _origin(stored_url)
            except ValueError:
                same = False
            reuse = stored_headers if same else None
        return resolve_connection(payload, stored_headers=reuse, stored_name=stored_name)

    async def _lan_patterns(self) -> tuple[LanPattern, ...]:
        async with self.lan_store() as lan:
            return lan_patterns([host.pattern for host in await lan.list_hosts()])

    async def _probe(self, resolved: ResolvedConnection) -> McpProbeResult:
        patterns = await self._lan_patterns()
        return await self.connector.probe(endpoint_for(resolved.url, resolved.headers, patterns))


def _probe_fields(probe: McpProbeResult, now: datetime) -> dict[str, object]:
    return {
        "protocol_era": probe.discovery.era,
        "protocol_version": probe.discovery.protocol_version,
        "server_info": probe.discovery.server_info,
        "instructions": probe.discovery.instructions,
        "last_tested_at": now,
        "last_test_status": "ok",
        "last_error_code": None,
        "tools_refreshed_at": now,
        "ttl_seconds": probe.ttl_seconds,
    }


def _test_result(resolved: ResolvedConnection, probe: McpProbeResult) -> McpTestResultSchema:
    tools = probe.tools.tools
    return McpTestResultSchema(
        ok=True,
        display_name=resolved.display_name,
        display_url=display_url(resolved.url),
        protocol_era=probe.discovery.era,
        protocol_version=probe.discovery.protocol_version,
        server_info=probe.discovery.server_info,
        tool_count=len(tools),
        skipped_tools=probe.tools.skipped,
        truncated_tools=probe.tools.truncated,
        tools=[
            McpTestToolSchema(
                name=tool.name,
                title=tool.title,
                description=tool.description[:_TEST_TOOL_DESCRIPTION_CHARS],
                read_only=tool.read_only,
                destructive=tool.destructive,
            )
            for tool in tools
        ],
    )


def _tools_of(
    tools: Sequence[McpServerToolModel],
    server_id: int,
) -> list[McpServerToolModel]:
    return [tool for tool in tools if tool.server_id == server_id]


def _tool_schema(tool: McpServerToolModel, server: McpServerModel) -> McpToolSchema:
    read_only = is_read_only(tool.annotations)
    return McpToolSchema(
        name=tool.name,
        title=tool.title,
        description=tool.description,
        input_schema=tool.input_schema,
        annotations=tool.annotations,
        read_only=read_only,
        destructive=is_destructive(tool.annotations),
        permission=tool.permission,  # type: ignore[arg-type]
        effective_permission=effective_permission(
            tool.permission,
            read_only=read_only,
            ask_before_changes=server.ask_before_changes,
        ),
        allow_available=allow_permitted(read_only, server.ask_before_changes),
        state=tool.state,  # type: ignore[arg-type]
        definition_hash=tool.definition_hash,
    )


def _server_schema(server: McpServerModel, tools: Sequence[McpServerToolModel]) -> McpServerSchema:
    return McpServerSchema(
        id=server.id,
        slug=server.slug,
        display_name=server.display_name,
        url=server.url,
        display_url=display_url(server.url),
        auth_kind=server.auth_kind,  # type: ignore[arg-type]
        header_names=list(server.header_names or []),
        key_hint=server.key_hint,
        enabled=server.enabled,
        ask_before_changes=server.ask_before_changes,
        protocol_era=server.protocol_era,  # type: ignore[arg-type]
        protocol_version=server.protocol_version,
        server_info=dict(server.server_info or {}),
        last_tested_at=server.last_tested_at,
        last_test_status=server.last_test_status,  # type: ignore[arg-type]
        last_error_code=server.last_error_code,
        tools_refreshed_at=server.tools_refreshed_at,
        tool_count=len(tools),
        pending_count=sum(1 for tool in tools if tool.state == "pending"),
        created_at=server.created_at,
        updated_at=server.updated_at,
    )


def _detail_schema(
    server: McpServerModel,
    tools: Sequence[McpServerToolModel],
) -> McpServerDetailSchema:
    base = _server_schema(server, tools)
    return McpServerDetailSchema(
        **base.model_dump(),
        instructions=server.instructions,
        tools=[_tool_schema(tool, server) for tool in tools],
    )


__all__ = ["McpServerService"]
