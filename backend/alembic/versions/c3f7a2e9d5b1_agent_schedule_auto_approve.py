"""agent schedules: per-group Google opt-ins replace the single switch

Revision ID: c3f7a2e9d5b1
Revises: b8e3d6f1a9c4
Create Date: 2026-12-20 18:00:00.000000

``agent_schedule.allow_mail_calendar_writes`` (one boolean for all five
Google actions that ask) becomes ``auto_approve``, a text array naming each
granted action by its tool: ``gmail_send``, ``gmail_trash``,
``calendar_create_event``, ``calendar_update_event``, and
``calendar_delete_event``. A check constraint admits only those five names.

Upgrade maps true to all five and false to none. Downgrade maps any granted
action to true (the old switch could only grant all of them).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c3f7a2e9d5b1"
down_revision: str | None = "b8e3d6f1a9c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS = (
    "ARRAY['gmail_send', 'gmail_trash', 'calendar_create_event', "
    "'calendar_update_event', 'calendar_delete_event']::text[]"
)
GRANTS_CHECK = f"auto_approve <@ {GRANTS}"


def upgrade() -> None:
    op.add_column(
        "agent_schedule",
        sa.Column(
            "auto_approve",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.execute(
        f"UPDATE agent_schedule SET auto_approve = {GRANTS} WHERE allow_mail_calendar_writes"
    )
    op.create_check_constraint(
        op.f("ck_agent_schedule_auto_approve_valid"), "agent_schedule", GRANTS_CHECK
    )
    op.drop_column("agent_schedule", "allow_mail_calendar_writes")


def downgrade() -> None:
    op.add_column(
        "agent_schedule",
        sa.Column(
            "allow_mail_calendar_writes",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE agent_schedule SET allow_mail_calendar_writes = true "
        "WHERE cardinality(auto_approve) > 0"
    )
    op.drop_constraint(
        op.f("ck_agent_schedule_auto_approve_valid"), "agent_schedule", type_="check"
    )
    op.drop_column("agent_schedule", "auto_approve")
