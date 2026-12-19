"""ingest jobs: durable contextual-retrieval progress

Revision ID: d6f2b9e4a1c8
Revises: a4d8f2c6e1b3
Create Date: 2026-12-19 15:00:00.000000

``file_ingest_job.chunks_contextualized`` keeps how many chunks contextual
retrieval has finished, next to ``chunks_total`` and ``chunks_embedded``. It
stays NULL when the step never runs (no auxiliary model, too many chunks), so a
URL download's progress card can tell "skipped" from "not started". The column
is nullable with no default; existing rows need no backfill. RLS and grants are
per table and already cover it.

Downgrade drops the check and the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d6f2b9e4a1c8"
down_revision: str | None = "a4d8f2c6e1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "file_ingest_job",
        sa.Column("chunks_contextualized", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_file_ingest_job_chunks_contextualized_non_negative"),
        "file_ingest_job",
        "chunks_contextualized IS NULL OR chunks_contextualized >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_file_ingest_job_chunks_contextualized_non_negative"),
        "file_ingest_job",
        type_="check",
    )
    op.drop_column("file_ingest_job", "chunks_contextualized")
