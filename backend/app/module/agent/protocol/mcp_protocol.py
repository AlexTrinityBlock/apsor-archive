"""Consumer-owned port for the agent's MCP tools.

The MCP slice implements it (wired in ``dependencies.py``). Every method
opens its own short owner-scoped transactions and makes network calls only
between them, so the tool layer never holds a session across a remote call.
"""

from typing import Any, Protocol

from app.module.mcp.schema.mcp_agent_schema import McpAgentCallResult, McpAgentServer


class McpAgentToolsProtocol(Protocol):
    async def catalog(self) -> list[McpAgentServer]: ...

    async def listing(self, server_slug: str | None = None) -> list[McpAgentServer]: ...

    async def has_usable_tools(self) -> bool: ...

    async def needs_confirmation(self, server_slug: str, tool_name: str) -> bool: ...

    async def call(
        self,
        server_slug: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        approved: bool,
    ) -> McpAgentCallResult: ...


__all__ = ["McpAgentToolsProtocol"]
