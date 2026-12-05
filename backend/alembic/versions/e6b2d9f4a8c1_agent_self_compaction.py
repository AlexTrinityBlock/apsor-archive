"""agent self-compaction: compaction request entries and the trigger share

Revision ID: e6b2d9f4a8c1
Revises: c4e8a2f6b9d1
Create Date: 2026-12-05 20:00:00.000000

The separate auxiliary-model compaction summariser is gone: when the context
nears its limit the main agent is asked, in its own conversation, to write its
own handoff note. The request is stored as the new ``pi.compaction-request``
transcript entry (a user-role message the system appends), so the kind CHECK
grows by one value.

``agent_config`` gains ``compaction_trigger_percent`` (50-95, default 80): the
share of the compaction threshold at which the agent is asked, so the
compaction turn still has room for its tool results and the note before the
threshold itself. Every row takes the default.

``agent_run`` gains ``purpose`` (``message`` or ``compaction``, default
``message``): a manual compaction runs as its own streamed run, and Retry
looks past such runs to the newest message run.

The downgrade drops the column and removes the ``pi.compaction-request``
entries, because the former kind CHECK cannot describe them. The compaction
boundaries that followed them stay, so nothing a context replays from a
boundary on changes; a run that still points at a removed request entry has
its ``last_entry_id`` cleared by the foreign key.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e6b2d9f4a8c1"
down_revision: str | Sequence[str] | None = "c4e8a2f6b9d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KIND_VALID = (
    "kind IN ('pi.user', 'pi.assistant', 'pi.tool-result', "
    "'pi.page-context', 'pi.system', 'pi.reset', 'pi.compaction', "
    "'pi.full-summary', 'pi.compaction-request', 'ui.notice')"
)
_OLD_KIND_VALID = (
    "kind IN ('pi.user', 'pi.assistant', 'pi.tool-result', "
    "'pi.page-context', 'pi.system', 'pi.reset', 'pi.compaction', "
    "'pi.full-summary', 'ui.notice')"
)


def upgrade() -> None:
    """Allow compaction-request entries and add the trigger share."""
    op.add_column(
        "agent_config",
        sa.Column(
            "compaction_trigger_percent",
            sa.Integer(),
            server_default=sa.text("80"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_agent_config_compaction_trigger_percent_range"),
        "agent_config",
        "compaction_trigger_percent BETWEEN 50 AND 95",
    )
    op.drop_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", type_="check")
    op.create_check_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", _KIND_VALID)
    op.add_column(
        "agent_run",
        sa.Column(
            "purpose",
            sa.String(length=16),
            server_default="message",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_agent_run_purpose_valid"),
        "agent_run",
        "purpose IN ('message', 'compaction')",
    )


def downgrade() -> None:
    """Drop the trigger share and the request entries the old CHECK rejects."""
    op.drop_constraint(op.f("ck_agent_run_purpose_valid"), "agent_run", type_="check")
    op.drop_column("agent_run", "purpose")
    op.execute("DELETE FROM agent_entry WHERE kind = 'pi.compaction-request'")
    op.drop_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", type_="check")
    op.create_check_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", _OLD_KIND_VALID)
    op.drop_constraint(
        op.f("ck_agent_config_compaction_trigger_percent_range"),
        "agent_config",
        type_="check",
    )
    op.drop_column("agent_config", "compaction_trigger_percent")
