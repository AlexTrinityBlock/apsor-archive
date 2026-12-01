"""file index profile, per-file chunk profile, and per-account index rebuilds

Revision ID: d9b4f7a2c6e1
Revises: f3a7c1d9b2e4
Create Date: 2026-12-01 10:00:00.000000

* ``file_index_config`` (global, read-all/root-write) holds the file chunking
  profile and the number of file passages a search returns. It is seeded
  with the ``precise`` preset (256 estimated tokens, 32 overlap, top 30).
* ``ingest_config`` loses ``chunk_target_chars``/``chunk_overlap_chars``: the
  chunk shape now lives only in ``file_index_config``.
* ``file.chunk_profile`` records the profile each file version was chunked
  with; every existing row is stamped with the character profile it was
  actually built with (the old ``ingest_config`` values, default 4000/500).
  Nothing is re-chunked here: each account sees an "out of date" notice and
  rebuilds on request.
* ``file_index_rebuild_job`` (private, owner-only) is the durable rebuild
  ledger; ``chunk.rebuild_job_id`` marks staged, never-current rows.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d9b4f7a2c6e1"
down_revision: str | Sequence[str] | None = "f3a7c1d9b2e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
ROOT_CHECK = "current_setting('app.user_role', true) = 'root'"


def _create_config_table() -> None:
    op.create_table(
        "file_index_config",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("preset", sa.String(length=16), nullable=False),
        sa.Column("chunk_unit", sa.String(length=8), nullable=False),
        sa.Column("chunk_size", sa.Integer(), nullable=False),
        sa.Column("chunk_overlap", sa.Integer(), nullable=False),
        sa.Column("file_search_top_k", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_file_index_config_singleton")),
        sa.CheckConstraint(
            "preset IN ('precise', 'balanced', 'legacy', 'custom')",
            name=op.f("ck_file_index_config_preset_valid"),
        ),
        sa.CheckConstraint(
            "chunk_unit IN ('tokens', 'chars')",
            name=op.f("ck_file_index_config_chunk_unit_valid"),
        ),
        sa.CheckConstraint(
            "(chunk_unit = 'tokens' AND chunk_size BETWEEN 64 AND 2048) "
            "OR (chunk_unit = 'chars' AND chunk_size BETWEEN 1000 AND 20000)",
            name=op.f("ck_file_index_config_chunk_size_range"),
        ),
        sa.CheckConstraint(
            "chunk_overlap >= 0 AND chunk_overlap * 2 <= chunk_size",
            name=op.f("ck_file_index_config_chunk_overlap_range"),
        ),
        sa.CheckConstraint(
            "file_search_top_k BETWEEN 1 AND 30",
            name=op.f("ck_file_index_config_file_search_top_k_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_index_config")),
    )
    op.execute(
        "INSERT INTO file_index_config "
        "(id, preset, chunk_unit, chunk_size, chunk_overlap, file_search_top_k) "
        "VALUES (1, 'precise', 'tokens', 256, 32, 30)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON file_index_config TO {APP_ROLE}")
    op.execute("ALTER TABLE file_index_config ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE file_index_config FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY file_index_config_read ON file_index_config "
        f"FOR SELECT TO {APP_ROLE} USING (true)"
    )
    op.execute(
        f"CREATE POLICY file_index_config_root_write ON file_index_config "
        f"FOR ALL TO {APP_ROLE} USING ({ROOT_CHECK}) WITH CHECK ({ROOT_CHECK})"
    )


def _create_job_table() -> None:
    op.create_table(
        "file_index_rebuild_job",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("target_profile", sa.String(length=48), nullable=False),
        sa.Column("requested_by", sa.String(length=8), nullable=False),
        sa.Column(
            "cancel_requested",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("cursor_file_id", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("files_total", sa.Integer(), nullable=False),
        sa.Column("files_done", sa.Integer(), nullable=False),
        sa.Column("files_skipped", sa.Integer(), nullable=False),
        sa.Column("chunks_written", sa.Integer(), nullable=False),
        sa.Column("contexts_generated", sa.Integer(), nullable=False),
        sa.Column("contexts_missing", sa.Integer(), nullable=False),
        sa.Column(
            "estimate",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'paused', 'cancelling', 'cancelled', "
            "'completed', 'failed')",
            name=op.f("ck_file_index_rebuild_job_status_valid"),
        ),
        sa.CheckConstraint(
            "scope IN ('outdated', 'all')",
            name=op.f("ck_file_index_rebuild_job_scope_valid"),
        ),
        sa.CheckConstraint(
            "requested_by IN ('self', 'root')",
            name=op.f("ck_file_index_rebuild_job_requested_by_valid"),
        ),
        sa.CheckConstraint(
            "files_total >= 0 AND files_done >= 0 AND files_skipped >= 0 "
            "AND chunks_written >= 0 AND contexts_generated >= 0 "
            "AND contexts_missing >= 0 AND attempts >= 0",
            name=op.f("ck_file_index_rebuild_job_counters_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_file_index_rebuild_job_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_index_rebuild_job")),
        sa.UniqueConstraint("id", "user_id", name="uq_file_index_rebuild_job_id_user_id"),
    )
    op.create_index(
        "uq_file_index_rebuild_job_active",
        "file_index_rebuild_job",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running', 'paused', 'cancelling')"),
    )
    op.create_index(
        "ix_file_index_rebuild_job_status",
        "file_index_rebuild_job",
        ["status", "created_at"],
    )
    table = "file_index_rebuild_job"
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO {APP_ROLE}")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_owner ON {table} FOR ALL TO {APP_ROLE} "
        f"USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )


def upgrade() -> None:
    _create_config_table()
    _create_job_table()

    op.add_column("file", sa.Column("chunk_profile", sa.String(length=48), nullable=True))
    # Stamp every existing version with the character profile it was built
    # with; nothing is re-chunked by this migration.
    op.execute(
        """
        UPDATE file
        SET chunk_profile = 'chars:' || coalesce(
                (SELECT chunk_target_chars FROM ingest_config WHERE id = 1), 4000
            ) || ':' || coalesce(
                (SELECT chunk_overlap_chars FROM ingest_config WHERE id = 1), 500
            ) || ':' || 'c1'
        """
    )

    op.add_column("chunk", sa.Column("rebuild_job_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_chunk_rebuild_job_owner"),
        "chunk",
        "file_index_rebuild_job",
        ["rebuild_job_id", "user_id"],
        ["id", "user_id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        op.f("ck_chunk_rebuild_staged_file_only"),
        "chunk",
        "rebuild_job_id IS NULL OR (source_kind = 'file' AND NOT is_current)",
    )
    op.create_index(
        "ix_chunk_rebuild_staged",
        "chunk",
        ["user_id", "rebuild_job_id"],
        postgresql_where=sa.text("rebuild_job_id IS NOT NULL"),
    )

    op.drop_constraint(
        op.f("ck_ingest_config_overlap_below_target"), "ingest_config", type_="check"
    )
    op.drop_constraint(
        op.f("ck_ingest_config_chunk_overlap_chars_range"), "ingest_config", type_="check"
    )
    op.drop_constraint(
        op.f("ck_ingest_config_chunk_target_chars_range"), "ingest_config", type_="check"
    )
    op.drop_column("ingest_config", "chunk_overlap_chars")
    op.drop_column("ingest_config", "chunk_target_chars")


def downgrade() -> None:
    op.add_column(
        "ingest_config",
        sa.Column(
            "chunk_target_chars",
            sa.Integer(),
            server_default=sa.text("4000"),
            nullable=False,
        ),
    )
    op.add_column(
        "ingest_config",
        sa.Column(
            "chunk_overlap_chars",
            sa.Integer(),
            server_default=sa.text("500"),
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE ingest_config
        SET chunk_target_chars = c.chunk_size, chunk_overlap_chars = c.chunk_overlap
        FROM file_index_config c
        WHERE c.id = 1 AND c.chunk_unit = 'chars' AND c.chunk_overlap < c.chunk_size
          AND c.chunk_overlap <= 5000
        """
    )
    op.create_check_constraint(
        op.f("ck_ingest_config_chunk_target_chars_range"),
        "ingest_config",
        "chunk_target_chars BETWEEN 1000 AND 20000",
    )
    op.create_check_constraint(
        op.f("ck_ingest_config_chunk_overlap_chars_range"),
        "ingest_config",
        "chunk_overlap_chars BETWEEN 0 AND 5000",
    )
    op.create_check_constraint(
        op.f("ck_ingest_config_overlap_below_target"),
        "ingest_config",
        "chunk_overlap_chars < chunk_target_chars",
    )

    # Staged rebuild rows are never current; drop them rather than leave them
    # looking like historical chunks.
    op.execute("DELETE FROM chunk WHERE rebuild_job_id IS NOT NULL")
    op.drop_index("ix_chunk_rebuild_staged", table_name="chunk")
    op.drop_constraint(op.f("ck_chunk_rebuild_staged_file_only"), "chunk", type_="check")
    op.drop_constraint(op.f("fk_chunk_rebuild_job_owner"), "chunk", type_="foreignkey")
    op.drop_column("chunk", "rebuild_job_id")
    op.drop_column("file", "chunk_profile")

    op.drop_table("file_index_rebuild_job")
    op.drop_table("file_index_config")
