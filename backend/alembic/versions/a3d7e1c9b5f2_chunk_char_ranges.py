"""chunk character ranges, reserved text-job file ids, and the job lease fence

Revision ID: a3d7e1c9b5f2
Revises: c3f7a9d2e5b8
Create Date: 2026-12-05 22:00:00.000000

Every chunk can now record where it sits in the text it was cut from:
``chunk.char_start`` / ``chunk.char_end``, a half-open character range (both
NULL when unknown). For a plain-text file the offsets index the decoded stored
original, so ``read_file`` shows the exact original slice. Existing rows keep
NULL; the worker's range backfill fills them later in each owner's session,
so this revision reads no archive content.

``file_ingest_job.target_file_id`` is the ``file.id`` a text job reserves from
the file identity sequence when it is enqueued; the worker inserts the version
it publishes with exactly that id, so ``text_edit`` can return it at once. It
has no foreign key because the row does not exist yet; a partial unique index
keeps one job per id. ``file_ingest_job.chunk_profile`` snapshots the index
profile at enqueue time, so the chunk numbers shown before indexing are the
numbers stored.

``file_ingest_job.attempt_token`` is a fresh token per claim, the lease fence:
a worker attempt writes only while the job still carries its token.
``file.staging_token`` marks a staged, never-published version with the token
of the attempt that staged it; publication clears it, and only a row that
still carries one may be discarded, so a retry or a stale worker never deletes
or publishes a version another run owns. Rows an in-flight job has staged at
upgrade time are marked ``legacy`` so recovery can still discard them.

RLS policies are table-level and unchanged; the new columns inherit them and
the existing ``apsor_app`` grants (including the file id sequence).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a3d7e1c9b5f2"
down_revision: str | Sequence[str] | None = "c3f7a9d2e5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chunk", sa.Column("char_start", sa.Integer(), nullable=True))
    op.add_column("chunk", sa.Column("char_end", sa.Integer(), nullable=True))
    # NOT VALID first, then VALIDATE: the constraint is added without the
    # full-table scan under ACCESS EXCLUSIVE, and the validation scan takes
    # only a SHARE UPDATE EXCLUSIVE lock (every existing row is NULL anyway).
    op.execute(
        "ALTER TABLE chunk ADD CONSTRAINT ck_chunk_char_range_valid CHECK ("
        "(char_start IS NULL AND char_end IS NULL) OR "
        "(char_start IS NOT NULL AND char_end IS NOT NULL "
        "AND char_start >= 0 AND char_start < char_end)) NOT VALID"
    )
    op.execute("ALTER TABLE chunk VALIDATE CONSTRAINT ck_chunk_char_range_valid")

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
    op.add_column(
        "file_ingest_job",
        sa.Column("chunk_profile", sa.String(length=48), nullable=True),
    )
    op.add_column(
        "file_ingest_job",
        sa.Column("attempt_token", sa.String(length=36), nullable=True),
    )
    op.add_column("file", sa.Column("staging_token", sa.String(length=36), nullable=True))
    op.execute(
        """
        UPDATE file
        SET staging_token = 'legacy'
        WHERE is_current = false
          AND id IN (
            SELECT file_id FROM file_ingest_job
            WHERE file_id IS NOT NULL
              AND status IN ('queued', 'parsing', 'chunking', 'embedding', 'summarizing')
          )
        """
    )


def downgrade() -> None:
    op.drop_column("file", "staging_token")
    op.drop_column("file_ingest_job", "attempt_token")
    op.drop_column("file_ingest_job", "chunk_profile")
    op.drop_index("uq_file_ingest_job_target_file_id", table_name="file_ingest_job")
    op.drop_column("file_ingest_job", "target_file_id")

    op.drop_constraint(op.f("ck_chunk_char_range_valid"), "chunk", type_="check")
    op.drop_column("chunk", "char_end")
    op.drop_column("chunk", "char_start")
