"""compaction budget: one total plus the latest-request share

Revision ID: b7d3f9a2c5e8
Revises: a6c2e8f4d1b7
Create Date: 2026-12-01 18:00:00.000000

``agent_config`` replaces the two separate compaction caps
(``max_compaction_summary_chars`` and ``max_compaction_last_user_chars``) with
one character budget for the whole compaction entry
(``compaction_budget_chars``, 8,000-40,000, default 25,000) and the percent of
it kept verbatim for the latest user request
(``compaction_last_user_percent``, 10-70, default 40). The latest request
therefore defaults to 10,000 characters; of the remainder one third goes to the
earlier-request log and two thirds to the summary (5,000 and 10,000 by
default).

A row still holding the former defaults (6,000 / 4,000) takes the new
defaults. A row root customised keeps its latest-request cap as closely as the
new bounds allow: the budget becomes ``last + 1.5 * summary`` rounded to the
nearest 1,000 and clamped, and the share is the latest-request cap's percent of
that budget, clamped. The downgrade maps back the same way, restoring the
former defaults for a row at the new defaults. Stored ``pi.compaction``
entries are never rewritten; only new compactions use the new caps.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7d3f9a2c5e8"
down_revision: str | Sequence[str] | None = "a6c2e8f4d1b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the budget and share, carry custom caps over, drop the old caps."""
    op.add_column(
        "agent_config",
        sa.Column(
            "compaction_budget_chars",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("25000"),
        ),
    )
    op.add_column(
        "agent_config",
        sa.Column(
            "compaction_last_user_percent",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("40"),
        ),
    )
    op.execute(
        "UPDATE agent_config SET compaction_budget_chars = LEAST(40000, GREATEST(8000, "
        "ROUND((max_compaction_last_user_chars + 1.5 * max_compaction_summary_chars) "
        "/ 1000.0)::integer * 1000)) "
        "WHERE NOT (max_compaction_summary_chars = 6000 "
        "AND max_compaction_last_user_chars = 4000)"
    )
    op.execute(
        "UPDATE agent_config SET compaction_last_user_percent = LEAST(70, GREATEST(10, "
        "ROUND(max_compaction_last_user_chars * 100.0 / compaction_budget_chars)::integer)) "
        "WHERE NOT (max_compaction_summary_chars = 6000 "
        "AND max_compaction_last_user_chars = 4000)"
    )
    op.create_check_constraint(
        op.f("ck_agent_config_compaction_budget_chars_range"),
        "agent_config",
        "compaction_budget_chars BETWEEN 8000 AND 40000",
    )
    op.create_check_constraint(
        op.f("ck_agent_config_compaction_last_user_percent_range"),
        "agent_config",
        "compaction_last_user_percent BETWEEN 10 AND 70",
    )
    # Dropping a column drops its range CHECK with it.
    op.drop_column("agent_config", "max_compaction_summary_chars")
    op.drop_column("agent_config", "max_compaction_last_user_chars")


def downgrade() -> None:
    """Restore the two separate caps from the budget and share."""
    op.add_column(
        "agent_config",
        sa.Column(
            "max_compaction_summary_chars",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("6000"),
        ),
    )
    op.add_column(
        "agent_config",
        sa.Column(
            "max_compaction_last_user_chars",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("4000"),
        ),
    )
    op.execute(
        "UPDATE agent_config SET "
        "max_compaction_last_user_chars = LEAST(10000, GREATEST(500, "
        "compaction_budget_chars * compaction_last_user_percent / 100)), "
        "max_compaction_summary_chars = LEAST(20000, GREATEST(1000, "
        "(compaction_budget_chars - compaction_budget_chars "
        "* compaction_last_user_percent / 100) "
        "- (compaction_budget_chars - compaction_budget_chars "
        "* compaction_last_user_percent / 100) / 3)) "
        "WHERE NOT (compaction_budget_chars = 25000 "
        "AND compaction_last_user_percent = 40)"
    )
    op.create_check_constraint(
        op.f("ck_agent_config_max_compaction_summary_chars_range"),
        "agent_config",
        "max_compaction_summary_chars BETWEEN 1000 AND 20000",
    )
    op.create_check_constraint(
        op.f("ck_agent_config_max_compaction_last_user_chars_range"),
        "agent_config",
        "max_compaction_last_user_chars BETWEEN 500 AND 10000",
    )
    op.drop_column("agent_config", "compaction_budget_chars")
    op.drop_column("agent_config", "compaction_last_user_percent")
