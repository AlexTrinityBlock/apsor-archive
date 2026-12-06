"""Failed-password throttle, unknown-user timing, and the trusted client address.

Everything here is offline: the throttle runs on ``limits``' memory storage (or
on a refused local port to exercise the Valkey fallback), and the proxy test
drives the app through uvicorn's own ProxyHeadersMiddleware configuration.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import limits.aio.storage.memory as limits_memory
import pytest
import uvicorn
import yaml
from argon2 import extract_parameters
from fastapi.testclient import TestClient

from app.infrastructure.config.settings import Settings
from app.infrastructure.security.login_throttle import LimitsLoginThrottle, build_login_throttle
from app.infrastructure.security.password_hasher import _HASHER, Argon2PasswordHasher
from app.main import create_app
from app.module.auth.exception.domain_error import InvalidCredentialsError, LoginThrottledError
from app.module.auth.service.auth_service import AuthService
from tests.conftest import OWNER_PASSWORD, OWNER_USERNAME

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
LOGIN_URL = "/api/v1/auth/login"


def _memory_throttle(limit: int = 3, window_minutes: int = 1) -> LimitsLoginThrottle:
    return build_login_throttle("memory://", limit=limit, window_minutes=window_minutes)


def test_throttle_is_per_address_and_username() -> None:
    async def scenario() -> None:
        throttle = _memory_throttle(limit=3)
        for _ in range(3):
            assert not await throttle.is_blocked("login", "198.51.100.1", "root")
            await throttle.record_failure("login", "198.51.100.1", "root")
        assert await throttle.is_blocked("login", "198.51.100.1", "root")
        # Another address, or another username from the same address, is free.
        assert not await throttle.is_blocked("login", "198.51.100.2", "root")
        assert not await throttle.is_blocked("login", "198.51.100.1", "alice")
        # A successful sign-in clears the window.
        await throttle.clear("login", "198.51.100.1", "root")
        assert not await throttle.is_blocked("login", "198.51.100.1", "root")

    asyncio.run(scenario())


def test_throttle_window_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1_000_000.0]
    monkeypatch.setattr(limits_memory.time, "time", lambda: now[0])

    async def scenario() -> None:
        throttle = _memory_throttle(limit=2, window_minutes=1)
        await throttle.record_failure("login", "198.51.100.1", "root")
        await throttle.record_failure("login", "198.51.100.1", "root")
        assert await throttle.is_blocked("login", "198.51.100.1", "root")
        now[0] += 59
        assert await throttle.is_blocked("login", "198.51.100.1", "root")
        now[0] += 2
        assert not await throttle.is_blocked("login", "198.51.100.1", "root")

    asyncio.run(scenario())


def test_throttle_degrades_to_memory_when_valkey_is_unreachable() -> None:
    """A Valkey outage keeps throttling in process memory: neither open nor closed."""

    async def scenario() -> None:
        # Port 1 on loopback refuses at once; nothing leaves the machine.
        throttle = build_login_throttle("redis://127.0.0.1:1/0", limit=2, window_minutes=1)
        assert not await throttle.is_blocked("login", "198.51.100.1", "root")
        await throttle.record_failure("login", "198.51.100.1", "root")
        await throttle.record_failure("login", "198.51.100.1", "root")
        assert await throttle.is_blocked("login", "198.51.100.1", "root")
        await throttle.clear("login", "198.51.100.1", "root")
        assert not await throttle.is_blocked("login", "198.51.100.1", "root")

    asyncio.run(scenario())


class _SpyHasher:
    DUMMY = "$argon2id$dummy"

    def __init__(self) -> None:
        self.verified: list[tuple[str, str]] = []

    def hash(self, password: str) -> str:
        raise AssertionError("login never hashes")

    def verify(self, password_hash: str, password: str) -> bool:
        self.verified.append((password_hash, password))
        return False

    def dummy_hash(self) -> str:
        return self.DUMMY


class _NoUsers:
    async def get_by_username(self, username: str) -> None:
        return None


def test_unknown_username_still_runs_one_password_verify() -> None:
    hasher = _SpyHasher()
    throttle = _memory_throttle(limit=5)
    service = AuthService(
        user_repository=cast(Any, _NoUsers()),
        session_repository=cast(Any, object()),
        password_hasher=hasher,
        token_generator=cast(Any, object()),
        session_ttl_hours=1,
        login_throttle=throttle,
    )

    with pytest.raises(InvalidCredentialsError):
        asyncio.run(
            service.login(username="nobody", password="guess", remote_address="198.51.100.1")
        )

    assert hasher.verified == [(_SpyHasher.DUMMY, "guess")]


def test_unknown_username_failures_count_toward_the_throttle() -> None:
    throttle = _memory_throttle(limit=2)
    service = AuthService(
        user_repository=cast(Any, _NoUsers()),
        session_repository=cast(Any, object()),
        password_hasher=_SpyHasher(),
        token_generator=cast(Any, object()),
        session_ttl_hours=1,
        login_throttle=throttle,
    )

    async def attempt() -> None:
        await service.login(username="nobody", password="guess", remote_address="198.51.100.1")

    for _ in range(2):
        with pytest.raises(InvalidCredentialsError):
            asyncio.run(attempt())
    with pytest.raises(LoginThrottledError):
        asyncio.run(attempt())


def test_dummy_hash_is_built_once_with_the_real_parameters() -> None:
    hasher = Argon2PasswordHasher()
    dummy = hasher.dummy_hash()
    assert Argon2PasswordHasher().dummy_hash() is dummy
    assert extract_parameters(dummy) == extract_parameters(_HASHER.hash("anything"))
    assert not hasher.verify(dummy, "")


def _compose_forwarded_allow_ips() -> str:
    compose = yaml.safe_load((REPOSITORY_ROOT / "docker-compose.yml").read_text("utf-8"))
    return str(compose["services"]["api"]["environment"]["FORWARDED_ALLOW_IPS"])


@pytest.fixture
def proxied_app(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The app wrapped exactly as uvicorn wraps it in the api container.

    ``FORWARDED_ALLOW_IPS`` is read from docker-compose.yml, and uvicorn reads
    it from the environment, so this exercises the shipped value through
    uvicorn's own ProxyHeadersMiddleware.
    """
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", _compose_forwarded_allow_ips())
    app = create_app(settings.model_copy(update={"login_attempt_limit": 3}))
    config = uvicorn.Config(app, log_config=None)
    config.load()
    yield config.loaded_app


