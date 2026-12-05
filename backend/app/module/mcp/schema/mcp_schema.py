"""HTTP contracts for the MCP Library.

Header values never appear in a response: a server reports its header names
and a short hint of the secret. On update, a blank secret field keeps the
stored value.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AuthKindLiteral = Literal["none", "bearer", "api_key_header", "custom"]
PermissionLiteral = Literal["allow", "ask", "off"]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class McpHeaderInputSchema(_Closed):
    name: str = Field(min_length=1, max_length=64)
    # Blank on update keeps the stored value of the same header.
    value: str = Field(default="", max_length=4096)


class McpConnectionInputSchema(_Closed):
    """A server as the form or a pasted configuration describes it.

    With ``config_json`` the backend parses the configuration itself (the
    client's preview is never trusted): ``config_entry`` picks the server,
    ``placeholder_values`` fills placeholder headers by header name, and
    local command (stdio), SSE, and WebSocket entries are refused.
    """

    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    url: str | None = Field(default=None, max_length=2048)
    auth_kind: AuthKindLiteral = "none"
    token: str | None = Field(default=None, max_length=4096)
    api_key_header: str | None = Field(default=None, max_length=64)
    headers: list[McpHeaderInputSchema] = Field(default_factory=list, max_length=16)
    config_json: str | None = Field(default=None, max_length=65_536)
    config_entry: str | None = Field(default=None, max_length=80)
    placeholder_values: dict[str, str] = Field(default_factory=dict, max_length=16)


class McpTestRequestSchema(McpConnectionInputSchema):
    # Testing an edit: blank secrets fall back to this server's stored ones.
    server_id: int | None = Field(default=None, ge=1)


class McpServerPatchSchema(_Closed):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    enabled: bool | None = None
    ask_before_changes: bool | None = None


class McpToolPermissionSchema(_Closed):
    permission: PermissionLiteral


class McpToolApprovalItemSchema(_Closed):
    name: str = Field(min_length=1, max_length=128)
    # The definition the person reviewed; the approval applies only while it
    # is still the tool's current definition.
    definition_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class McpToolApprovalSchema(_Closed):
    tools: list[McpToolApprovalItemSchema] = Field(min_length=1, max_length=200)


class McpConfigParseRequestSchema(_Closed):
    config_json: str = Field(max_length=65_536)


class McpParsedEntrySchema(BaseModel):
    name: str
    status: Literal["ok", "stdio", "sse", "ws", "unsupported", "missing_url"]
    url: str | None
    header_names: list[str]
    placeholder_headers: list[str]
    ignored_keys: list[str]


class McpConfigParseSchema(BaseModel):
    entries: list[McpParsedEntrySchema]


class McpToolSchema(BaseModel):
    name: str
    title: str | None
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    read_only: bool
    destructive: bool
    permission: PermissionLiteral
    effective_permission: PermissionLiteral
    allow_available: bool
    state: Literal["active", "pending"]
    # SHA-256 of the current definition; an approval sends it back.
    definition_hash: str


class McpServerSchema(BaseModel):
    id: int
    slug: str
    display_name: str
    url: str
    display_url: str
    auth_kind: AuthKindLiteral
    header_names: list[str]
    key_hint: str | None
    enabled: bool
    ask_before_changes: bool
    protocol_era: Literal["modern", "legacy"]
    protocol_version: str
    server_info: dict[str, Any]
    last_tested_at: datetime | None
    last_test_status: Literal["ok", "error"] | None
    last_error_code: str | None
    tools_refreshed_at: datetime | None
    tool_count: int
    pending_count: int
    created_at: datetime
    updated_at: datetime


class McpServerDetailSchema(McpServerSchema):
    instructions: str | None
    tools: list[McpToolSchema]


class McpTestToolSchema(BaseModel):
    name: str
    title: str | None
    description: str
    read_only: bool
    destructive: bool


class McpTestResultSchema(BaseModel):
    ok: bool
    error_code: str | None = None
    http_status: int | None = None
    detail: str | None = None
    display_name: str | None = None
    display_url: str | None = None
    protocol_era: Literal["modern", "legacy"] | None = None
    protocol_version: str | None = None
    server_info: dict[str, Any] = Field(default_factory=dict)
    tool_count: int = 0
    skipped_tools: int = 0
    truncated_tools: bool = False
    tools: list[McpTestToolSchema] = Field(default_factory=list)


class McpLanHostCreateSchema(_Closed):
    pattern: str = Field(min_length=1, max_length=253)
    note: str = Field(default="", max_length=200)


class McpLanHostSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pattern: str
    note: str
    created_at: datetime


__all__ = [
    "McpConfigParseRequestSchema",
    "McpConfigParseSchema",
    "McpConnectionInputSchema",
    "McpHeaderInputSchema",
    "McpLanHostCreateSchema",
    "McpLanHostSchema",
    "McpParsedEntrySchema",
    "McpServerDetailSchema",
    "McpServerPatchSchema",
    "McpServerSchema",
    "McpTestRequestSchema",
    "McpTestResultSchema",
    "McpTestToolSchema",
    "McpToolApprovalSchema",
    "McpToolPermissionSchema",
    "McpToolSchema",
]
