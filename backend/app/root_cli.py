"""Host-side root account commands for ``apsor-archive``.

Run them inside the API container, for example::

    docker compose exec api apsor-archive reset-root-password
    docker compose exec api apsor-archive show-initial-root-password
    docker compose exec api apsor-archive init-root

A generated password is written to standard output exactly once and never to
a log. Status messages go to standard error, so ``stdout`` carries only the
secret and can be piped into a password manager.
"""

import argparse
import asyncio
import getpass
import logging
import sys
from collections.abc import Sequence
from typing import TextIO

from app.infrastructure.config.settings import Settings, get_settings
from app.infrastructure.database.migrations import upgrade_to_head
from app.infrastructure.database.session import Database
from app.infrastructure.logger.logging import configure_logging
from app.module.auth.dependencies import (
    build_initial_password_store,
    build_root_account_service,
)
from app.module.auth.exception.domain_error import (
    AuthError,
    RootAccountMissingError,
    SetupAlreadyCompleteError,
)

logger = logging.getLogger(__name__)

COMMANDS = ("reset-root-password", "init-root", "show-initial-root-password")

EXIT_OK = 0
EXIT_FAILED = 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="apsor-archive",
        description="Manage the root account from the host.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    reset = commands.add_parser(
        "reset-root-password",
        help="Replace the root password and sign root out everywhere.",
        description=(
            "Replace the root account's password, revoke every root session "
            "(including impersonation sessions root started), and re-enable root "
            "if it was disabled. By default a random password is generated, "
            "printed once to standard output, and must be changed at the next "
            "sign-in. Run inside the API container: "
            "docker compose exec api apsor-archive reset-root-password"
        ),
    )
    reset.add_argument(
        "--username",
        help="Also rename root to this username (default: keep the current name).",
    )
    reset.add_argument(
        "--password-stdin",
        action="store_true",
        help=(
            "Read the new password from standard input instead of generating one "
            "(prompted twice on a terminal). It must be at least 10 characters and "
            "is not forced to change at the next sign-in."
        ),
    )
    init = commands.add_parser(
        "init-root",
        help="Create the root account with a random password if none exists.",
        description=(
            "Create the root account with a random password that must be changed "
            "at the first sign-in, and print the password once to standard output. "
            "Refuses when a root account already exists; use reset-root-password then."
        ),
    )
    init.add_argument(
        "--username",
        help="Root username (default: APSOR_ROOT_USERNAME, which defaults to 'root').",
    )
    commands.add_parser(
        "show-initial-root-password",
        help="Print the first-run root password while root has not changed it yet.",
        description=(
            "Print the password that first-run auto-initialization wrote to "
            "<data dir>/initial-root-password. The file is deleted when root "
            "changes the password, so this fails afterwards."
        ),
    )
    return parser


def _read_password(stdin: TextIO) -> str | None:
    """Read a chosen password from a pipe, or prompt twice on a terminal."""
    if stdin.isatty():
        first = getpass.getpass("New root password: ")
        second = getpass.getpass("Repeat the new root password: ")
        if first != second:
            print("The two passwords do not match.", file=sys.stderr)
            return None
        return first
    value = stdin.readline()
    return value.rstrip("\r\n")


async def _reset(
    settings: Settings,
    *,
    username: str | None,
    password: str | None,
    stdout: TextIO,
) -> int:
    database = Database(settings.database_url, direct_url=settings.direct_database_url)
    try:
        async with database.public_session() as session:
            result = await build_root_account_service(session, settings).reset_root_password(
                username=username,
                password=password,
            )
    except RootAccountMissingError:
        print(
            "No root account exists. Run `apsor-archive init-root`, or start the API "
            "with APSOR_ROOT_AUTO_INIT=true to create one.",
            file=sys.stderr,
        )
        return EXIT_FAILED
    except AuthError as exc:
        print(f"Root password was not changed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        await database.dispose()
    print(f"Root account: {result.username}", file=sys.stderr)
    print("Every root session was signed out.", file=sys.stderr)
    if result.password is None:
        print("The root password was updated.", file=sys.stderr)
        return EXIT_OK
    print(
        "New root password (shown once; it must be changed at the next sign-in):",
        file=sys.stderr,
    )
    print(result.password, file=stdout, flush=True)
    return EXIT_OK


async def _init(settings: Settings, *, username: str | None, stdout: TextIO) -> int:
    database = Database(settings.database_url, direct_url=settings.direct_database_url)
    try:
        async with database.public_session() as session:
            result = await build_root_account_service(session, settings).initialize_root(
                username or settings.root_username,
                write_password_file=False,
            )
    except SetupAlreadyCompleteError:
        print(
            "A root account already exists. Use `apsor-archive reset-root-password` "
            "to replace its password.",
            file=sys.stderr,
        )
        return EXIT_FAILED
    except AuthError as exc:
        print(f"Root was not created: {exc}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        await database.dispose()
    print(f"Root account created: {result.username}", file=sys.stderr)
    print(
        "Initial root password (shown once; it must be changed at the first sign-in):",
        file=sys.stderr,
    )
    print(result.password, file=stdout, flush=True)
    return EXIT_OK


async def _show(settings: Settings, *, stdout: TextIO) -> int:
    store = build_initial_password_store(settings)
    password = await store.read()
    if password is None:
        print(
            f"No initial root password is pending at {store.location}. It is removed "
            "once root changes its password; use `apsor-archive reset-root-password` "
            "to issue a new one.",
            file=sys.stderr,
        )
        return EXIT_FAILED
    print(password, file=stdout, flush=True)
    return EXIT_OK


def run(
    argv: Sequence[str],
    *,
    settings: Settings | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Parse ``argv`` and run one root command; return the process exit code."""
    arguments = _parser().parse_args(list(argv))
    resolved = settings or get_settings()
    out = stdout or sys.stdout
    if arguments.command == "show-initial-root-password":
        return asyncio.run(_show(resolved, stdout=out))
    if arguments.command == "init-root" and resolved.run_migrations:
        upgrade_to_head(resolved.direct_database_url)
    # Alembic resets logging; configure it afterwards so the audit line is kept.
    configure_logging(debug=resolved.debug)
    if arguments.command == "init-root":
        return asyncio.run(_init(resolved, username=arguments.username, stdout=out))
    password: str | None = None
    if arguments.password_stdin:
        password = _read_password(stdin or sys.stdin)
        if password is None:
            return EXIT_FAILED
    return asyncio.run(_reset(resolved, username=arguments.username, password=password, stdout=out))


def main(argv: Sequence[str]) -> None:
    sys.exit(run(argv))
