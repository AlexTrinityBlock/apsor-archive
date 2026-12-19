"""Register connector errors with the global exception registry."""

from app.module.connector.exception.domain_error import ALL_ERRORS, ConnectorError
from app.shared.exception.registry import ExceptionRegistry


def register_exceptions() -> None:
    """Map every connector error class to its HTTP status and stable code."""
    ExceptionRegistry.register(ConnectorError, ConnectorError.status, ConnectorError.code)
    for error in ALL_ERRORS:
        ExceptionRegistry.register(error, error.status, error.code)


__all__ = ["register_exceptions"]
