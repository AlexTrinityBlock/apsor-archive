"""Logging setup shared by the API and CLI entry points."""

import logging
import os
from importlib.util import find_spec

# Packages whose own log records are dropped wherever they come from: the
# official MCP SDK logs JSON-RPC messages and server reply bodies (DEBUG
# through ERROR, some with tracebacks that carry server data), under logger
# names that are not all ``mcp.*`` (its client session logs as ``client``).
_SILENCED_PACKAGES = ("mcp", "mcp_types")


class DropPackageRecords(logging.Filter):
    """Drop records emitted by code inside the given installed packages.

    A record's ``pathname`` is the file that logged it, which an SDK cannot
    rename the way it can rename a logger.
    """

    def __init__(self, packages: tuple[str, ...] = _SILENCED_PACKAGES) -> None:
        super().__init__()
        self.prefixes = tuple(_package_dirs(packages))

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.prefixes:
            return True
        path = os.path.realpath(record.pathname)
        return not path.startswith(self.prefixes)


def _package_dirs(packages: tuple[str, ...]) -> list[str]:
    dirs: list[str] = []
    for name in packages:
        try:
            spec = find_spec(name)
        except (ImportError, ValueError):
            continue
        for location in (spec.submodule_search_locations or []) if spec else []:
            dirs.append(os.path.join(os.path.realpath(location), ""))
    return dirs


def configure_logging(*, debug: bool) -> None:
    """Configure a single readable log format for the process."""
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # The anthropic and openai SDKs log request options (prompts) at DEBUG;
    # their HTTP layer is httpx2/httpcore2, which logs full URLs at INFO. Keep
    # them quiet even in debug mode.
    for name in ("anthropic", "openai", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # The MCP SDK is capped at CRITICAL (it never logs there). Its session
    # logger is named "client", not ``mcp.*``, so it is capped by name too,
    # and every SDK record is also dropped by file path at the root handlers.
    # The MCP client logs host, method, status and timing itself.
    for name in ("mcp", "client"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    drop_sdk = DropPackageRecords()
    for handler in logging.getLogger().handlers:
        handler.addFilter(drop_sdk)
    _reenable_application_loggers()
    logging.getLogger(__name__).info(
        "logging configured level=%s debug=%s format=text",
        logging.getLevelName(level),
        debug,
    )


def _reenable_application_loggers() -> None:
    """Undo ``disable_existing_loggers`` from an embedded Alembic fileConfig."""
    for name, value in logging.Logger.manager.loggerDict.items():
        if not isinstance(value, logging.Logger):
            continue
        if name == "app" or name.startswith("app."):
            value.disabled = False
            value.propagate = True
