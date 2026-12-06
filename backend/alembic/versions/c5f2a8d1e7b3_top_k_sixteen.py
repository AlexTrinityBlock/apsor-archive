"""default search top-k 16 for files, memories, and summaries

Revision ID: c5f2a8d1e7b3
Revises: b8e1d4a6c2f9
Create Date: 2026-12-06 16:00:00.000000

A judged evaluation chose 16 results per kind as the default. The precise
preset now keeps 16 file passages (balanced keeps 8), and the memory and
summary limits default to 16. A stored row that still holds the old defaults
(precise with 30 file passages, or 30 memories / summaries) moves to 16; a
value root chose deliberately is kept.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c5f2a8d1e7b3"
down_revision: str | Sequence[str] | None = "b8e1d4a6c2f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE file_index_config SET file_search_top_k = 16 "
        "WHERE preset = 'precise' AND file_search_top_k = 30"
    )
    for column in ("memory_search_top_k", "summary_search_top_k"):
        op.execute(f"UPDATE file_index_config SET {column} = 16 WHERE {column} = 30")
        op.alter_column("file_index_config", column, server_default="16")


def downgrade() -> None:
    op.execute(
        "UPDATE file_index_config SET file_search_top_k = 30 "
        "WHERE preset = 'precise' AND file_search_top_k = 16"
    )
    for column in ("memory_search_top_k", "summary_search_top_k"):
        op.execute(f"UPDATE file_index_config SET {column} = 30 WHERE {column} = 16")
        op.alter_column("file_index_config", column, server_default="30")
