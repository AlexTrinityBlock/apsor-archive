"""Register MCP Library errors with the global exception registry."""

from app.module.mcp.exception.domain_error import ALL_ERRORS, McpError
from app.shared.exception.registry import ExceptionRegistry


def register_exceptions() -> None:
    """Map every MCP error class to its HTTP status and stable code."""
    ExceptionRegistry.register(McpError, 422, McpError.code)
    for error in ALL_ERRORS:
        ExceptionRegistry.register(error, error.status, error.code)


__all__ = ["register_exceptions"]
