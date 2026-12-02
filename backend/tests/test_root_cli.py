"""Host-side root commands and the first-run root auto-initialization."""

import asyncio
import io
import stat
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import Database
from app.infrastructure.security.initial_password_file import INITIAL_ROOT_PASSWORD_FILENAME
from app.module.auth.dependencies import auto_initialize_root
from app.root_cli import run
from tests.conftest import OWNER_PASSWORD, OWNER_USERNAME, UserClient, app_client

ACCOUNTS_URL = "/api/v1/accounts"
NEW_PASSWORD = "a-brand-new-root-passphrase"


def _login(client: TestClient, username: str, password: str) -> int:
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    ).status_code


def _root_count(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM app_user WHERE role = 'root'")
            ).scalar_one()
        )


def _run(
    argv: list[str],
    settings: Settings,
    *,
    stdin: str | None = None,
) -> tuple[int, str]:
    stdout = io.StringIO()
    code = run(
        argv,
        settings=settings,
        stdin=io.StringIO(stdin) if stdin is not None else None,
        stdout=stdout,
    )
    return code, stdout.getvalue()


def test_reset_root_password_revokes_every_root_session(
    settings: Settings,
    client: TestClient,
    root_account: UserClient,
    client_factory: Callable[[], TestClient],
    user_client_factory: Callable[..., UserClient],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A generated password replaces the old one, is forced, and is never logged.

    ``configure_logging`` replaces the root handlers with a stderr stream, so
    the audit line is asserted on the captured stderr.
    """
    member = user_client_factory("reset.target", display_name="Reset Target")
    second_root = client_factory()
    assert _login(second_root, OWNER_USERNAME, OWNER_PASSWORD) == 200
    impersonating = client_factory()
    assert _login(impersonating, OWNER_USERNAME, OWNER_PASSWORD) == 200
    started = impersonating.post(f"{ACCOUNTS_URL}/{member.user_id}/impersonate")
    assert started.status_code == 200, started.text

    capsys.readouterr()
    code, stdout = _run(["reset-root-password"], settings)
    assert code == 0
    password = stdout.strip()
    assert len(password) == 20
    assert stdout == password + "\n"
    err = capsys.readouterr().err
    assert password not in err
    assert "root password reset from the command line" in err

    for session in (client, second_root, impersonating):
        revoked = session.get("/api/v1/auth/me")
        assert revoked.status_code == 401, revoked.text
    assert member.client.get("/api/v1/auth/me").status_code == 200

    fresh = client_factory()
    assert _login(fresh, OWNER_USERNAME, OWNER_PASSWORD) == 401
    login = fresh.post(
        "/api/v1/auth/login",
        json={"username": OWNER_USERNAME, "password": password},
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["must_change_password"] is True
    blocked = fresh.get(ACCOUNTS_URL)
    assert blocked.status_code == 403
    assert blocked.json()["error"] == "password_change_required"

    changed = fresh.post(
        "/api/v1/auth/password",
        json={
            "current_password": password,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )
    assert changed.status_code == 204, changed.text
    assert fresh.get(ACCOUNTS_URL).status_code == 200


def test_reset_root_password_accepts_a_chosen_password_and_rename(
    settings: Settings,
    client: TestClient,
    root_account: UserClient,
    client_factory: Callable[[], TestClient],
) -> None:
    """``--password-stdin`` sets a policy-valid password without a forced change."""
    weak_code, weak_stdout = _run(
        ["reset-root-password", "--password-stdin"], settings, stdin="short\n"
    )
    assert weak_code == 1
    assert weak_stdout == ""
    assert client.get("/api/v1/auth/me").status_code == 200

    code, stdout = _run(
        ["reset-root-password", "--password-stdin", "--username", "Root"],
        settings,
        stdin=NEW_PASSWORD + "\n",
    )
    assert code == 0
    assert stdout == ""
    assert client.get("/api/v1/auth/me").status_code == 401

    fresh = client_factory()
    assert _login(fresh, OWNER_USERNAME, NEW_PASSWORD) == 401
    login = fresh.post("/api/v1/auth/login", json={"username": "root", "password": NEW_PASSWORD})
    assert login.status_code == 200, login.text
    assert login.json()["user"]["must_change_password"] is False
    assert login.json()["user"]["user_id"] == root_account.user_id
    assert fresh.get(ACCOUNTS_URL).status_code == 200


def test_reset_root_password_without_root_fails(
    settings: Settings,
    anonymous_client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, stdout = _run(["reset-root-password"], settings)
    assert code == 1
    assert stdout == ""
    assert "init-root" in capsys.readouterr().err


def test_auto_init_creates_root_once_and_forces_a_change(
    settings: Settings,
    owner_engine: Engine,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The first start creates root, writes a 0600 file, and logs only its path."""
    enabled = settings.model_copy(update={"root_auto_init": True})
    password_file = settings.data_dir / INITIAL_ROOT_PASSWORD_FILENAME
    with app_client(enabled) as client:
        assert password_file.exists()
        assert stat.S_IMODE(password_file.stat().st_mode) == 0o600
        password = password_file.read_text(encoding="utf-8").strip()
        startup_log = capsys.readouterr().err
        assert password not in startup_log
        assert str(password_file) in startup_log

        status = client.get("/api/v1/auth/status").json()
        assert status["requires_setup"] is False
        setup = client.post(
            "/api/v1/auth/setup",
            json={
                "username": "intruder",
                "password": OWNER_PASSWORD,
                "confirm_password": OWNER_PASSWORD,
            },
        )
        assert setup.status_code == 409
        assert setup.json()["error"] == "setup_already_complete"

        code, shown = _run(["show-initial-root-password"], enabled)
        assert code == 0
        assert shown.strip() == password

        login = client.post(
            "/api/v1/auth/login",
            json={"username": "root", "password": password},
        )
        assert login.status_code == 200, login.text
        assert login.json()["user"]["role"] == "root"
        assert login.json()["user"]["must_change_password"] is True
        assert client.get(ACCOUNTS_URL).json()["error"] == "password_change_required"

        changed = client.post(
            "/api/v1/auth/password",
            json={
                "current_password": password,
                "new_password": NEW_PASSWORD,
                "confirm_password": NEW_PASSWORD,
            },
        )
        assert changed.status_code == 204, changed.text
        assert not password_file.exists()
        assert client.get(ACCOUNTS_URL).status_code == 200

    # A restart with root present leaves both the account and the file alone.
    with app_client(enabled):
        assert not password_file.exists()
    assert _root_count(owner_engine) == 1
    code, shown = _run(["show-initial-root-password"], enabled)
    assert code == 1
    assert shown == ""


def test_auto_init_is_safe_under_concurrent_starts(
    settings: Settings,
    owner_engine: Engine,
) -> None:
    """Racing API and worker starts create exactly one root."""
    enabled = settings.model_copy(update={"root_auto_init": True, "root_username": "keeper"})

    async def race() -> list[bool]:
        databases = [Database(enabled.database_url) for _ in range(5)]
        try:
            return list(
                await asyncio.gather(
                    *(auto_initialize_root(database, enabled) for database in databases)
                )
            )
        finally:
            for database in databases:
                await database.dispose()

    results = asyncio.run(race())
    assert results.count(True) == 1
    assert _root_count(owner_engine) == 1
    with owner_engine.connect() as connection:
        username = connection.execute(
            text("SELECT username FROM app_user WHERE role = 'root'")
        ).scalar_one()
    assert username == "keeper"
    password_file = settings.data_dir / INITIAL_ROOT_PASSWORD_FILENAME
    assert stat.S_IMODE(password_file.stat().st_mode) == 0o600


def test_disabled_auto_init_keeps_the_setup_form(
    settings: Settings,
    anonymous_client: TestClient,
    owner_engine: Engine,
) -> None:
    assert settings.root_auto_init is False
    assert anonymous_client.get("/api/v1/auth/status").json()["requires_setup"] is True
    assert not (settings.data_dir / INITIAL_ROOT_PASSWORD_FILENAME).exists()
    assert _root_count(owner_engine) == 0
    setup = anonymous_client.post(
        "/api/v1/auth/setup",
        json={
            "username": OWNER_USERNAME,
            "password": OWNER_PASSWORD,
            "confirm_password": OWNER_PASSWORD,
        },
    )
    assert setup.status_code == 201, setup.text
    assert setup.json()["user"]["must_change_password"] is False


def test_auto_init_is_enabled_by_default() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.root_auto_init is True
    assert defaults.root_username == "root"


def test_init_root_command_is_idempotent(
    settings: Settings,
    anonymous_client: TestClient,
    owner_engine: Engine,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``init-root`` prints a forced password once and refuses a second root."""
    code, stdout = _run(["init-root"], settings)
    assert code == 0
    password = stdout.strip()
    assert len(password) == 20
    assert not (settings.data_dir / INITIAL_ROOT_PASSWORD_FILENAME).exists()
    login = anonymous_client.post(
        "/api/v1/auth/login",
        json={"username": "root", "password": password},
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["must_change_password"] is True

    capsys.readouterr()
    again, again_stdout = _run(["init-root", "--username", "other"], settings)
    assert again == 1
    assert again_stdout == ""
    assert "reset-root-password" in capsys.readouterr().err
    assert _root_count(owner_engine) == 1


def test_cli_dispatches_root_commands(capsys: pytest.CaptureFixture[str]) -> None:
    """``apsor-archive <root command> --help`` documents the command and exits 0."""
    from app.cli import main

    with pytest.raises(SystemExit) as exited:
        main(["reset-root-password", "--help"])
    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert "--password-stdin" in out
    assert "reset-root-password" in out
