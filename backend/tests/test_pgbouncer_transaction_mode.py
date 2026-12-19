"""The RLS context stays transaction-local behind PgBouncer in transaction mode.

PgBouncer hands a server connection to the next client after every
transaction. Any session-level role or ``app.*`` setting would then leak into
another account's transaction: a cross-account RLS bypass. The pooled tests
run only when ``APSOR_TEST_PGBOUNCER_PORT`` names a local PgBouncer whose
server pool is smaller than the number of concurrent clients below.
"""

import asyncio
import random
from collections import defaultdict
from collections.abc import Callable

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import Database, share_recipient_scope
from tests.conftest import TEST_DATABASE_URL, TEST_POOLED_DATABASE_URL, UserClient

needs_pgbouncer = pytest.mark.skipif(
    TEST_POOLED_DATABASE_URL is None, reason="set APSOR_TEST_PGBOUNCER_PORT to a local PgBouncer"
)

# More concurrent clients than the PgBouncer server pool, so server
# connections are shared between clients and between the two accounts.
CLIENTS = 24
ROUNDS = 12
_STATE = text(
    "SELECT current_user, session_user, pg_backend_pid(), "
    "coalesce(current_setting('app.user_id', true), ''), "
    "coalesce(current_setting('app.user_role', true), ''), "
    "coalesce(current_setting('app.admin_scope', true), ''), "
    "coalesce(current_setting('app.share_scope', true), '')"
)


class _Rollback(Exception):
    """Raised inside a scoped session to take the rollback path."""


def _add_memory(engine: Engine, user_id: int, title: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO memory (user_id, title, content, status, supersedes_ids, "
                "memory_time, source, created_at, updated_at) VALUES "
                "(:user_id, :title, 'content', 'active', '{}', now(), 'manual', now(), now())"
            ),
            {"user_id": user_id, "title": title},
        )


def test_direct_url_defaults_to_the_database_url() -> None:
    plain = Settings(_env_file=None, database_url=TEST_DATABASE_URL)
    assert plain.direct_database_url == TEST_DATABASE_URL
    blank = Settings(_env_file=None, database_url=TEST_DATABASE_URL, database_direct_url=" ")
    assert blank.direct_database_url == TEST_DATABASE_URL

    database = Database(TEST_DATABASE_URL, direct_url=TEST_DATABASE_URL)
    assert database.pooled is False
    assert database.direct_engine is database.engine


def test_a_pooled_database_keeps_a_separate_direct_engine() -> None:
    pooled_url = TEST_DATABASE_URL.replace("127.0.0.1", "localhost")
    database = Database(pooled_url, direct_url=TEST_DATABASE_URL)
    assert database.pooled is True
    assert database.direct_engine is not database.engine
    assert database.direct_engine.url.host == "127.0.0.1"
    assert database.engine.url.host == "localhost"


@needs_pgbouncer
def test_rls_context_never_leaks_between_pooled_transactions(
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    _add_memory(owner_engine, alice.user_id, "alice-only")
    _add_memory(owner_engine, bob.user_id, "bob-only")
    titles = {alice.user_id: ["alice-only"], bob.user_id: ["bob-only"]}
    # Which accounts each PgBouncer server connection (backend pid) served.
    served: dict[int, set[int]] = defaultdict(set)

    async def assert_clean(database: Database) -> None:
        """A fresh transaction carries the login role and no ``app.*`` setting."""
        async with database.engine.connect() as connection, connection.begin():
            current, session, _, *settings = (await connection.execute(_STATE)).one()
            assert current == session == "apsor"
            assert all(not value for value in settings), settings

    async def scoped(session: AsyncSession, user_id: int) -> None:
        current, _, pid, user, role, admin, share = (await session.execute(_STATE)).one()
        assert (current, user, role, admin, share) == ("apsor_app", str(user_id), "user", "", "")
        served[int(pid)].add(user_id)
        await asyncio.sleep(0)
        rows = await session.execute(text("SELECT title FROM memory ORDER BY id"))
        assert [row[0] for row in rows] == titles[user_id]
        async with share_recipient_scope(session):
            await asyncio.sleep(0)
        assert (await session.execute(_STATE)).one()[0] == "apsor_app"

    async def client(index: int) -> None:
        database = Database(TEST_POOLED_DATABASE_URL or "", direct_url=TEST_DATABASE_URL)
        rng = random.Random(index)
        try:
            for step in range(ROUNDS):
                user_id = (alice, bob)[(index + step) % 2].user_id
                await assert_clean(database)
                if rng.random() < 0.5:
                    async with database.user_session(user_id, "user") as session:
                        await scoped(session, user_id)
                else:
                    with pytest.raises(_Rollback):
                        async with database.user_session(user_id, "user") as session:
                            await scoped(session, user_id)
                            raise _Rollback
                await assert_clean(database)
        finally:
            await database.dispose()

    async def run() -> None:
        await asyncio.gather(*(client(index) for index in range(CLIENTS)))

    asyncio.run(run())
    # The run proved something only if server connections were shared across
    # the two accounts, which is the case a leak would show up in.
    assert len(served) < CLIENTS
    assert any(len(users) == 2 for users in served.values())


@needs_pgbouncer
def test_pooled_engine_never_creates_server_prepared_statements() -> None:
    async def run() -> int:
        database = Database(TEST_POOLED_DATABASE_URL or "", direct_url=TEST_DATABASE_URL)
        try:
            async with database.engine.connect() as connection, connection.begin():
                for value in range(10):
                    await connection.execute(text("SELECT CAST(:value AS int)"), {"value": value})
                prepared = text("SELECT count(*) FROM pg_prepared_statements")
                return int((await connection.execute(prepared)).scalar_one())
        finally:
            await database.dispose()

    assert asyncio.run(run()) == 0
