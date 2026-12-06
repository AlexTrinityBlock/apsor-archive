"""Password-attempt throttle, unknown-user timing, and the trusted client address.

Everything here is offline: the throttle runs on ``limits``' memory storage, on
a fake primary limiter, or on a refused local port to exercise the Valkey
fallback, and the proxy test drives the app through uvicorn's own
ProxyHeadersMiddleware configuration.
"""

import asyncio
import logging
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import limits.aio.storage.memory as limits_memory
import pytest
import uvicorn
import yaml
from argon2 import extract_parameters
from fastapi.testclient import TestClient
from limits.errors import StorageError

from app.infrastructure.config.settings import Settings
from app.infrastructure.security.login_throttle import LimitsLoginThrottle, build_login_throttle
from app.infrastructure.security.password_hasher import _HASHER, Argon2PasswordHasher
from app.main import create_app
from app.module.auth.domain.auth_domain import AuthDomain
from app.module.auth.exception.domain_error import (
    AdminPasswordInvalidError,
    CurrentPasswordInvalidError,
    ImpersonationPasswordInvalidError,
    InvalidCredentialsError,
    LoginThrottledError,
)
from app.module.auth.model.auth_model import AppUserModel
from app.module.auth.service.auth_service import AuthService
from app.module.auth.service.password_work import (
    MAX_PENDING_PASSWORD_WORK,
    PASSWORD_WORKERS,
    hash_password,
    pending_password_work,
    run_password_work,
)
from app.shared.time import utcnow
from tests.conftest import OWNER_PASSWORD, OWNER_USERNAME

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
LOGIN_URL = "/api/v1/auth/login"
THROTTLE_LOGGER = "app.infrastructure.security.login_throttle"


def _memory_throttle(limit: int = 3, window_minutes: int = 1) -> LimitsLoginThrottle:
    return build_login_throttle("memory://", limit=limit, window_minutes=window_minutes)


# --- the limits adapter -------------------------------------------------------


def test_throttle_is_per_address_and_username() -> None:
    async def scenario() -> None:
        throttle = _memory_throttle(limit=3)
        assert [await throttle.acquire("login", "198.51.100.1", "root") for _ in range(4)] == [
            True,
            True,
            True,
            False,
        ]
        # Another address, or another username from the same address, is free.
        assert await throttle.acquire("login", "198.51.100.2", "root")
        assert await throttle.acquire("login", "198.51.100.1", "alice")
        # A correct password clears the window.
        await throttle.clear("login", "198.51.100.1", "root")
        assert await throttle.acquire("login", "198.51.100.1", "root")

    asyncio.run(scenario())


def test_throttle_window_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1_000_000.0]
    monkeypatch.setattr(limits_memory.time, "time", lambda: now[0])

    async def scenario() -> None:
        throttle = _memory_throttle(limit=2, window_minutes=1)
        assert await throttle.acquire("login", "198.51.100.1", "root")
        assert await throttle.acquire("login", "198.51.100.1", "root")
        assert not await throttle.acquire("login", "198.51.100.1", "root")
        now[0] += 59
        assert not await throttle.acquire("login", "198.51.100.1", "root")
        now[0] += 2
        assert await throttle.acquire("login", "198.51.100.1", "root")

    asyncio.run(scenario())


def test_throttle_degrades_to_memory_when_valkey_is_unreachable() -> None:
    """A Valkey outage keeps throttling in process memory: neither open nor closed."""

    async def scenario() -> None:
        # Port 1 on loopback refuses at once; nothing leaves the machine.
        throttle = build_login_throttle("redis://127.0.0.1:1/0", limit=2, window_minutes=1)
        assert await throttle.acquire("login", "198.51.100.1", "root")
        assert await throttle.acquire("login", "198.51.100.1", "root")
        assert not await throttle.acquire("login", "198.51.100.1", "root")
        await throttle.clear("login", "198.51.100.1", "root")
        assert await throttle.acquire("login", "198.51.100.1", "root")

    asyncio.run(scenario())


class _FlakyPrimary:
    """A stand-in for the Valkey limiter that can be switched off and on."""

    def __init__(self) -> None:
        self.down = False
        self.calls = 0

    async def hit(self, item: Any, *identifiers: str) -> bool:
        self.calls += 1
        if self.down:
            raise StorageError(ConnectionError("valkey is down"))
        return True

    async def clear(self, item: Any, *identifiers: str) -> None:
        self.calls += 1
        if self.down:
            raise StorageError(ConnectionError("valkey is down"))


