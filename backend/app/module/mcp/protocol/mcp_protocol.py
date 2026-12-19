"""Ports the MCP Library services depend on.

Services never hold a database session across a network call: each store
scope opens one short owner-scoped (or system) transaction, and the connector
is called only between them.
"""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Protocol

from app.module.mcp.domain.protocol_domain import (
    McpCallRequest,
    McpCallResult,
    McpEndpoint,
    McpProbeResult,
)
from app.module.mcp.domain.tool_domain import ToolDefinition
from app.module.mcp.model.mcp_model import McpLanHostModel, McpServerModel, McpServerToolModel


class McpConnectorProtocol(Protocol):
    """The network side: discovery, tool listing, and tool calls."""

    async def probe(
        self,
        endpoint: McpEndpoint,
        *,
        timeout_seconds: float = ...,
    ) -> McpProbeResult: ...

    async def call_tool(self, endpoint: McpEndpoint, request: McpCallRequest) -> McpCallResult: ...


class SecretBoxProtocol(Protocol):
    """Encrypt the header map at rest; never log or return plaintext."""

    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


class McpServerRepositoryProtocol(Protocol):
    """Owner-scoped SQL for one account's servers and tools."""

    async def list_servers(self) -> Sequence[McpServerModel]: ...

    async def get_server(self, server_id: int) -> McpServerModel | None: ...

    async def lock_server(self, server_id: int) -> McpServerModel | None: ...

    async def lock_tools(self, server_id: int) -> Sequence[McpServerToolModel]: ...

    async def get_server_by_slug(self, slug: str) -> McpServerModel | None: ...

    async def slugs(self) -> set[str]: ...

    async def count_servers(self) -> int: ...

    async def add_server(self, server: McpServerModel) -> McpServerModel: ...

    async def delete_server(self, server: McpServerModel) -> None: ...

    async def list_tools(self, server_ids: Sequence[int]) -> Sequence[McpServerToolModel]: ...

    async def get_tool(self, server_id: int, name: str) -> McpServerToolModel | None: ...

    async def replace_tools(
        self,
        server: McpServerModel,
        tools: Sequence[ToolDefinition],
        *,
        approve_all: bool,
        now: datetime,
    ) -> None: ...

    async def store_tool_embedding(
        self,
        server_id: int,
        name: str,
        *,
        definition_hash: str,
        embedding: Sequence[float],
        model: str,
    ) -> bool: ...

    async def touch(self, server: McpServerModel, **values: Any) -> None: ...


class McpLanRepositoryProtocol(Protocol):
    """Global LAN allowlist (read by everyone, written by root)."""

    async def list_hosts(self) -> Sequence[McpLanHostModel]: ...

    async def get_host(self, host_id: int) -> McpLanHostModel | None: ...

    async def find_pattern(self, pattern: str) -> McpLanHostModel | None: ...

    async def add_host(self, host: McpLanHostModel) -> McpLanHostModel: ...

    async def delete_host(self, host: McpLanHostModel) -> None: ...


class McpServerStoreScope(Protocol):
    """Open one short owner-scoped transaction around the repository."""

    def __call__(self) -> AbstractAsyncContextManager[McpServerRepositoryProtocol]: ...


class McpLanStoreScope(Protocol):
    """Open one short transaction around the global allowlist repository."""

    def __call__(self) -> AbstractAsyncContextManager[McpLanRepositoryProtocol]: ...


__all__ = [
    "McpConnectorProtocol",
    "McpLanRepositoryProtocol",
    "McpLanStoreScope",
    "McpServerRepositoryProtocol",
    "McpServerStoreScope",
    "SecretBoxProtocol",
]
