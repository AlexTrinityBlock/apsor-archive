"""optional backup chat endpoint per account slot

Revision ID: c7e2a9d4f1b8
Revises: e4b7c2a9f1d3
Create Date: 2026-12-03 18:00:00.000000

Each account slot (primary agent chat and auxiliary background work) may now
name one explicit backup endpoint: six nullable ``app_user`` columns
(``chat_backup_*`` and ``aux_backup_*``: endpoint row id, free-text model, and
effort), two ``ON DELETE SET NULL`` foreign keys into ``chat_provider_config``,
and four length CHECKs matching the primary columns. When the slot's primary
endpoint times out, fails at the transport level, returns any non-2xx status,
or returns a malformed or empty response before output reached the user, the
call switches to the backup immediately.

No data step runs: every existing account starts without a backup and keeps
its exact current behaviour. ``app_user`` stays outside row-level security, so
no policy or grant changes. Downgrade drops the six columns and therefore
discards every configured backup; the primary assignments are untouched.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c7e2a9d4f1b8"
down_revision: str | Sequence[str] | None = "e4b7c2a9f1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("chat_backup_provider_config_id", sa.BigInteger()),
    ("chat_backup_model", sa.String(length=128)),
    ("chat_backup_reasoning_effort", sa.String(length=32)),
    ("aux_backup_provider_config_id", sa.BigInteger()),
    ("aux_backup_model", sa.String(length=128)),
    ("aux_backup_reasoning_effort", sa.String(length=32)),
)

_FOREIGN_KEYS = (
    (
        "fk_app_user_chat_backup_provider_config_id_chat_provider_config",
        "chat_backup_provider_config_id",
    ),
    (
        "fk_app_user_aux_backup_provider_config_id_chat_provider_config",
        "aux_backup_provider_config_id",
    ),
)

_CHECKS = (
    (
        "chat_backup_model_length",
        "chat_backup_model IS NULL OR char_length(chat_backup_model) BETWEEN 1 AND 128",
    ),
    (
        "aux_backup_model_length",
        "aux_backup_model IS NULL OR char_length(aux_backup_model) BETWEEN 1 AND 128",
    ),
    (
        "chat_backup_effort_length",
        "chat_backup_reasoning_effort IS NULL "
        "OR char_length(chat_backup_reasoning_effort) BETWEEN 1 AND 32",
    ),
    (
        "aux_backup_effort_length",
        "aux_backup_reasoning_effort IS NULL "
        "OR char_length(aux_backup_reasoning_effort) BETWEEN 1 AND 32",
    ),
)


def upgrade() -> None:
    for name, column_type in _COLUMNS:
        op.add_column("app_user", sa.Column(name, column_type, nullable=True))
    for constraint, column in _FOREIGN_KEYS:
        op.create_foreign_key(
            op.f(constraint),
            "app_user",
            "chat_provider_config",
            [column],
            ["id"],
            ondelete="SET NULL",
        )
    for suffix, clause in _CHECKS:
        op.create_check_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", clause)


def downgrade() -> None:
    for suffix, _clause in reversed(_CHECKS):
        op.drop_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", type_="check")
    for constraint, _column in reversed(_FOREIGN_KEYS):
        op.drop_constraint(op.f(constraint), "app_user", type_="foreignkey")
    for name, _column_type in reversed(_COLUMNS):
        op.drop_column("app_user", name)
