"""agent config: the schedule instruction limit

Revision ID: f3a8d1c6b2e9
Revises: e5b2c9d4a7f1
Create Date: 2026-12-24 00:00:00.000000

``agent_config.schedule_instruction_max_chars`` is the longest instruction a
schedule may be saved with, root-editable in Settings between 1,000 and
100,000 characters (default 10,000). ``agent_schedule.instruction`` keeps only
the 100,000-character hard cap in the database; the stored limit is checked
when a schedule is created or its instruction changes, so lowering it never
changes or stops an existing schedule.

The downgrade restores the old 4,000-character constraint. It refuses, and
changes nothing, while a schedule holds a longer instruction: truncating the
person's text is not acceptable, and a ``NOT VALID`` constraint would still
fail every later update of that row (the dispatcher advancing
``next_run_at``). Shorten those schedules first.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f3a8d1c6b2e9"
down_revision: str | None = "e5b2c9d4a7f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_CHARS = 10_000
MIN_CHARS = 1_000
HARD_MAX_CHARS = 100_000
OLD_MAX_CHARS = 4_000


def upgrade() -> None:
    op.add_column(
        "agent_config",
        sa.Column(
            "schedule_instruction_max_chars",
            sa.Integer(),
            nullable=False,
            server_default=sa.text(str(DEFAULT_CHARS)),
        ),
    )
    op.create_check_constraint(
        op.f("ck_agent_config_schedule_instruction_max_chars_range"),
        "agent_config",
        f"schedule_instruction_max_chars BETWEEN {MIN_CHARS} AND {HARD_MAX_CHARS}",
    )
    op.drop_constraint(
        op.f("ck_agent_schedule_instruction_length"), "agent_schedule", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_agent_schedule_instruction_length"),
        "agent_schedule",
        f"char_length(instruction) BETWEEN 1 AND {HARD_MAX_CHARS}",
    )


def downgrade() -> None:
    # A migration role that bypasses RLS (the deployment's superuser login)
    # counts every account's schedules here. Under one that does not, the
    # count sees none, and adding the constraint below still refuses a longer
    # row, because a check constraint is validated against every row.
    too_long = (
        op.get_bind()
        .execute(
            sa.text("SELECT count(*) FROM agent_schedule WHERE char_length(instruction) > :limit"),
            {"limit": OLD_MAX_CHARS},
        )
        .scalar_one()
    )
    if too_long:
        raise RuntimeError(
            f"{too_long} schedule(s) have an instruction over {OLD_MAX_CHARS} characters; "
            "shorten them before downgrading (instructions are never truncated)."
        )
    op.drop_constraint(
        op.f("ck_agent_schedule_instruction_length"), "agent_schedule", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_agent_schedule_instruction_length"),
        "agent_schedule",
        f"char_length(instruction) BETWEEN 1 AND {OLD_MAX_CHARS}",
    )
    op.drop_constraint(
        op.f("ck_agent_config_schedule_instruction_max_chars_range"),
        "agent_config",
        type_="check",
    )
    op.drop_column("agent_config", "schedule_instruction_max_chars")