def test_throttle_logs_each_outage_once_pauses_and_recovers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    primary = _FlakyPrimary()
    now = [0.0]
    throttle = LimitsLoginThrottle(
        limit=100,
        window_minutes=1,
        primary=cast(Any, primary),
        retry_pause_seconds=10.0,
        clock=lambda: now[0],
    )
    key = ("login", "198.51.100.1", "root")

    async def scenario() -> None:
        assert await throttle.acquire(*key)
        assert primary.calls == 1

        primary.down = True  # first outage
        assert await throttle.acquire(*key)  # fails over to memory
        assert primary.calls == 2
        assert await throttle.acquire(*key)  # paused: Valkey is not retried
        await throttle.clear(*key)
        assert primary.calls == 2
        now[0] += 11
        assert await throttle.acquire(*key)  # retried, still down
        assert primary.calls == 3

        primary.down = False  # recovery
        now[0] += 11
        assert await throttle.acquire(*key)
        assert primary.calls == 4
        assert await throttle.acquire(*key)  # back on Valkey for every call
        assert primary.calls == 5

        primary.down = True  # second outage
        assert await throttle.acquire(*key)

    with caplog.at_level(logging.INFO, logger=THROTTLE_LOGGER):
        asyncio.run(scenario())
    records = [record for record in caplog.records if record.name == THROTTLE_LOGGER]
    assert [record.levelno for record in records] == [
        logging.WARNING,
        logging.INFO,
        logging.WARNING,
    ]


class _GatedPrimary:
    """A Valkey stand-in whose next ``hit`` can be held open, then released."""

    def __init__(self) -> None:
        self.down = False
        self.calls = 0
        self.hold: asyncio.Event | None = None

    async def hit(self, item: Any, *identifiers: str) -> bool:
        self.calls += 1
        hold, self.hold = self.hold, None
        if hold is not None:
            await hold.wait()
            return True
        if self.down:
            raise StorageError(ConnectionError("valkey is down"))
        return True

    async def clear(self, item: Any, *identifiers: str) -> None:
        return None


def test_a_call_in_flight_before_an_outage_does_not_end_the_pause() -> None:
    primary = _GatedPrimary()
    now = [0.0]
    throttle = LimitsLoginThrottle(
        limit=100,
        window_minutes=1,
        primary=cast(Any, primary),
        retry_pause_seconds=10.0,
        clock=lambda: now[0],
    )
    key = ("login", "198.51.100.1", "root")

    async def scenario() -> None:
        release = asyncio.Event()
        primary.hold = release
        slow = asyncio.create_task(throttle.acquire(*key))  # starts while healthy
        await asyncio.sleep(0)
        primary.down = True
        assert await throttle.acquire(*key)  # fails: the pause starts
        assert primary.calls == 2
        now[0] += 1
        release.set()
        assert await slow  # the old call succeeds after the trip
        assert await throttle.acquire(*key)  # still paused: Valkey not asked
        assert primary.calls == 2
        primary.down = False
        now[0] += 10
        assert await throttle.acquire(*key)  # the probe after the pause
        assert primary.calls == 3
        assert await throttle.acquire(*key)
        assert primary.calls == 4

    asyncio.run(scenario())


# --- client address normalization ---------------------------------------------


