"""No agent request holds two pool connections at once.

A request that keeps one connection (the request-scoped session) while it opens
another deadlocks the pool under load: every request holds one and waits for a
second. The agent routes therefore authenticate statelessly and use only short
sessions, one at a time. This test counts the connections each asyncio task
holds and fails when any task checks out a second one.
"""

import asyncio
import sys
from collections.abc import Iterator
from typing import Any

import greenlet
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import AsyncAdaptedQueuePool, Pool

from app.module.agent.test.fake_chat_generator import FakeChatGenerator


def _app_frames() -> list[str]:
    """The app's frames of the task taking a connection (outermost first).

    SQLAlchemy's async engine runs the checkout in a greenlet; the task's own
    frames are on the parent greenlet, suspended where it switched.
    """
    current = greenlet.getcurrent()
    frame = current.parent.gr_frame if current.parent is not None else None
    if frame is None:
        frame = sys._getframe()
    found: list[str] = []
    while frame is not None:
        name = frame.f_code.co_filename
        if "/backend/app/" in name:
            found.append(f"{name.split('/backend/')[-1]}:{frame.f_lineno} {frame.f_code.co_name}")
        frame = frame.f_back
    return list(reversed(found))


def _callers(frames: list[str]) -> list[str]:
    """The last few app frames above the session helpers."""
    return [f for f in frames if "database/session.py" not in f][-4:]


class _NestingProbe:
    def __init__(self) -> None:
        self.held: dict[int, int] = {}
        self.first: dict[int, list[str]] = {}
        self.nested: list[str] = []

    def checkout(self, _dbapi: Any, record: Any, _proxy: Any) -> None:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            return
        if task is None:
            return
        key = id(task)
        record.info["probe_task"] = key
        frames = _app_frames()
        if self.held.get(key, 0) >= 1:
            self.nested.append(
                "holding: "
                + " > ".join(_callers(self.first.get(key, [])))
                + "\n  taking: "
                + " > ".join(_callers(frames))
            )
        else:
            self.first[key] = frames
        self.held[key] = self.held.get(key, 0) + 1

    def checkin(self, _dbapi: Any, record: Any) -> None:
        key = record.info.pop("probe_task", None)
        if key is not None and self.held.get(key):
            self.held[key] -= 1


@pytest.fixture
def probe() -> Iterator[_NestingProbe]:
    found = _NestingProbe()
    event.listen(Pool, "checkout", found.checkout)
    event.listen(Pool, "checkin", found.checkin)
    try:
        yield found
    finally:
        event.remove(Pool, "checkout", found.checkout)
        event.remove(Pool, "checkin", found.checkin)


def test_agent_requests_hold_one_connection_at_a_time(
    client: TestClient, probe: _NestingProbe
) -> None:
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(
        "First answer.", "Saved answer."
    )
    created = client.post("/api/v1/agent/conversations", json={"title": "Pool"})
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    assert client.get("/api/v1/agent/conversations").status_code == 200
    assert client.get(f"/api/v1/agent/conversations/{conversation_id}").status_code == 200
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Hello", "request_id": "pool-1"},
    )
    assert turn.status_code == 200, turn.text
    saved = client.post("/api/v1/agent/questions", json={"question": "What is new?"})
    assert saved.status_code in (200, 201), saved.text
    asked = client.post(f"/api/v1/agent/questions/{saved.json()['id']}/ask")
    assert asked.status_code == 200, asked.text
    assert not probe.nested, "nested pool checkouts:\n" + "\n".join(sorted(set(probe.nested)))


def test_pool_settings_reach_the_engine_and_empty_keeps_the_defaults() -> None:
    from app.infrastructure.config.settings import Settings
    from app.infrastructure.database.session import Database

    # Compose passes ``${VAR:-}``: an empty value keeps each default.
    defaults = Settings.model_validate(
        {
            "database_pool_size": "",
            "database_max_overflow": "",
            "database_pool_timeout_seconds": "",
        }
    )
    assert (defaults.database_pool_size, defaults.database_max_overflow) == (5, 10)
    assert defaults.database_pool_timeout_seconds == 30.0
    database = Database(
        "postgresql+psycopg://u:p@127.0.0.1:1/x", pool_size=7, max_overflow=3, pool_timeout=4.0
    )
    pool = database.engine.sync_engine.pool
    assert isinstance(pool, AsyncAdaptedQueuePool)
    assert (pool.size(), pool._max_overflow, pool._timeout) == (7, 3, 4.0)


async def _deferred_quota_flow() -> tuple[bool, bool, list[int], bool]:
    from types import SimpleNamespace
    from typing import cast

    from app.module.auth.model.auth_model import AppUserModel
    from app.module.auth.service.quota_service import AccountQuotaService, DeferredEmbeddingQuota

    recorded: list[int] = []

    class _Live:
        async def record_embedding(self, characters: int) -> None:
            recorded.append(characters)

    row = SimpleNamespace(
        embedding_enabled=True,
        embedding_granted=100,
        embedding_characters=40,
        embedding_used_before_reset=0,
    )
    quota = DeferredEmbeddingQuota(cast(AccountQuotaService, _Live()), cast(AppUserModel, row))
    first = await quota.embedding_allowed(50)
    await quota.record_embedding(50)
    # 40 used + 50 recorded in this window + 20 more is over the grant of 100.
    second = await quota.embedding_allowed(20)
    await quota.flush()
    await quota.flush()
    missing = await DeferredEmbeddingQuota(
        cast(AccountQuotaService, _Live()), None
    ).embedding_allowed(1)
    return first, second, recorded, missing


def test_deferred_embedding_quota_counts_the_window_and_records_once() -> None:
    first, second, recorded, missing = asyncio.run(_deferred_quota_flow())
    assert (first, second) == (True, False)
    assert recorded == [50]
    assert missing is False
