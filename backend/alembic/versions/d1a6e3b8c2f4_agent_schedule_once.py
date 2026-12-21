"""agent schedules: a one-time preset

Revision ID: d1a6e3b8c2f4
Revises: c4d7e2a9f1b3
Create Date: 2026-12-21 00:30:00.000000

``recurrence = 'once'`` fires a single time, at ``time_of_day`` on the local
date ``run_date`` in the schedule's ``time_zone``; after that firing the
schedule switches itself off (``enabled = false``, ``next_run_at = NULL``) and
stays on the Schedules page with its conversation and history. ``run_date`` is
set only for ``once``.

Downgrade removes one-time schedules (there is no older preset that can hold
one) before it restores the previous constraints.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d1a6e3b8c2f4"
down_revision: str | None = "c4d7e2a9f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_VALID = "recurrence IN ('daily', 'weekdays', 'weekly', 'interval')"
NEW_VALID = "recurrence IN ('daily', 'weekdays', 'weekly', 'interval', 'once')"
OLD_FIELDS = (
    "(recurrence IN ('daily', 'weekdays') AND time_of_day IS NOT NULL "
    "AND weekdays IS NULL AND interval_minutes IS NULL) "
    "OR (recurrence = 'weekly' AND time_of_day IS NOT NULL "
    "AND weekdays BETWEEN 1 AND 127 AND interval_minutes IS NULL) "
    "OR (recurrence = 'interval' AND time_of_day IS NULL "
    "AND weekdays IS NULL AND interval_minutes BETWEEN 5 AND 1440)"
)
NEW_FIELDS = (
    "(recurrence IN ('daily', 'weekdays') AND time_of_day IS NOT NULL "
    "AND weekdays IS NULL AND interval_minutes IS NULL AND run_date IS NULL) "
    "OR (recurrence = 'weekly' AND time_of_day IS NOT NULL "
    "AND weekdays BETWEEN 1 AND 127 AND interval_minutes IS NULL AND run_date IS NULL) "
    "OR (recurrence = 'interval' AND time_of_day IS NULL "
    "AND weekdays IS NULL AND interval_minutes BETWEEN 5 AND 1440 AND run_date IS NULL) "
    "OR (recurrence = 'once' AND time_of_day IS NOT NULL "
    "AND weekdays IS NULL AND interval_minutes IS NULL AND run_date IS NOT NULL)"
)


def _replace_checks(valid: str, fields: str) -> None:
    op.drop_constraint(op.f("ck_agent_schedule_recurrence_fields"), "agent_schedule", type_="check")
    op.drop_constraint(op.f("ck_agent_schedule_recurrence_valid"), "agent_schedule", type_="check")
    op.create_check_constraint(op.f("ck_agent_schedule_recurrence_valid"), "agent_schedule", valid)
    op.create_check_constraint(
        op.f("ck_agent_schedule_recurrence_fields"), "agent_schedule", fields
    )


def upgrade() -> None:
    op.add_column("agent_schedule", sa.Column("run_date", sa.Date(), nullable=True))
    _replace_checks(NEW_VALID, NEW_FIELDS)


def downgrade() -> None:
    op.execute("DELETE FROM agent_schedule WHERE recurrence = 'once'")
    _replace_checks(OLD_VALID, OLD_FIELDS)
    op.drop_column("agent_schedule", "run_date")
