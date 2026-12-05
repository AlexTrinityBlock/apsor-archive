"""Plain data exchanged between the MCP Library and its HTTP client.

The client speaks two protocol eras over Streamable HTTP:

* ``modern`` (2026-07-28, stateless): every request carries its protocol
  version in ``_meta``; ``server/discover`` replaces the handshake.
* ``legacy`` (2025-03-26 through 2025-11-25): an ``initialize`` handshake,
  ``notifications/initialized``, and an optional ``Mcp-Session-Id``.

Only POST is used. No GET stream, subscription, sampling, elicitation, or
roots capability is offered: the client advertises empty capabilities.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from app.module.mcp.domain.address_domain import LanPattern
from app.module.mcp.domain.tool_domain import NormalizedTools

ProtocolEra = Literal["modern", "legacy"]

MODERN_PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26")
CLIENT_NAME = "apsor-archive"
CLIENT_VERSION = "1.0"

# Limits from the research brief. Network calls never hold a database session.
CONNECT_TIMEOUT_SECONDS = 5.0
TEST_TOTAL_TIMEOUT_SECONDS = 20.0
CALL_TIMEOUT_SECONDS = 60.0
CALL_MAX_TIMEOUT_SECONDS = 180.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
INSTRUCTIONS_MAX_CHARS = 4_000
TOOL_REFRESH_MIN_SECONDS = 300
TOOL_REFRESH_DEFAULT_SECONDS = 600
TOOL_REFRESH_MAX_SECONDS = 3_600
# Listing re-lists every stale server concurrently within this overall budget;
# a server that does not answer in time is listed from its stored catalog.
LIST_REFRESH_TIMEOUT_SECONDS = 8.0
CALLS_PER_MINUTE = 30
MAX_SERVERS_PER_ACCOUNT = 20


@dataclass(frozen=True)
class McpEndpoint:
    """Where and how to reach one server. ``headers`` are decrypted secrets:
    they are sent only to this exact URL and never logged."""

    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    lan_patterns: tuple[LanPattern, ...] = ()
    # Identifies a cached legacy session (account, server, configuration).
    session_key: str | None = None


@dataclass(frozen=True)
class McpDiscovery:
    era: ProtocolEra
    protocol_version: str
    server_info: dict[str, Any]
    instructions: str | None


@dataclass(frozen=True)
class McpProbeResult:
    discovery: McpDiscovery
    tools: NormalizedTools
    ttl_seconds: int | None = None


ContentKind = Literal["text", "image", "audio", "resource_link", "resource", "unknown"]


@dataclass(frozen=True)
class McpContentPart:
    """One content item of a tool result; binary data is never kept."""

    kind: ContentKind
    text: str | None = None
    uri: str | None = None
    name: str | None = None
    mime_type: str | None = None


@dataclass(frozen=True)
class McpCallResult:
    is_error: bool
    parts: tuple[McpContentPart, ...]
    structured_content: Any = None


@dataclass(frozen=True)
class McpCallRequest:
    era: ProtocolEra
    protocol_version: str
    tool: str
    arguments: Mapping[str, Any]
    header_params: tuple[tuple[str, str], ...] = ()
    timeout_seconds: float = CALL_TIMEOUT_SECONDS


__all__ = [
    "CALLS_PER_MINUTE",
    "CALL_MAX_TIMEOUT_SECONDS",
    "CALL_TIMEOUT_SECONDS",
    "CLIENT_NAME",
    "CLIENT_VERSION",
    "CONNECT_TIMEOUT_SECONDS",
    "INSTRUCTIONS_MAX_CHARS",
    "LEGACY_PROTOCOL_VERSIONS",
    "LIST_REFRESH_TIMEOUT_SECONDS",
    "MAX_RESPONSE_BYTES",
    "MAX_SERVERS_PER_ACCOUNT",
    "MODERN_PROTOCOL_VERSION",
    "TEST_TOTAL_TIMEOUT_SECONDS",
    "TOOL_REFRESH_DEFAULT_SECONDS",
    "TOOL_REFRESH_MAX_SECONDS",
    "TOOL_REFRESH_MIN_SECONDS",
    "ContentKind",
    "McpCallRequest",
    "McpCallResult",
    "McpContentPart",
    "McpDiscovery",
    "McpEndpoint",
    "McpProbeResult",
    "ProtocolEra",
]
