"""search top-k bounded by the candidate pool, not by 30

Revision ID: e3a7c9b5d2f1
Revises: c5f2a8d1e7b3
Create Date: 2026-12-06 17:00:00.000000

The upper bound of every result count is now the search candidate pool
(``search_candidate_limit``, default 256), checked by the settings service where
the pool size is known. The table keeps only the lower bound. Downgrade clamps
values above 30 back to 30 before restoring the old checks.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e3a7c9b5d2f1"
down_revision: str | Sequence[str] | None = "c5f2a8d1e7b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("file_search_top_k", "memory_search_top_k", "summary_search_top_k")


def upgrade() -> None:
    for column in COLUMNS:
        name = op.f(f"ck_file_index_config_{column}_range")
        op.drop_constraint(name, "file_index_config", type_="check")
        op.create_check_constraint(name, "file_index_config", f"{column} >= 1")


def downgrade() -> None:
    for column in COLUMNS:
        name = op.f(f"ck_file_index_config_{column}_range")
        op.drop_constraint(name, "file_index_config", type_="check")
        op.execute(f"UPDATE file_index_config SET {column} = 30 WHERE {column} > 30")
        op.create_check_constraint(name, "file_index_config", f"{column} BETWEEN 1 AND 30")
