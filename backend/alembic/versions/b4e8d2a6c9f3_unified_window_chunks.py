"""one chunk shape: 256/32-character windows for every indexed text

Revision ID: b4e8d2a6c9f3
Revises: e3a7c9b5d2f1
Create Date: 2026-12-06 20:00:00.000000

Every indexed text (files, memories, agent and story memories, past messages)
is now cut into the same fixed windows (``app.shared.text.windows``), so the
chunk shape is no longer configuration:

* ``file_index_config`` drops ``preset``, ``chunk_unit``, ``chunk_size``,
  ``chunk_overlap`` and their checks; it keeps only the three search result
  counts.
* ``file_index_rebuild_job`` drops ``target_profile`` (the target is always
  the window shape) and admits ``requested_by = 'system'``, the worker's
  automatic re-index of files cut before the windows.
* ``file_ingest_job`` drops ``chunk_profile`` (a job no longer snapshots a
  shape).

No chunk is touched here. Existing file and memory chunks stay current and
searchable; the dedicated worker's window re-index re-cuts them afterwards
(files through durable ``system`` rebuild jobs, memories one per transaction).

Downgrade restores the columns with the ``precise`` profile the archive
shipped with (256 estimated tokens, 32 overlap), turns ``system`` jobs into
``root`` ones, and stamps every job with that profile's key. Files already cut
into windows keep their ``windows:256:32:w1`` stamp, which the older code reads
as an unknown shape (out of date) until a rebuild.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b4e8d2a6c9f3"
down_revision: str | Sequence[str] | None = "e3a7c9b5d2f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The profile key of the ``precise`` preset, the default before this revision.
PRECISE_PROFILE_KEY = "tokens:256:32:c1+e1"


def upgrade() -> None:
    for name in (
        "preset_valid",
        "chunk_unit_valid",
        "chunk_size_range",
        "chunk_overlap_range",
    ):
        op.drop_constraint(op.f(f"ck_file_index_config_{name}"), "file_index_config", type_="check")
    for column in ("preset", "chunk_unit", "chunk_size", "chunk_overlap"):
        op.drop_column("file_index_config", column)

    op.drop_column("file_index_rebuild_job", "target_profile")
    op.drop_constraint(
        op.f("ck_file_index_rebuild_job_requested_by_valid"),
        "file_index_rebuild_job",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_file_index_rebuild_job_requested_by_valid"),
        "file_index_rebuild_job",
        "requested_by IN ('self', 'root', 'system')",
    )

    op.drop_column("file_ingest_job", "chunk_profile")


def downgrade() -> None:
    op.add_column(
        "file_ingest_job",
        sa.Column("chunk_profile", sa.String(length=48), nullable=True),
    )

    op.drop_constraint(
        op.f("ck_file_index_rebuild_job_requested_by_valid"),
        "file_index_rebuild_job",
        type_="check",
    )
    op.execute(
        "UPDATE file_index_rebuild_job SET requested_by = 'root' WHERE requested_by = 'system'"
    )
    op.create_check_constraint(
        op.f("ck_file_index_rebuild_job_requested_by_valid"),
        "file_index_rebuild_job",
        "requested_by IN ('self', 'root')",
    )
    op.add_column(
        "file_index_rebuild_job",
        sa.Column(
            "target_profile",
            sa.String(length=48),
            nullable=False,
            server_default=PRECISE_PROFILE_KEY,
        ),
    )
    op.alter_column("file_index_rebuild_job", "target_profile", server_default=None)

    op.add_column(
        "file_index_config",
        sa.Column("preset", sa.String(length=16), nullable=False, server_default="precise"),
    )
    op.add_column(
        "file_index_config",
        sa.Column("chunk_unit", sa.String(length=8), nullable=False, server_default="tokens"),
    )
    op.add_column(
        "file_index_config",
        sa.Column("chunk_size", sa.Integer(), nullable=False, server_default="256"),
    )
    op.add_column(
        "file_index_config",
        sa.Column("chunk_overlap", sa.Integer(), nullable=False, server_default="32"),
    )
    for column in ("preset", "chunk_unit", "chunk_size", "chunk_overlap"):
        op.alter_column("file_index_config", column, server_default=None)
    # precise and balanced shared the 256/32 token shape and kept 16 and 8
    # file results; any other count was a custom profile.
    op.execute(
        "UPDATE file_index_config SET preset = CASE file_search_top_k "
        "WHEN 16 THEN 'precise' WHEN 8 THEN 'balanced' ELSE 'custom' END"
    )
    op.create_check_constraint(
        op.f("ck_file_index_config_preset_valid"),
        "file_index_config",
        "preset IN ('precise', 'balanced', 'legacy', 'custom')",
    )
    op.create_check_constraint(
        op.f("ck_file_index_config_chunk_unit_valid"),
        "file_index_config",
        "chunk_unit IN ('tokens', 'chars')",
    )
    op.create_check_constraint(
        op.f("ck_file_index_config_chunk_size_range"),
        "file_index_config",
        "(chunk_unit = 'tokens' AND chunk_size BETWEEN 64 AND 2048) "
        "OR (chunk_unit = 'chars' AND chunk_size BETWEEN 1000 AND 20000)",
    )
    op.create_check_constraint(
        op.f("ck_file_index_config_chunk_overlap_range"),
        "file_index_config",
        "chunk_overlap >= 0 AND chunk_overlap * 2 <= chunk_size",
    )
