"""A job claim leases exactly one queued job, however many are waiting.

``UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1)`` is not
safe: PostgreSQL may run the subquery once per outer row (a nested-loop semi
join), and each run can return a different row, so the update claimed every
queued job at once. The claims select their job in a materialized CTE that runs
exactly once.
"""

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, text

from app.infrastructure.database.session import Database
from app.module.companion.repository.companion_life_story_repository import LifeStoryJobQueue
from app.module.knowledge.repository.file_index_repository import FileIndexJobQueue
from app.shared.time import utcnow
from tests.conftest import UserClient

LEASE = timedelta(minutes=5)


def _running(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(
            connection.execute(
                text(f"SELECT count(*) FROM {table} WHERE status = 'running'")
            ).scalar_one()
        )


def _accounts(connection: Connection, count: int) -> list[int]:
    return [
        int(
            connection.execute(
                text(
                    "INSERT INTO app_user (username, display_name, password_hash, role, "
                    "is_active, must_change_password, created_at, updated_at) VALUES "
                    "(:name, :name, 'x', 'user', true, false, now(), now()) RETURNING id"
                ),
                {"name": f"claimer-{index}"},
            ).scalar_one()
        )
        for index in range(count)
    ]


def test_a_file_index_claim_leases_one_of_several_queued_jobs(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    with owner_engine.begin() as connection:
        # Statistics taken while the table held one finished job, as in production
        # before the first daily queue, make the planner rescan the subquery.
        connection.execute(
            text(
                "INSERT INTO file_index_rebuild_job (user_id, status, scope, requested_by, "
                "files_total, files_done, files_skipped, chunks_written, "
                "contexts_generated, contexts_missing, attempts) "
                "VALUES (:user_id, 'completed', 'outdated', 'self', 0, 0, 0, 0, 0, 0, 1)"
            ),
            {"user_id": root_account.user_id},
        )
        connection.execute(text("ANALYZE file_index_rebuild_job"))
    with owner_engine.begin() as connection:
        # At most one active rebuild per account, so each job belongs to its own account.
        for user_id in _accounts(connection, 4):
            connection.execute(
                text(
                    "INSERT INTO file_index_rebuild_job (user_id, status, scope, requested_by, "
                    "files_total, files_done, files_skipped, chunks_written, "
                    "contexts_generated, contexts_missing, attempts) "
                    "VALUES (:user_id, 'queued', 'outdated', 'system', 0, 0, 0, 0, 0, 0, 0)"
                ),
                {"user_id": user_id},
            )
    database: Database = client.app.state.db

    async def claim() -> tuple[int, int, str] | None:
        async with database.maintenance_session() as session:
            return await FileIndexJobQueue(session).claim(utcnow(), LEASE)

    assert client.portal is not None
    first = client.portal.call(claim)
    assert first is not None
    assert _running(owner_engine, "file_index_rebuild_job") == 1
    second = client.portal.call(claim)
    assert second is not None and second[0] != first[0]
    assert _running(owner_engine, "file_index_rebuild_job") == 2


def test_a_life_story_claim_leases_one_of_several_queued_jobs(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO companion_story_job "
                "(user_id, companion_ref, locale, trigger, trigger_key, status) "
                "VALUES (:user_id, 'preset:vellum', 'en', 'admin', 'admin:claim:done', 'succeeded')"
            ),
            {"user_id": root_account.user_id},
        )
        connection.execute(text("ANALYZE companion_story_job"))
    with owner_engine.begin() as connection:
        for index in range(4):
            connection.execute(
                text(
                    "INSERT INTO companion_story_job "
                    "(user_id, companion_ref, locale, trigger, trigger_key, status) "
                    "VALUES (:user_id, 'preset:vellum', 'en', 'admin', :key, 'queued')"
                ),
                {"user_id": root_account.user_id, "key": f"admin:claim:{index}"},
            )
    database: Database = client.app.state.db

    async def claim() -> tuple[int, int, str] | None:
        async with database.maintenance_session() as session:
            return await LifeStoryJobQueue(session).claim(utcnow(), LEASE)

    assert client.portal is not None
    first = client.portal.call(claim)
    assert first is not None and first[1] == root_account.user_id
    assert _running(owner_engine, "companion_story_job") == 1
