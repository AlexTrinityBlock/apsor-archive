"""Logging setup shared by the API and CLI entry points."""

import logging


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
    # The MCP SDK's HTTP stack logs full URLs at INFO, and the SDK logs whole
    # JSON-RPC messages and server reply bodies (DEBUG through ERROR, some with
    # tracebacks). Nothing in it logs at CRITICAL, so that level silences it.
    # The MCP client logs host, method, status and timing itself.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    logging.getLogger("mcp").setLevel(logging.CRITICAL)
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