@pytest.mark.parametrize(
    ("remote_address", "expected"),
    [
        ("198.51.100.7", "198.51.100.7"),
        ("::ffff:198.51.100.7", "198.51.100.7"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("unknown", "unknown"),
    ],
)
def test_throttle_address_keeps_ipv4_and_widens_ipv6_to_its_64(
    remote_address: str, expected: str
) -> None:
    assert AuthDomain.throttle_address(remote_address) == expected


# --- the auth service ---------------------------------------------------------


class _SpyHasher:
    DUMMY = "$argon2id$dummy"

    def __init__(self, correct: str | None = None) -> None:
        self.correct = correct
        self.verified: list[tuple[str, str]] = []

    def hash(self, password: str) -> str:
        raise AssertionError("these paths never hash")

    def verify(self, password_hash: str, password: str) -> bool:
        self.verified.append((password_hash, password))
        return password == self.correct

    def dummy_hash(self) -> str:
        return self.DUMMY


class _NoUsers:
    async def get_by_username(self, username: str) -> None:
        # Yield to the loop, as a real database round trip would.
        await asyncio.sleep(0)
        return None


def _service(
    throttle: LimitsLoginThrottle,
    hasher: _SpyHasher,
    *,
    users: Any = None,
    sessions: Any = None,
) -> AuthService:
    return AuthService(
        user_repository=cast(Any, users or _NoUsers()),
        session_repository=cast(Any, sessions or object()),
        password_hasher=hasher,
        token_generator=cast(Any, SimpleNamespace(hash=lambda token: f"h:{token}")),
        session_ttl_hours=1,
        login_throttle=throttle,
    )


def test_unknown_username_still_runs_one_password_verify() -> None:
    hasher = _SpyHasher()
    service = _service(_memory_throttle(limit=5), hasher)

    with pytest.raises(InvalidCredentialsError):
        asyncio.run(
            service.login(username="nobody", password="guess", remote_address="198.51.100.1")
        )

    assert hasher.verified == [(_SpyHasher.DUMMY, "guess")]


def test_concurrent_logins_never_verify_more_than_the_limit() -> None:
    """The attempt is counted atomically before the lookup and Argon2."""
    hasher = _SpyHasher()
    service = _service(_memory_throttle(limit=10), hasher)

    async def attempt() -> BaseException | None:
        try:
            await service.login(username="root", password="guess", remote_address="198.51.100.1")
        except (InvalidCredentialsError, LoginThrottledError) as exc:
            return exc
        return None

    async def scenario() -> list[BaseException | None]:
        return await asyncio.gather(*(attempt() for _ in range(50)))

    outcomes = asyncio.run(scenario())

    # Some of the ten admitted attempts may also be shed by the queue cap;
    # either way no more than the limit ever reaches Argon2.
    invalid = sum(isinstance(item, InvalidCredentialsError) for item in outcomes)
    throttled = sum(isinstance(item, LoginThrottledError) for item in outcomes)
    assert len(hasher.verified) == invalid <= 10
    assert invalid + throttled == 50
    assert pending_password_work() == 0


class _SlowCountingHasher(_SpyHasher):
    """Takes a while per call, like Argon2, and records the peak overlap."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self.running = 0
        self.peak = 0
        self.calls = 0

    def _work(self) -> None:
        with self._lock:
            self.running += 1
            self.calls += 1
            self.peak = max(self.peak, self.running)
        time.sleep(0.05)
        with self._lock:
            self.running -= 1

    def hash(self, password: str) -> str:
        self._work()
        return f"hashed:{password}"

    def verify(self, password_hash: str, password: str) -> bool:
        self._work()
        return False


def test_a_burst_of_password_work_never_runs_more_than_two_at_once() -> None:
    """Every unknown username has its own window, so only the pool bounds a burst."""
    hasher = _SlowCountingHasher()
    service = _service(_memory_throttle(limit=10), hasher)

    async def login(n: int) -> None:
        with pytest.raises(InvalidCredentialsError):
            await service.login(
                username=f"nobody{n}", password="guess", remote_address="198.51.100.1"
            )

    async def scenario() -> None:
        # Eight items in all: the queue cap is not reached, so none is shed.
        await asyncio.gather(
            *(login(n) for n in range(4)),
            *(hash_password(hasher, f"new-password-{n}") for n in range(4)),
        )

    asyncio.run(scenario())

    assert hasher.calls == MAX_PENDING_PASSWORD_WORK == 8
    assert hasher.peak == PASSWORD_WORKERS == 2


def test_one_address_rotating_usernames_hits_its_own_wider_window() -> None:
    """Three times the per-username limit across names; no account is locked."""
    service = _service(_memory_throttle(limit=2), _SpyHasher())

    async def attempt(username: str, address: str) -> None:
        await service.login(username=username, password="guess", remote_address=address)

    for n in range(6):  # 2 x 3, each under its own username window
        with pytest.raises(InvalidCredentialsError):
            asyncio.run(attempt(f"made-up-{n}", "198.51.100.1"))
    with pytest.raises(LoginThrottledError):
        asyncio.run(attempt("made-up-6", "198.51.100.1"))
    with pytest.raises(LoginThrottledError):
        asyncio.run(attempt("root", "198.51.100.1"))
    # The same usernames from another address are untouched.
    for username in ("made-up-0", "root"):
        with pytest.raises(InvalidCredentialsError):
            asyncio.run(attempt(username, "198.51.100.2"))


class _GateHasher(_SpyHasher):
    """Blocks every call in the pool until released, so the queue can be filled."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()

    def hash(self, password: str) -> str:
        self.gate.wait(10)
        return f"hashed:{password}"

    def verify(self, password_hash: str, password: str) -> bool:
        self.gate.wait(10)
        return False


def test_a_deep_password_queue_sheds_sign_ins_and_always_releases() -> None:
    hasher = _GateHasher()
    root = AppUserModel(
        id=1,
        username="root",
        password_hash="$argon2id$root",
        role="root",
        is_active=True,
        must_change_password=False,
    )
    service = _service(
        _memory_throttle(limit=100),
        hasher,
        users=_RootRepository(root),
        sessions=_ImpersonationSessions(root.id),
    )

    async def wait_for_depth(depth: int) -> None:
        for _ in range(500):
            if pending_password_work() == depth:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"pending stayed at {pending_password_work()}, not {depth}")

    async def scenario() -> None:
        logins = [
            asyncio.create_task(
                service.login(
                    username=f"nobody{n}", password="guess", remote_address=f"198.51.100.{n}"
                )
            )
            for n in range(MAX_PENDING_PASSWORD_WORK)
        ]
        try:
            await wait_for_depth(MAX_PENDING_PASSWORD_WORK)
            # Every sign-in style check is refused at once instead of queuing.
            with pytest.raises(LoginThrottledError):
                await service.login(
                    username="one-more", password="guess", remote_address="198.51.100.200"
                )
            with pytest.raises(LoginThrottledError):
                await service.verify_root_password(
                    root.id, "guess", remote_address="198.51.100.201", purpose="storage-cleanup"
                )
            with pytest.raises(LoginThrottledError):
                await service.stop_impersonation("token", "guess", remote_address="198.51.100.202")
            assert pending_password_work() == MAX_PENDING_PASSWORD_WORK
            # Root CLI and bootstrap style work is never refused; it queues.
            queued_hash = asyncio.create_task(hash_password(hasher, "root-cli"))
            await wait_for_depth(MAX_PENDING_PASSWORD_WORK + 1)
            # A queued item whose caller is cancelled gives its place back.
            queued_hash.cancel()
            await wait_for_depth(MAX_PENDING_PASSWORD_WORK)
        finally:
            hasher.gate.set()
        results = await asyncio.gather(*logins, return_exceptions=True)
        assert all(isinstance(result, InvalidCredentialsError) for result in results)
        await wait_for_depth(0)

    asyncio.run(scenario())


