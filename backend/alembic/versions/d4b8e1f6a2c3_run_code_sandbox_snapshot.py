"""run_code: paused programs' dumps and program steps in the transcript

Revision ID: d4b8e1f6a2c3
Revises: c7a4e2f9b1d6
Create Date: 2026-12-19 23:00:00.000000

The agent's one tool, ``run_code``, runs Python in a Monty sandbox.

* ``agent_approval.sandbox_snapshot`` (bytea, nullable): a nested call that
  needs the person's approval suspends the program; its interpreter dump is
  stored on the pending approval and restored in a fresh sandbox when the
  person decides, so the pause survives a restart like every approval. The
  row is owner-only under the existing RLS policy and grants, so no policy
  changes. The dump is cleared when the approval is resolved or expires.
* ``ck_agent_entry_tool_result_call_id`` also admits a program step: a
  ``pi.tool-result`` with an empty ``model`` (the provider never receives it)
  whose ``data`` names its ``run_code`` call (``parent_call_id``).

Downgrade turns each program step into an orphan tool message (its own
``data.call_id``, empty content), which context replay already drops, so the
narrower constraint holds again and the transcript keeps its rows; then it
drops the column (a program still waiting then fails as an orphaned approval
would). The data step needs a migration role that bypasses RLS, as the
deployment's superuser login does.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4b8e1f6a2c3"
down_revision: str | None = "c7a4e2f9b1d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_agent_entry_tool_result_call_id"
_OLD_RULE = "kind <> 'pi.tool-result' OR model->0->>'tool_call_id' IS NOT NULL"
_NEW_RULE = (
    "kind <> 'pi.tool-result' OR model->0->>'tool_call_id' IS NOT NULL "
    "OR (model = '[]'::jsonb AND data->>'parent_call_id' IS NOT NULL)"
)


def upgrade() -> None:
    op.add_column(
        "agent_approval",
        sa.Column("sandbox_snapshot", sa.LargeBinary(), nullable=True),
    )
    op.drop_constraint(op.f(_CONSTRAINT), "agent_entry", type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), "agent_entry", _NEW_RULE)


def downgrade() -> None:
    op.execute(
        "UPDATE agent_entry SET model = jsonb_build_array(jsonb_build_object("
        "'role', 'tool', 'tool_call_id', "
        "coalesce(data->>'call_id', data->>'parent_call_id'), 'content', '')) "
        "WHERE kind = 'pi.tool-result' AND model = '[]'::jsonb "
        "AND data->>'parent_call_id' IS NOT NULL"
    )
    op.drop_constraint(op.f(_CONSTRAINT), "agent_entry", type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), "agent_entry", _OLD_RULE)
    op.drop_column("agent_approval", "sandbox_snapshot")
