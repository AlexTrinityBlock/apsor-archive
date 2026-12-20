"""agent schedules: standing instructions the agent carries out at set times

Revision ID: b8e3d6f1a9c4
Revises: d4b8e1f6a2c3
Create Date: 2026-12-20 12:00:00.000000

- ``agent_schedule`` (private) holds one account's schedules: name,
  instruction, recurrence preset (``daily`` | ``weekdays`` | ``weekly`` |
  ``interval``), IANA time zone, the per-schedule Google opt-in, the
  schedule's conversation (owner-safe composite foreign key, ``SET NULL`` when
  the conversation row goes), ``next_run_at``, a one-off ``run_now_requested_at``,
  a short ``history`` of recent firings, and the dispatcher's lease columns.
  Forced owner-only RLS (``agent_schedule_owner``), grants for ``apsor_app``,
  and ``user_id`` cascades from ``app_user`` (account hard delete).
- ``agent_run`` admits ``origin = 'schedule'`` and gains ``schedule_id``
  (composite foreign key to the schedule, ``SET NULL`` when it is deleted).
- ``agent_approval`` gains ``expired_reason`` (``newer_run`` |
  ``schedule_deleted``), so an approval a schedule expired can say why.

Downgrade drops the table and the columns; runs a schedule started keep
their transcript and become ``origin = 'user'`` (the data step needs a
migration role that bypasses RLS, as the deployment's superuser login does).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b8e3d6f1a9c4"
down_revision: str | None = "d4b8e1f6a2c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"


def upgrade() -> None:
    op.create_table(
        "agent_schedule",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("recurrence", sa.String(length=16), nullable=False),
        sa.Column("time_of_day", sa.Time(), nullable=True),
        sa.Column("weekdays", sa.SmallInteger(), nullable=True),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("time_zone", sa.String(length=64), nullable=False),
        sa.Column("locale", sa.String(length=8), server_default="en", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "allow_mail_calendar_writes",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("conversation_id", sa.BigInteger(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "anchor_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("run_now_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "history",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("attempt_token", sa.String(length=36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "recurrence IN ('daily', 'weekdays', 'weekly', 'interval')",
            name=op.f("ck_agent_schedule_recurrence_valid"),
        ),
        sa.CheckConstraint(
            "(recurrence IN ('daily', 'weekdays') AND time_of_day IS NOT NULL "
            "AND weekdays IS NULL AND interval_minutes IS NULL) "
            "OR (recurrence = 'weekly' AND time_of_day IS NOT NULL "
            "AND weekdays BETWEEN 1 AND 127 AND interval_minutes IS NULL) "
            "OR (recurrence = 'interval' AND time_of_day IS NULL "
            "AND weekdays IS NULL AND interval_minutes BETWEEN 5 AND 1440)",
            name=op.f("ck_agent_schedule_recurrence_fields"),
        ),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 120",
            name=op.f("ck_agent_schedule_name_length"),
        ),
        sa.CheckConstraint(
            "char_length(instruction) BETWEEN 1 AND 4000",
            name=op.f("ck_agent_schedule_instruction_length"),
        ),
        sa.CheckConstraint(
            "char_length(time_zone) BETWEEN 1 AND 64",
            name=op.f("ck_agent_schedule_time_zone_length"),
        ),
        sa.CheckConstraint(
            "locale IN ('en', 'zh-TW', 'zh-CN')",
            name=op.f("ck_agent_schedule_locale_valid"),
        ),
        sa.CheckConstraint(
            "enabled = (next_run_at IS NOT NULL)",
            name=op.f("ck_agent_schedule_next_run_when_enabled"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_agent_schedule_user_id_app_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_agent_schedule_conversation_user",
            ondelete="SET NULL (conversation_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_schedule")),
        sa.UniqueConstraint("id", "user_id", name="uq_agent_schedule_id_user_id"),
    )
    op.create_index(
        "ix_agent_schedule_due",
        "agent_schedule",
        ["next_run_at"],
        postgresql_where=sa.text("enabled"),
    )
    op.create_index(
        "ix_agent_schedule_run_now",
        "agent_schedule",
        ["run_now_requested_at"],
        postgresql_where=sa.text("run_now_requested_at IS NOT NULL"),
    )
    op.create_index("ix_agent_schedule_user_id", "agent_schedule", ["user_id", "id"])
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_schedule TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE agent_schedule_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE agent_schedule ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent_schedule FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY agent_schedule_owner ON agent_schedule "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )

    op.add_column("agent_run", sa.Column("schedule_id", sa.BigInteger(), nullable=True))
    op.drop_constraint(op.f("ck_agent_run_origin_valid"), "agent_run", type_="check")
    op.create_check_constraint(
        op.f("ck_agent_run_origin_valid"),
        "agent_run",
        "origin IN ('user', 'wakeup', 'schedule')",
    )
    op.create_check_constraint(
        op.f("ck_agent_run_schedule_origin"),
        "agent_run",
        "schedule_id IS NULL OR origin = 'schedule'",
    )
    op.create_foreign_key(
        "fk_agent_run_schedule_user",
        "agent_run",
        "agent_schedule",
        ["schedule_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (schedule_id)",
    )

    op.add_column(
        "agent_approval", sa.Column("expired_reason", sa.String(length=32), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_agent_approval_expired_reason_valid"),
        "agent_approval",
        "expired_reason IS NULL OR expired_reason IN ('newer_run', 'schedule_deleted')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_agent_approval_expired_reason_valid"), "agent_approval", type_="check"
    )
    op.drop_column("agent_approval", "expired_reason")

    op.drop_constraint("fk_agent_run_schedule_user", "agent_run", type_="foreignkey")
    op.drop_constraint(op.f("ck_agent_run_schedule_origin"), "agent_run", type_="check")
    op.drop_constraint(op.f("ck_agent_run_origin_valid"), "agent_run", type_="check")
    op.execute("UPDATE agent_run SET origin = 'user' WHERE origin = 'schedule'")
    op.create_check_constraint(
        op.f("ck_agent_run_origin_valid"), "agent_run", "origin IN ('user', 'wakeup')"
    )
    op.drop_column("agent_run", "schedule_id")

    op.execute("DROP POLICY IF EXISTS agent_schedule_owner ON agent_schedule")
    op.drop_index("ix_agent_schedule_user_id", table_name="agent_schedule")
    op.drop_index("ix_agent_schedule_run_now", table_name="agent_schedule")
    op.drop_index("ix_agent_schedule_due", table_name="agent_schedule")
    op.drop_table("agent_schedule")
