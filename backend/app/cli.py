"""Command-line entry point for the API."""

import argparse
import sys

import uvicorn


def main(argv: list[str] | None = None) -> None:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "recontextualize":
        from app.worker import recontextualize_main

        recontextualize_main(raw[1:])
        return
    parser = argparse.ArgumentParser(description="Run Apsor Archive.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("api", "worker", "recontextualize"),
        default="api",
        help=(
            "Run the HTTP API (default), the durable ingestion worker, or the "
            "one-off contextual-retrieval backfill (recontextualize --help)."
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
    )
