"""What the agent's MCP tools see.

Only enabled servers and approved (``active``) tools that are not ``off``
appear here; definitions are the approved ones. Server ``instructions`` are
deliberately absent: they never reach the model.
"""

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class McpAgentTool:
    name: str
    title: str | None
    description: str
    read_only: bool
    destructive: bool
    # "allow" runs without asking; "ask" needs the person's approval.
    permission: Literal["allow", "ask"]
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class McpAgentServer:
    slug: str
    name: str
    tools: tuple[McpAgentTool, ...]
    # Tools the person still has to review; the model cannot use them.
    pending_count: int = 0
    # The server's row id, for the interface's link to its MCP Library page.
    server_id: int = 0
    # The names (never the definitions) of the tools waiting for review.
    pending_tools: tuple[str, ...] = ()
    # Whether the tools were re-listed from the server during this listing:
    # "stored" (still fresh, or not asked), "refreshed" (by this listing or a
    # concurrent one), or "failed" (listed from the stored catalog because the
    # server did not answer in time).
    refresh: Literal["stored", "refreshed", "failed"] = "stored"


@dataclass(frozen=True)
class McpAgentContentPart:
    kind: Literal["text", "image", "audio", "resource_link", "resource", "unknown"]
    text: str | None = None
    uri: str | None = None
    name: str | None = None
    mime_type: str | None = None


@dataclass(frozen=True)
class McpAgentCallResult:
    server_slug: str
    server_name: str
    tool: str
    is_error: bool
    parts: tuple[McpAgentContentPart, ...] = field(default_factory=tuple)
    structured_content: Any = None
    server_id: int = 0


@dataclass(frozen=True)
class McpSearchableTool:
    """One usable tool for the agent's tool search, with its stored vector.

    Usable means what ``catalog()`` shows: an enabled server, a tool approved
    at its current definition, and a permission that is not ``off``.
    ``embedding_hash`` is the ``definition_hash`` the stored ``embedding`` was
    computed from; the vector is stale when it is missing or its model,
    dimension, or hash differs from the current ones.
    """

    server_slug: str
    name: str
    title: str | None
    description: str
    permission: Literal["allow", "ask"]
    read_only: bool
    destructive: bool
    definition_hash: str
    input_schema: dict[str, Any]
    embedding: list[float] | None
    embedding_model: str | None
    embedding_hash: str | None


@dataclass(frozen=True)
class McpToolEmbedding:
    """A vector to store on one tool, written only if its definition is unchanged."""

    server_slug: str
    name: str
    definition_hash: str
    embedding: list[float]
    model: str


__all__ = [
    "McpAgentCallResult",
    "McpAgentContentPart",
    "McpAgentServer",
    "McpAgentTool",
    "McpSearchableTool",
    "McpToolEmbedding",
]
