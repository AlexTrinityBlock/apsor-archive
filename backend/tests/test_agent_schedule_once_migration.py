"""The one-time schedule migration upgrades and downgrades cleanly.

Inside a rolled-back transaction on the disposable test database: a daily
and a once schedule exist at head; downgrade removes the once schedule and
restores the four-preset constraints, and upgrade admits once again.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/d1a6e3b8c2f4_agent_schedule_once.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schedule_once_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed(connection: Connection) -> None:
    connection.execute(
        text(
            "INSERT INTO app_user (id, username, password_hash, created_at, updated_at) "
            "VALUES (9301, 'migration-once', 'not-a-real-hash', now(), now())"
        )
    )
    connection.execute(
        text(
            "INSERT INTO agent_schedule (id, user_id, name, instruction, recurrence, "
            "time_of_day, run_date, time_zone, next_run_at) OVERRIDING SYSTEM VALUE VALUES "
            "(9301, 9301, 'Daily', 'Do it.', 'daily', '08:00', NULL, 'UTC', now()), "
            "(9302, 9301, 'Once', 'Do it.', 'once', '08:00', '2030-01-01', 'UTC', now())"
        )
    )


def _ids(connection: Connection) -> list[int]:
    rows = connection.execute(
        text("SELECT id FROM agent_schedule WHERE user_id = 9301 ORDER BY id")
    )
    return [int(row[0]) for row in rows]


def test_downgrade_drops_once_schedules_and_upgrade_admits_them(owner_engine: Engine) -> None:
    module = _module()
    assert module.down_revision == "c4d7e2a9f1b3"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _seed(connection)
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                down = _ids(connection)
                module.upgrade()
            connection.execute(
                text(
                    "INSERT INTO agent_schedule (id, user_id, name, instruction, recurrence, "
                    "time_of_day, run_date, time_zone, next_run_at) OVERRIDING SYSTEM VALUE "
                    "VALUES (9303, 9301, 'Once', 'Do it.', 'once', '08:00', '2030-01-01', "
                    "'UTC', now())"
                )
            )
            up = _ids(connection)
            nested = connection.begin_nested()
            with pytest.raises(IntegrityError):
                # A daily schedule never carries a date.
                connection.execute(
                    text("UPDATE agent_schedule SET run_date = '2030-01-01' WHERE id = 9301")
                )
            nested.rollback()
        finally:
            transaction.rollback()

    assert down == [9301]
    assert up == [9301, 9303]
