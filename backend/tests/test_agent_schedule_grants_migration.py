"""The per-action schedule grants migration upgrades and downgrades cleanly.

Inside a rolled-back transaction on the disposable test database: two
schedules (one with a single grant, one with none) downgrade to the old
switch (any grant becomes true), then upgrade back (true becomes all five).
"""

import importlib.util
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, text

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/c3f7a2e9d5b1_agent_schedule_auto_approve.py"
ALL_GRANTS = [
    "gmail_send",
    "gmail_trash",
    "calendar_create_event",
    "calendar_update_event",
    "calendar_delete_event",
]


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schedule_grants_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed(connection: Connection) -> None:
    connection.execute(
        text(
            "INSERT INTO app_user (id, username, password_hash, created_at, updated_at) "
            "VALUES (9201, 'migration-grants', 'not-a-real-hash', now(), now())"
        )
    )
    for schedule_id, grants in ((9201, "{gmail_trash}"), (9202, "{}")):
        connection.execute(
            text(
                "INSERT INTO agent_schedule (id, user_id, name, instruction, recurrence, "
                "time_of_day, time_zone, next_run_at, auto_approve) OVERRIDING SYSTEM VALUE "
                "VALUES (:id, 9201, 'Brief', 'Do it.', 'daily', '08:00', 'UTC', now(), "
                "CAST(:grants AS text[]))"
            ),
            {"id": schedule_id, "grants": grants},
        )


def _values(connection: Connection, column: str) -> dict[int, object]:
    rows = connection.execute(
        text(f"SELECT id, {column} FROM agent_schedule WHERE user_id = 9201 ORDER BY id")
    )
    return {int(row[0]): row[1] for row in rows}


def test_downgrade_and_upgrade_map_the_grants(owner_engine: Engine) -> None:
    module = _module()
    assert module.down_revision == "b8e3d6f1a9c4"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _seed(connection)
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                down = _values(connection, "allow_mail_calendar_writes")
                module.upgrade()
                up = _values(connection, "auto_approve")
                refused = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_constraint "
                        "WHERE conname = 'ck_agent_schedule_auto_approve_valid'"
                    )
                ).scalar_one()
        finally:
            transaction.rollback()

    assert down == {9201: True, 9202: False}
    assert up == {9201: ALL_GRANTS, 9202: []}
    assert refused == 1
