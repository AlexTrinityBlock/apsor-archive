"""chunk page numbers, the file page-index stamp, and page re-ingest jobs

Revision ID: e4b7c2a9f1d3
Revises: d8f3b6a1c4e7
Create Date: 2026-12-03 10:00:00.000000

Every file chunk can now record the pages of the original document its text
came from: ``chunk.page_start`` / ``chunk.page_end`` (1-based, inclusive, both
NULL when the format has no pages or the chunk could not be located).

``file.page_index_version`` records the page mapper version a file version's
chunks were cut with; NULL means the chunks predate page numbers. The
``apsor-archive reindex-pages`` command re-ingests current PDF, DOCX, and PPTX
files whose stamp is NULL through the ordinary durable re-ingest job, so this
revision enqueues nothing and reads no archive content.

``file_ingest_job.reingest_mode`` says why a re-ingest job runs: ``vision``
(the owner's explicit re-ingest, which forces the vision pass) or ``pages``
(the page re-index, extracted like a fresh upload). It is set only on
re-ingest jobs. Existing re-ingest rows keep NULL, which the worker reads as
``vision``; that avoids a data step on a forced-RLS table.

RLS policies are table-level and unchanged; the new columns inherit them and
the existing ``apsor_app`` grants.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e4b7c2a9f1d3"
down_revision: str | Sequence[str] | None = "d8f3b6a1c4e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chunk", sa.Column("page_start", sa.Integer(), nullable=True))
    op.add_column("chunk", sa.Column("page_end", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_chunk_page_range_valid"),
        "chunk",
        "(page_start IS NULL AND page_end IS NULL) OR "
        "(page_start IS NOT NULL AND page_end IS NOT NULL "
        "AND page_start >= 1 AND page_start <= page_end)",
    )

    op.add_column("file", sa.Column("page_index_version", sa.SmallInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_file_page_index_version_positive"),
        "file",
        "page_index_version IS NULL OR page_index_version >= 1",
    )

    op.add_column(
        "file_ingest_job",
        sa.Column("reingest_mode", sa.String(length=16), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_file_ingest_job_reingest_mode_reingest_only"),
        "file_ingest_job",
        "reingest_mode IS NULL OR source_kind = 'reingest'",
    )
    op.create_check_constraint(
        op.f("ck_file_ingest_job_reingest_mode_valid"),
        "file_ingest_job",
        "reingest_mode IS NULL OR reingest_mode IN ('vision', 'pages')",
    )


def downgrade() -> None:
    # Page re-index jobs have no meaning before this revision; the explicit
    # vision re-ingest rows stay and lose only their mode. Like the f7a3c2d9e1b4
    # downgrade, this delete needs a migration role that bypasses RLS to see
    # every account's rows.
    op.execute("DELETE FROM file_ingest_job WHERE reingest_mode = 'pages'")
    op.drop_constraint(
        op.f("ck_file_ingest_job_reingest_mode_valid"),
        "file_ingest_job",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_file_ingest_job_reingest_mode_reingest_only"),
        "file_ingest_job",
        type_="check",
    )
    op.drop_column("file_ingest_job", "reingest_mode")

    op.drop_constraint(
        op.f("ck_file_page_index_version_positive"),
        "file",
        type_="check",
    )
    op.drop_column("file", "page_index_version")

    op.drop_constraint(op.f("ck_chunk_page_range_valid"), "chunk", type_="check")
    op.drop_column("chunk", "page_end")
    op.drop_column("chunk", "page_start")
