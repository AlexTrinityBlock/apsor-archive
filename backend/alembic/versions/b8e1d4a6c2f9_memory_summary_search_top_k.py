"""memory and summary search top-k on file_index_config

Revision ID: b8e1d4a6c2f9
Revises: a4c9e2f7b1d8
Create Date: 2026-12-06 15:00:00.000000

Root can now choose how many memories and how many summaries a search keeps
from the top of the RRF order, like ``file_search_top_k`` for files. Both
default to 30 and accept 1-30. They are retrieval settings only, so no stored
chunk changes.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8e1d4a6c2f9"
down_revision: str | Sequence[str] | None = "a4c9e2f7b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("memory_search_top_k", "summary_search_top_k")


def upgrade() -> None:
    for column in _COLUMNS:
        op.add_column(
            "file_index_config",
            sa.Column(column, sa.Integer(), nullable=False, server_default=sa.text("30")),
        )
        op.create_check_constraint(
            op.f(f"ck_file_index_config_{column}_range"),
            "file_index_config",
            f"{column} BETWEEN 1 AND 30",
        )


def downgrade() -> None:
    for column in reversed(_COLUMNS):
        op.drop_constraint(
            op.f(f"ck_file_index_config_{column}_range"), "file_index_config", type_="check"
        )
        op.drop_column("file_index_config", column)