def test_addresses_in_one_ipv6_64_share_a_window() -> None:
    service = _service(_memory_throttle(limit=2), _SpyHasher())

    async def attempt(address: str) -> None:
        await service.login(username="root", password="guess", remote_address=address)

    for address in ("2001:db8:1:2::1", "2001:db8:1:2::2"):
        with pytest.raises(InvalidCredentialsError):
            asyncio.run(attempt(address))
    with pytest.raises(LoginThrottledError):
        asyncio.run(attempt("2001:db8:1:2:ffff::3"))
    # The neighboring /64 is another subscriber.
    with pytest.raises(InvalidCredentialsError):
        asyncio.run(attempt("2001:db8:1:3::1"))


class _RootRepository:
    def __init__(self, root: AppUserModel) -> None:
        self.root = root

    async def get_by_id(self, user_id: int) -> AppUserModel | None:
        return self.root if user_id == self.root.id else None

    async def get_by_username(self, username: str) -> AppUserModel | None:
        return self.root if username == self.root.username else None


class _ImpersonationSessions:
    def __init__(self, actor_id: int) -> None:
        self.row = SimpleNamespace(
            expires_at=utcnow() + timedelta(hours=1),
            impersonator_user_id=actor_id,
        )

    async def get_by_token_hash(self, token_hash: str) -> Any:
        return self.row


def test_impersonation_stop_and_admin_confirm_buckets_are_independent_of_login() -> None:
    root = AppUserModel(
        id=1,
        username="root",
        password_hash="$argon2id$root",
        role="root",
        is_active=True,
        must_change_password=False,
    )
    service = _service(
        _memory_throttle(limit=2),
        _SpyHasher(correct="the-root-password"),
        users=_RootRepository(root),
        sessions=_ImpersonationSessions(root.id),
    )
    address = "198.51.100.1"

    async def login() -> None:
        await service.login(username="root", password="wrong", remote_address=address)

    async def confirm() -> None:
        await service.verify_root_password(
            root.id, "wrong", remote_address=address, purpose="storage-cleanup"
        )

    async def stop() -> None:
        await service.stop_impersonation("token", "wrong", remote_address=address)

    for _ in range(2):
        with pytest.raises(InvalidCredentialsError):
            asyncio.run(login())
    with pytest.raises(LoginThrottledError):
        asyncio.run(login())

    # A full login window leaves both root-password confirmations their own.
    for _ in range(2):
        with pytest.raises(AdminPasswordInvalidError):
            asyncio.run(confirm())
    with pytest.raises(LoginThrottledError):
        asyncio.run(confirm())

    for _ in range(2):
        with pytest.raises(ImpersonationPasswordInvalidError):
            asyncio.run(stop())
    with pytest.raises(LoginThrottledError):
        asyncio.run(stop())


