"""Command-line entry point for the API."""

import argparse
import sys

import uvicorn

# Host-side root account commands (``app/root_cli.py``). Kept as literals so the
# API entrypoint does not import the database stack just to parse arguments.
_ROOT_COMMANDS = ("reset-root-password", "init-root", "show-initial-root-password")


def main(argv: list[str] | None = None) -> None:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "recontextualize":
        from app.worker import recontextualize_main

        recontextualize_main(raw[1:])
        return
    if raw and raw[0] == "reindex-pages":
        from app.worker import reindex_pages_main

        reindex_pages_main(raw[1:])
        return
    if raw and raw[0] in _ROOT_COMMANDS:
        from app.root_cli import main as root_main

        root_main(raw)
        return
    parser = argparse.ArgumentParser(description="Run Apsor Archive.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("api", "worker", "recontextualize", "reindex-pages", *_ROOT_COMMANDS),
        default="api",
        help=(
            "Run the HTTP API (default), the durable ingestion worker, or the "
            "one-off contextual-retrieval backfill (recontextualize --help), or "
            "the one-off page-number re-index (reindex-pages --help). "
            "Root account commands: reset-root-password, init-root, and "
            "show-initial-root-password (each takes --help)."
        ),
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Worker only: process at most one queued job, then exit.",
    )
    arguments = parser.parse_args(raw)
    if arguments.command == "worker":
        from app.worker import main as worker_main

        worker_main(["--once"] if arguments.once else [])
        return
    uvicorn.run(
        "app.main:app",
        host=arguments.host,
        port=arguments.port,
        reload=arguments.reload,
        # Longer than Caddy's idle upstream keep-alive (60 s), so the proxy
        # always closes an idle connection first and never reuses one the api
        # has just closed (a 502 with "EOF" at the proxy).
        timeout_keep_alive=75,
    )
