"""Domain errors for the MCP Library.

Every error carries one stable machine-readable ``code``; the HTTP layer maps
it to a status and the agent tools return it as a tool error. Messages are
safe to show: they never contain header values, response bodies, or stack
traces. ``http_status`` is the upstream status when one was observed, so the
UI can show it under "Technical details".
"""

from typing import ClassVar


class McpError(Exception):
    """Base class for every MCP Library failure."""

    code: ClassVar[str] = "mcp_error"
    status: ClassVar[int] = 422

    def __init__(self, detail: str | None = None, *, http_status: int | None = None) -> None:
        super().__init__(detail or self.default_detail())
        self.http_status = http_status

    @classmethod
    def default_detail(cls) -> str:
        return "The MCP server request failed."


# -- configuration and address policy ---------------------------------------


class McpJsonInvalidError(McpError):
    code = "mcp_json_invalid"

    def __init__(self, detail: str | None = None, *, line: int | None = None) -> None:
        super().__init__(detail or "The configuration is not valid JSON.")
        self.line = line


class McpStdioNotAllowedError(McpError):
    code = "mcp_stdio_not_allowed"

    @classmethod
    def default_detail(cls) -> str:
        return "Local command (stdio) servers cannot run here; only remote HTTP servers work."


class McpTransportUnsupportedError(McpError):
    code = "mcp_transport_unsupported"

    @classmethod
    def default_detail(cls) -> str:
        return "Only the Streamable HTTP transport is supported (not SSE or WebSocket)."


class McpPlaceholderUnfilledError(McpError):
    code = "mcp_placeholder_unfilled"

    @classmethod
    def default_detail(cls) -> str:
        return "A header still contains a placeholder; fill in the real value."


class McpUrlInvalidError(McpError):
    code = "mcp_url_invalid"

    @classmethod
    def default_detail(cls) -> str:
        return "The server URL is not valid."


class McpHttpsRequiredError(McpError):
    code = "mcp_https_required"

    @classmethod
    def default_detail(cls) -> str:
        return "The server URL must use https unless root allowed this local host."


class McpHeaderInvalidError(McpError):
    code = "mcp_header_invalid"

    @classmethod
    def default_detail(cls) -> str:
        return "A header name or value is not allowed."


class McpBlockedAddressError(McpError):
    code = "mcp_blocked_address"

    @classmethod
    def default_detail(cls) -> str:
        return "Private, local, and special network addresses are blocked."


# -- connection failures -------------------------------------------------------


class McpUnreachableError(McpError):
    code = "mcp_unreachable"

    @classmethod
    def default_detail(cls) -> str:
        return "The server could not be reached."


class McpTimeoutError(McpError):
    code = "mcp_timeout"

    @classmethod
    def default_detail(cls) -> str:
        return "The server took too long to answer."


class McpTlsError(McpError):
    code = "mcp_tls_error"

    @classmethod
    def default_detail(cls) -> str:
        return "The secure connection failed; the certificate is not valid for this host."


class McpAuthFailedError(McpError):
    code = "mcp_auth_failed"

    @classmethod
    def default_detail(cls) -> str:
        return "The server refused the credentials."


class McpRedirectNotAllowedError(McpError):
    code = "mcp_redirect_not_allowed"

    @classmethod
    def default_detail(cls) -> str:
        return "The server answered with a redirect; use the final URL instead."


class McpNotMcpError(McpError):
    code = "mcp_not_mcp"

    @classmethod
    def default_detail(cls) -> str:
        return "The address did not answer like an MCP server."


class McpProtocolUnsupportedError(McpError):
    code = "mcp_protocol_unsupported"

    @classmethod
    def default_detail(cls) -> str:
        return "The server does not speak a supported MCP protocol version."


class McpToolsUnsupportedError(McpError):
    code = "mcp_tools_unsupported"

    @classmethod
    def default_detail(cls) -> str:
        return "The server does not offer tools."


class McpTooLargeError(McpError):
    code = "mcp_too_large"

    @classmethod
    def default_detail(cls) -> str:
        return "The server's answer was too large."


class McpProtocolError(McpError):
    code = "mcp_protocol_error"

    @classmethod
    def default_detail(cls) -> str:
        return "The server returned a protocol error."


class McpInputRequiredUnsupportedError(McpError):
    code = "mcp_input_required_unsupported"

    @classmethod
    def default_detail(cls) -> str:
        return "The tool asked for more input, which is not supported yet."


# -- library resources -----------------------------------------------------------


class McpServerNotFoundError(McpError):
    code = "mcp_server_not_found"
    status = 404

    @classmethod
    def default_detail(cls) -> str:
        return "The MCP server was not found."


class McpToolNotFoundError(McpError):
    code = "mcp_tool_not_found"
    status = 404

    @classmethod
    def default_detail(cls) -> str:
        return "The MCP tool was not found."


