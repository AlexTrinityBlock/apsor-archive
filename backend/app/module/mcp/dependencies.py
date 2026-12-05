"""Composition root for the MCP Library slice.

The library routes authenticate statelessly and every service opens its own
short owner-scoped transactions, so a connection test (up to 20 s of network
time) never pins a database connection. The HTTP client and the per-account
call budget are process-wide and live on ``app.state``; tests replace
``app.state.mcp_client`` with a client over a fake transport.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.dependency.auth import require_root, require_stateless_authenticated
from app.infrastructure.database.session import Database, get_db_session
from app.infrastructure.mcp.http_client import McpHttpClient
from app.module.auth.schema.auth_schema import UserSchema
from app.module.mcp.protocol.mcp_protocol import (
    McpConnectorProtocol,
    McpLanRepositoryProtocol,
    McpServerRepositoryProtocol,
    SecretBoxProtocol,
)
from app.module.mcp.repository.mcp_repository import McpLanRepository, McpServerRepository
from app.module.mcp.service.mcp_agent_service import McpAgentService, McpCallRateLimiter
from app.module.mcp.service.mcp_lan_service import McpLanService
from app.module.mcp.service.mcp_server_service import McpServerService


def mcp_connector(state: State) -> McpConnectorProtocol:
    """Return the process-wide MCP client, creating it on first use."""
    client = getattr(state, "mcp_client", None)
    if client is None:
        client = McpHttpClient()
        state.mcp_client = client
    return cast(McpConnectorProtocol, client)


def mcp_rate_limiter(state: State) -> McpCallRateLimiter:
    limiter = getattr(state, "mcp_rate_limiter", None)
    if limiter is None:
        limiter = McpCallRateLimiter()
        state.mcp_rate_limiter = limiter
    return cast(McpCallRateLimiter, limiter)


class _ServerStore:
    def __init__(self, database: Database, user_id: int, role: str) -> None:
        self.database = database
        self.user_id = user_id
        self.role = role

    def __call__(self) -> AbstractAsyncContextManager[McpServerRepositoryProtocol]:
        return self._scope()

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[McpServerRepositoryProtocol]:
        async with self.database.user_session(self.user_id, self.role) as session:
            yield McpServerRepository(session, self.user_id)


class _LanStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def __call__(self) -> AbstractAsyncContextManager[McpLanRepositoryProtocol]:
        return self._scope()

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[McpLanRepositoryProtocol]:
        async with self.database.system_session() as session:
            yield McpLanRepository(session)


def build_mcp_server_service(state: State, *, user_id: int, role: str) -> McpServerService:
    database = cast(Database, state.db)
    return McpServerService(
        user_id=user_id,
        store=_ServerStore(database, user_id, role),
        lan_store=_LanStore(database),
        connector=mcp_connector(state),
        secrets=cast(SecretBoxProtocol, state.secret_cipher),
    )


def build_mcp_agent_service(state: State, *, user_id: int, role: str) -> McpAgentService:
    """The agent's view of one account's MCP servers (wired by the agent slice)."""
    database = cast(Database, state.db)
    return McpAgentService(
        user_id=user_id,
        store=_ServerStore(database, user_id, role),
        lan_store=_LanStore(database),
        connector=mcp_connector(state),
        secrets=cast(SecretBoxProtocol, state.secret_cipher),
        rate_limiter=mcp_rate_limiter(state),
    )


def get_mcp_server_service(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> McpServerService:
    return build_mcp_server_service(request.app.state, user_id=user.user_id, role=user.role)


def get_mcp_lan_service(
    _root: UserSchema = Depends(require_root),
    session: AsyncSession = Depends(get_db_session),
) -> McpLanService:
    """Root-only allowlist CRUD on the request transaction (RLS repeats the check)."""
    return McpLanService(McpLanRepository(session))


__all__ = [
    "build_mcp_agent_service",
    "build_mcp_server_service",
    "get_mcp_lan_service",
    "get_mcp_server_service",
    "mcp_connector",
    "mcp_rate_limiter",
]