def test_dummy_hash_is_built_once_with_the_real_parameters() -> None:
    hasher = Argon2PasswordHasher()
    dummy = hasher.dummy_hash()
    assert Argon2PasswordHasher().dummy_hash() is dummy
    assert extract_parameters(dummy) == extract_parameters(_HASHER.hash("anything"))
    assert not hasher.verify(dummy, "")


async def _wait_for_depth(depth: int) -> None:
    for _ in range(500):
        if pending_password_work() == depth:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"pending stayed at {pending_password_work()}, not {depth}")


def _account() -> AppUserModel:
    return AppUserModel(
        id=7,
        username="member",
        password_hash="$argon2id$member",
        role="user",
        is_active=True,
        must_change_password=False,
    )


def test_password_changes_are_shed_and_never_grow_the_queue_past_the_cap() -> None:
    hasher = _GateHasher()
    member = _account()
    service = _service(_memory_throttle(limit=100), hasher, users=_RootRepository(member))

    async def change(n: int) -> None:
        await service.change_password(
            user_id=member.id,
            current_password=f"guess-{n}",
            new_password="a-brand-new-password",
            confirm_password="a-brand-new-password",
            current_token=None,
            remote_address="198.51.100.1",
        )

    async def scenario() -> None:
        tasks = [asyncio.create_task(change(n)) for n in range(12)]
        try:
            await _wait_for_depth(MAX_PENDING_PASSWORD_WORK)
            await asyncio.sleep(0.05)  # let every remaining change reach its check
            assert pending_password_work() == MAX_PENDING_PASSWORD_WORK
            shed = [task for task in tasks if task.done()]
            assert len(shed) == 4
            assert all(isinstance(task.exception(), LoginThrottledError) for task in shed)
        finally:
            hasher.gate.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert sum(isinstance(r, CurrentPasswordInvalidError) for r in results) == 8
        await _wait_for_depth(0)

    asyncio.run(scenario())


def test_a_request_refused_for_queue_depth_spends_no_window() -> None:
    hasher = _GateHasher()
    service = _service(_memory_throttle(limit=1), hasher)

    async def login() -> None:
        await service.login(username="root", password="guess", remote_address="198.51.100.1")

    async def scenario() -> None:
        filler = [
            asyncio.create_task(hash_password(hasher, f"cli-{n}"))
            for n in range(MAX_PENDING_PASSWORD_WORK)
        ]
        try:
            await _wait_for_depth(MAX_PENDING_PASSWORD_WORK)
            for _ in range(3):
                with pytest.raises(LoginThrottledError):
                    await login()
        finally:
            hasher.gate.set()
        await asyncio.gather(*filler)
        await _wait_for_depth(0)
        # With a limit of 1, a spent window would answer 429 here.
        with pytest.raises(InvalidCredentialsError):
            await login()

    asyncio.run(scenario())


def test_the_pool_itself_sheds_when_full_even_without_the_pre_check() -> None:
    gate = threading.Event()

    async def scenario() -> None:
        filler = [
            asyncio.create_task(run_password_work(lambda: gate.wait(10)))
            for _ in range(MAX_PENDING_PASSWORD_WORK)
        ]
        try:
            await _wait_for_depth(MAX_PENDING_PASSWORD_WORK)
            with pytest.raises(LoginThrottledError):
                await run_password_work(lambda: True, shed_when_busy=True)
            assert pending_password_work() == MAX_PENDING_PASSWORD_WORK
        finally:
            gate.set()
        await asyncio.gather(*filler)
        await _wait_for_depth(0)

    asyncio.run(scenario())


# --- the client address through uvicorn ----------------------------------------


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


def _setup_root(client: TestClient) -> None:
    setup = client.post(
        "/api/v1/auth/setup",
        json={
            "username": OWNER_USERNAME,
            "password": OWNER_PASSWORD,
            "confirm_password": OWNER_PASSWORD,
        },
    )
    assert setup.status_code == 201, setup.text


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
        _setup_root(direct)
        codes = [_bad_login(direct, spoofed=f"198.51.100.{n}") for n in range(4)]
    assert codes == [401, 401, 401, 429]


def test_caddy_forwarded_address_separates_visitors(proxied_app: Any) -> None:
    """Behind Caddy, one visitor's failures do not lock out another visitor."""
    with _client(proxied_app, "172.18.0.5") as caddy:
        _setup_root(caddy)
        attacker = [_bad_login(caddy, spoofed="198.51.100.66") for _ in range(4)]
        assert attacker == [401, 401, 401, 429]
        owner = caddy.post(
            LOGIN_URL,
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        assert owner.status_code == 200, owner.text
