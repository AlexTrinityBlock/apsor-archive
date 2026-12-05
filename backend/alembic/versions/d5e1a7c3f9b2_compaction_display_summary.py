"""compaction display summary target and full-summary parts

Revision ID: d5e1a7c3f9b2
Revises: ab899b4b0a17
Create Date: 2026-12-05 12:00:00.000000

``agent_config`` gains ``compaction_display_summary_chars`` (2,000-40,000,
default 15,000): the soft target of the display summary a model-written
compaction shows in context. A longer model summary is no longer cut from the
tail; it is kept whole as the full summary, stored in parts as the new
``pi.full-summary`` transcript entries, and the display summary keeps the
protected sections whole and points to the parts by id.

``compaction_budget_chars`` and ``compaction_last_user_percent`` keep their
values and meaning for the latest request and the request log, so every row
keeps the same caps for those; the summary share of that budget now bounds
only the deterministic fallback summary. Every row takes the new 15,000
default.

The downgrade drops the column and removes the ``pi.full-summary`` entries and
their history windows, because the former kind CHECK cannot describe them; the
display summaries they belonged to stay, so nothing a context replays changes.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d5e1a7c3f9b2"
down_revision: str | Sequence[str] | None = "ab899b4b0a17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KIND_VALID = (
    "kind IN ('pi.user', 'pi.assistant', 'pi.tool-result', "
    "'pi.page-context', 'pi.system', 'pi.reset', 'pi.compaction', "
    "'pi.full-summary', 'ui.notice')"
)
_OLD_KIND_VALID = (
    "kind IN ('pi.user', 'pi.assistant', 'pi.tool-result', "
    "'pi.page-context', 'pi.system', 'pi.reset', 'pi.compaction', "
    "'ui.notice')"
)


def upgrade() -> None:
    """Add the display-summary target and allow full-summary entries."""
    op.add_column(
        "agent_config",
        sa.Column(
            "compaction_display_summary_chars",
            sa.Integer(),
            server_default=sa.text("15000"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_agent_config_compaction_display_summary_chars_range"),
        "agent_config",
        "compaction_display_summary_chars BETWEEN 2000 AND 40000",
    )
    op.drop_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", type_="check")
    op.create_check_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", _KIND_VALID)


def downgrade() -> None:
    """Drop the target and the full-summary entries the old CHECK rejects."""
    # chunk_ngram has an ON DELETE CASCADE foreign key to chunk.
    op.execute(
        "DELETE FROM chunk WHERE source_kind = 'history' AND source_id IN "
        "(SELECT id FROM agent_entry WHERE kind = 'pi.full-summary')"
    )
    op.execute("DELETE FROM agent_entry WHERE kind = 'pi.full-summary'")
    op.drop_constraint(op.f("ck_agent_entry_kind_valid"), "agent_entry", type_="check")
    op.create_check_constraint(
        op.f("ck_agent_entry_kind_valid"), "agent_entry", _OLD_KIND_VALID
    )
    op.drop_constraint(
        op.f("ck_agent_config_compaction_display_summary_chars_range"),
        "agent_config",
        type_="check",
    )
    op.drop_column("agent_config", "compaction_display_summary_chars")
