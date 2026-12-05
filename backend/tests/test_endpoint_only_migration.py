"""The endpoint-only migration moves agreed efforts onto endpoints and drops overrides.

The migration runs inside a rolled-back transaction on the disposable test
database: downgrade to the previous head, seed accounts with per-account
overrides, upgrade, and check the endpoint rows, the dropped columns, and the
log lines. Nothing is created and nothing reaches a provider.
"""

import importlib.util
import logging
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, text

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/893be38f6054_endpoint_only_account_assignment.py"
OVERRIDE_COLUMNS = (
    "chat_model",
    "chat_reasoning_effort",
    "aux_model",
    "aux_reasoning_effort",
    "chat_backup_model",
    "chat_backup_reasoning_effort",
    "aux_backup_model",
    "aux_backup_reasoning_effort",
)


class _Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("endpoint_only_migration", BACKEND / MIGRATION)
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


def _seed(connection: Connection) -> None:
    """Two endpoints without an effort and five accounts shaped like a deployment."""
    connection.execute(text("SELECT set_config('app.user_role', 'root', true)"))
    connection.execute(
        text(
            "INSERT INTO chat_provider_config "
            "(id, provider, label, model, base_url, is_active, priority) VALUES "
            "(901, 'deepseek', 'DeepSeek (deployment default)', 'deepseek-flash', "
            "'https://api.deepseek.com', true, 0), "
            "(902, 'anthropic', 'Anthropic', 'claude-haiku-5-5', NULL, true, 1), "
            "(903, 'deepseek', 'Already set', 'deepseek-flash', "
            "'https://api.deepseek.com', true, 2)"
        )
    )
    connection.execute(
        text(
            "UPDATE chat_provider_config SET reasoning_effort = 'max' WHERE id = 903"
        )
    )
    rows = (
        # id, primary row, model, effort, aux row, aux model, aux effort
        (9002, 901, "deepseek-flash", "high", None, None, "low"),
        (9003, 901, "deepseek-flash", "high", 901, "deepseek-flash", "low"),
        (9004, 901, "deepseek-flash", "max", None, None, None),
        (9005, 902, "claude-sonnet-5-5", "medium", None, None, "low"),
        (9006, 903, None, "low", None, None, None),
    )
    for user_id, row, model, effort, aux_row, aux_model, aux_effort in rows:
        connection.execute(
            text(
                "INSERT INTO app_user (id, username, password_hash, created_at, updated_at, "
                "chat_provider_config_id, chat_model, chat_reasoning_effort, "
                "aux_provider_config_id, aux_model, aux_reasoning_effort) VALUES "
                "(:id, :name, 'not-a-real-hash', now(), now(), :row, :model, :effort, "
                ":aux_row, :aux_model, :aux_effort)"
            ),
            {
                "id": user_id,
                "name": f"migration-{user_id}",
                "row": row,
                "model": model,
                "effort": effort,
                "aux_row": aux_row,
                "aux_model": aux_model,
                "aux_effort": aux_effort,
            },
        )


def test_upgrade_moves_efforts_to_endpoints_and_drops_the_overrides(
    owner_engine: Engine,
) -> None:
    module = _module()
    assert module.down_revision == "b5d1e9a3c7f2"
    collector = _Collector()
    logger = logging.getLogger("alembic.runtime.migration")
    logger.addHandler(collector)
    try:
        with owner_engine.connect() as connection:
            transaction = connection.begin()
            try:
                context = MigrationContext.configure(connection)
                with Operations.context(context):
                    module.downgrade()
                    assert set(OVERRIDE_COLUMNS) <= _columns(connection, "app_user")
                    assert "verified_at" not in _columns(connection, "chat_provider_config")
                    _seed(connection)

                    module.upgrade()

                    efforts = dict(
                        connection.execute(
                            text(
                                "SELECT id, reasoning_effort FROM chat_provider_config "
                                "WHERE id IN (901, 902, 903)"
                            )
                        ).all()
                    )
                    endpoint_count = connection.execute(
                        text("SELECT count(*) FROM chat_provider_config")
                    ).scalar_one()
                    assignments = dict(
                        connection.execute(
                            text(
                                "SELECT id, chat_provider_config_id FROM app_user "
                                "WHERE id BETWEEN 9002 AND 9006"
                            )
                        ).all()
                    )
                    upgraded_columns = _columns(connection, "app_user")
                    verified = connection.execute(
                        text("SELECT count(*) FROM chat_provider_config WHERE verified_at IS NULL")
                    ).scalar_one()

                    module.downgrade()
                    restored = connection.execute(
                        text(
                            "SELECT chat_model, chat_reasoning_effort "
                            "FROM app_user WHERE id = 9002"
                        )
                    ).one()
            finally:
                transaction.rollback()
    finally:
        logger.removeHandler(collector)

    # Two "high" against one "max": the most common primary effort wins.
    assert efforts[901] == "high"
    # The only primary vote on the Anthropic endpoint is "medium".
    assert efforts[902] == "medium"
    # An endpoint that already had an effort keeps it.
    assert efforts[903] == "max"
    # No endpoint is created and every account keeps its endpoint ids.
    assert endpoint_count == 3
    assert assignments == {9002: 901, 9003: 901, 9004: 901, 9005: 902, 9006: 903}
    assert not set(OVERRIDE_COLUMNS) & upgraded_columns
    assert verified == 3
    # The downgrade restores the columns as NULL ("follow the endpoint").
    assert tuple(restored) == (None, None)

    log = "\n".join(collector.messages)
    assert "endpoint id=901" in log and "disagree" in log and "high=2, max=1" in log
    assert "account id=9004 slot=primary: effort override 'max'" in log
    assert "account id=9005 slot=primary: model override 'claude-sonnet-5-5'" in log
    assert "account id=9006 slot=primary: effort override 'low'" in log
    assert "sk-" not in log
