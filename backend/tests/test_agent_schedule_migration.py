"""The agent-schedule migration upgrades and downgrades cleanly.

It runs inside a rolled-back transaction on the disposable test database:
seed a schedule and a run it started, downgrade (the table and columns go,
the run becomes ``origin = 'user'``), then upgrade again and check the table,
its owner-only policy, and the widened constraints.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, text

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/b8e3d6f1a9c4_agent_schedule.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("agent_schedule_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(connection: Connection, table: str) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
            {"t": table},
        )
    }


def _tables(connection: Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
    }


def _seed(connection: Connection) -> None:
    """One account, a conversation, a schedule, and a run the schedule started."""
    connection.execute(
        text(
            "INSERT INTO app_user (id, username, password_hash, created_at, updated_at) "
            "VALUES (9101, 'migration-schedule', 'not-a-real-hash', now(), now())"
        )
    )
    connection.execute(
        text(
            "INSERT INTO agent_conversation (id, user_id, title, provider, model, "
            "provider_session_id, status, created_at, updated_at) OVERRIDING SYSTEM VALUE "
            "VALUES (9101, 9101, 'Brief', 'deepseek', 'deepseek-flash', gen_random_uuid(), "
            "'active', now(), now())"
        )
    )
    connection.execute(
        text(
            "INSERT INTO agent_entry (id, user_id, conversation_id, commit_seq, kind, model, "
            "data, created_at) OVERRIDING SYSTEM VALUE VALUES (9101, 9101, 9101, "
            "nextval('agent_commit_seq'), 'pi.user', '[]'::jsonb, '{}'::jsonb, now())"
        )
    )
    connection.execute(
        text(
            "INSERT INTO agent_schedule (id, user_id, name, instruction, recurrence, "
            "time_of_day, time_zone, conversation_id, next_run_at) OVERRIDING SYSTEM VALUE "
            "VALUES (9101, 9101, 'Brief', 'Do it.', 'daily', '08:00', 'UTC', 9101, now())"
        )
    )
    connection.execute(
        text(
            "INSERT INTO agent_run (id, user_id, conversation_id, user_entry_id, origin, "
            "schedule_id, status, started_at, created_at) OVERRIDING SYSTEM VALUE "
            "VALUES (9101, 9101, 9101, 9101, 'schedule', 9101, 'completed', now(), now())"
        )
    )


def test_downgrade_and_upgrade_round_trip(owner_engine: Engine) -> None:
    module = _module()
    assert module.down_revision == "d4b8e1f6a2c3"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _seed(connection)
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                tables_down = _tables(connection)
                run_columns_down = _columns(connection, "agent_run")
                approval_columns_down = _columns(connection, "agent_approval")
                origin_down = connection.execute(
                    text("SELECT origin FROM agent_run WHERE id = 9101")
                ).scalar_one()

                module.upgrade()
                tables_up = _tables(connection)
                run_columns_up = _columns(connection, "agent_run")
                policies = {
                    str(row[0])
                    for row in connection.execute(
                        text(
                            "SELECT policyname FROM pg_policies WHERE tablename = 'agent_schedule'"
                        )
                    )
                }
                forced = connection.execute(
                    text(
                        "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                        "WHERE relname = 'agent_schedule'"
                    )
                ).scalar_one()
                constraints = {
                    str(row[0])
                    for row in connection.execute(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "WHERE conrelid IN ('agent_run'::regclass, 'agent_schedule'::regclass, "
                            "'agent_approval'::regclass)"
                        )
                    )
                }
        finally:
            transaction.rollback()

    assert "agent_schedule" not in tables_down
    assert "schedule_id" not in run_columns_down
    assert "expired_reason" not in approval_columns_down
    assert origin_down == "user"
    assert "agent_schedule" in tables_up and "schedule_id" in run_columns_up
    assert policies == {"agent_schedule_owner"} and forced is True
    assert {
        "fk_agent_run_schedule_user",
        "ck_agent_run_origin_valid",
        "ck_agent_run_schedule_origin",
        "ck_agent_approval_expired_reason_valid",
        "fk_agent_schedule_conversation_user",
        "ck_agent_schedule_recurrence_fields",
        "ck_agent_schedule_next_run_when_enabled",
    } <= constraints
