"""chunk character ranges and the reserved file id of a text job

Revision ID: a3d7e1c9b5f2
Revises: e6b2d9f4a8c1
Create Date: 2026-12-05 22:00:00.000000

Every chunk can now record where it sits in the text it was cut from:
``chunk.char_start`` / ``chunk.char_end``, the half-open character range of the
normalized document text (both NULL when unknown). ``read_file`` shows each
chunk as "chunk 3/12 · chars 4,001–6,000 of 23,456".

Existing rows keep NULL: the range of an older file's chunk is derived at read
time from that file's stored chunks, so this revision reads no archive content
and needs no data step on a forced-RLS table. Re-indexed and new files store
their ranges.

``file_ingest_job.target_file_id`` is the ``file.id`` a text job reserves from
the file identity sequence when it is enqueued; the worker inserts the version
it publishes with exactly that id. ``text_edit`` returns it at once, so the
agent can ``read_file`` a file it just created before the worker has indexed
it, and the same id keeps working afterwards. It has no foreign key because
the row does not exist yet; a partial unique index keeps one job per id.
Existing jobs keep NULL and publish under a fresh id as before.

RLS policies are table-level and unchanged; the new columns inherit them and
the existing ``apsor_app`` grants (including the file id sequence).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a3d7e1c9b5f2"
down_revision: str | Sequence[str] | None = "e6b2d9f4a8c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chunk", sa.Column("char_start", sa.Integer(), nullable=True))
    op.add_column("chunk", sa.Column("char_end", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_chunk_char_range_valid"),
        "chunk",
        "(char_start IS NULL AND char_end IS NULL) OR "
        "(char_start IS NOT NULL AND char_end IS NOT NULL "
        "AND char_start >= 0 AND char_start < char_end)",
    )

    op.add_column(
        "file_ingest_job",
        sa.Column("target_file_id", sa.BigInteger(), nullable=True),
    )
    op.create_index(
        "uq_file_ingest_job_target_file_id",
        "file_ingest_job",
        ["user_id", "target_file_id"],
        unique=True,
        postgresql_where=sa.text("target_file_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_file_ingest_job_target_file_id", table_name="file_ingest_job")
    op.drop_column("file_ingest_job", "target_file_id")

    op.drop_constraint(op.f("ck_chunk_char_range_valid"), "chunk", type_="check")
    op.drop_column("chunk", "char_end")
    op.drop_column("chunk", "char_start")