class McpTooManyServersError(McpError):
    code = "mcp_too_many_servers"

    @classmethod
    def default_detail(cls) -> str:
        return "This account has reached the maximum number of MCP servers."


class McpPermissionInvalidError(McpError):
    code = "mcp_permission_invalid"

    @classmethod
    def default_detail(cls) -> str:
        return "Allow is only available for tools that do not change things."


class McpLanHostInvalidError(McpError):
    code = "mcp_lan_host_invalid"

    @classmethod
    def default_detail(cls) -> str:
        return "Use a host name, an IP address, or a private CIDR network."


class McpLanHostExistsError(McpError):
    code = "mcp_lan_host_exists"
    status = 409

    @classmethod
    def default_detail(cls) -> str:
        return "That local host is already allowed."


class McpLanHostNotFoundError(McpError):
    code = "mcp_lan_host_not_found"
    status = 404

    @classmethod
    def default_detail(cls) -> str:
        return "The local host entry was not found."


# -- agent tool use ------------------------------------------------------------------


class McpServerDisabledError(McpError):
    code = "mcp_server_disabled"

    @classmethod
    def default_detail(cls) -> str:
        return "That MCP server is switched off."


class McpToolPendingError(McpError):
    code = "mcp_tool_pending"

    def __init__(
        self,
        detail: str | None = None,
        *,
        server_id: int | None = None,
        server_slug: str | None = None,
        tool: str | None = None,
    ) -> None:
        if detail is None and server_slug is not None and tool is not None:
            detail = (
                f"Tool {tool!r} on server {server_slug!r} is new or its definition changed, "
                "so it is waiting for the person's approval. Ask the person to approve it "
                "in the MCP Library; you cannot use it until then."
            )
        super().__init__(detail)
        self.server_id = server_id
        self.server_slug = server_slug
        self.tool = tool

    @classmethod
    def default_detail(cls) -> str:
        return (
            "This tool is new or its definition changed, so it is waiting for the "
            "person's approval. Ask the person to approve it in the MCP Library; you "
            "cannot use it until then."
        )


class McpToolOffError(McpError):
    code = "mcp_tool_off"

    @classmethod
    def default_detail(cls) -> str:
        return "The user switched this tool off."


class McpInvalidArgumentsError(McpError):
    code = "mcp_invalid_arguments"

    def __init__(self, detail: str, *, schema_json: str) -> None:
        super().__init__(detail)
        self.schema_json = schema_json


class McpToolChangedError(McpError):
    """An approval named a definition that is no longer the current one."""

    code = "mcp_tool_changed"
    status = 409

    @classmethod
    def default_detail(cls) -> str:
        return (
            "A tool's definition changed since it was shown, or it is no longer waiting "
            "for review. Review the current definition and approve again."
        )


class McpServerChangedError(McpError):
    """The server was edited, disabled, or removed while it was being checked."""

    code = "mcp_server_changed"
    status = 409

    @classmethod
    def default_detail(cls) -> str:
        return (
            "The server's settings changed while its tools were being checked; "
            "nothing was run. Try again."
        )


class McpRateLimitedError(McpError):
    code = "mcp_rate_limited"
    status = 429

    @classmethod
    def default_detail(cls) -> str:
        return "Too many MCP tool calls in the last minute; wait a moment."


class McpConfirmationRequiredError(McpError):
    code = "mcp_confirmation_required"

    @classmethod
    def default_detail(cls) -> str:
        return "The user must approve this tool call in the interface before it runs."


ALL_ERRORS: tuple[type[McpError], ...] = (
    McpJsonInvalidError,
    McpStdioNotAllowedError,
    McpTransportUnsupportedError,
    McpPlaceholderUnfilledError,
    McpUrlInvalidError,
    McpHttpsRequiredError,
    McpHeaderInvalidError,
    McpBlockedAddressError,
    McpUnreachableError,
    McpTimeoutError,
    McpTlsError,
    McpAuthFailedError,
    McpRedirectNotAllowedError,
    McpNotMcpError,
    McpProtocolUnsupportedError,
    McpToolsUnsupportedError,
    McpTooLargeError,
    McpProtocolError,
    McpInputRequiredUnsupportedError,
    McpServerNotFoundError,
    McpToolNotFoundError,
    McpTooManyServersError,
    McpPermissionInvalidError,
    McpLanHostInvalidError,
    McpLanHostExistsError,
    McpLanHostNotFoundError,
    McpServerDisabledError,
    McpToolPendingError,
    McpToolOffError,
    McpInvalidArgumentsError,
    McpRateLimitedError,
    McpConfirmationRequiredError,
    McpToolChangedError,
    McpServerChangedError,
)


__all__ = [error.__name__ for error in ALL_ERRORS] + ["ALL_ERRORS", "McpError"]