def _client(app: Any, peer: str) -> TestClient:
    return TestClient(app, client=(peer, 40000))


def _bad_login(client: TestClient, spoofed: str | None = None) -> int:
    headers = {"X-Forwarded-For": spoofed} if spoofed else {}
    response = client.post(
        LOGIN_URL,
        json={"username": OWNER_USERNAME, "password": "not-the-password"},
        headers=headers,
    )
    return response.status_code


def test_spoofed_forwarded_for_from_an_untrusted_peer_is_ignored(proxied_app: Any) -> None:
    """A browser reaching the api directly cannot rotate its address per attempt."""
    with _client(proxied_app, "203.0.113.50") as direct:
        setup = direct.post(
            "/api/v1/auth/setup",
            json={
                "username": OWNER_USERNAME,
                "password": OWNER_PASSWORD,
                "confirm_password": OWNER_PASSWORD,
            },
        )
        assert setup.status_code == 201, setup.text
        codes = [_bad_login(direct, spoofed=f"198.51.100.{n}") for n in range(4)]
    assert codes == [401, 401, 401, 429]


def test_caddy_forwarded_address_separates_visitors(proxied_app: Any) -> None:
    """Behind Caddy, one visitor's failures do not lock out another visitor."""
    with _client(proxied_app, "172.18.0.5") as caddy:
        setup = caddy.post(
            "/api/v1/auth/setup",
            json={
                "username": OWNER_USERNAME,
                "password": OWNER_PASSWORD,
                "confirm_password": OWNER_PASSWORD,
            },
        )
        assert setup.status_code == 201, setup.text
        attacker = [_bad_login(caddy, spoofed="198.51.100.66") for _ in range(4)]
        assert attacker == [401, 401, 401, 429]
        owner = caddy.post(
            LOGIN_URL,
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        assert owner.status_code == 200, owner.text
