"""vector search settings: exact or HNSW recall and pgvector's HNSW parameters

Revision ID: bff9e9e9f736
Revises: b4e8d2a6c9f3
Create Date: 2026-12-07 10:00:00.000000

* ``vector_search_config`` (global, read-all/root-write) holds the recall
  mode (``exact`` or ``hnsw``), the index build parameters ``m`` and
  ``ef_construction``, and the query-time ``hnsw.ef_search``,
  ``hnsw.iterative_scan``, ``hnsw.max_scan_tuples``, and
  ``hnsw.scan_mem_multiplier``. It is seeded with the defaults of
  ``domain/vector_search_domain.py``.

The HNSW index itself is not created here: it depends on the active
embedding model and dimension, and ``CREATE INDEX CONCURRENTLY`` cannot run
in a migration transaction. The worker builds it. The downgrade drops every
managed HNSW index so the previous revision's exact-only schema remains.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "bff9e9e9f736"
down_revision: str | Sequence[str] | None = "b4e8d2a6c9f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
ROOT_CHECK = "current_setting('app.user_role', true) = 'root'"


def upgrade() -> None:
    op.create_table(
        "vector_search_config",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("m", sa.Integer(), nullable=False),
        sa.Column("ef_construction", sa.Integer(), nullable=False),
        sa.Column("ef_search", sa.Integer(), nullable=False),
        sa.Column("iterative_scan", sa.String(length=16), nullable=False),
        sa.Column("max_scan_tuples", sa.Integer(), nullable=False),
        sa.Column("scan_mem_multiplier", sa.Float(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_vector_search_config_singleton")),
        sa.CheckConstraint(
            "mode IN ('exact', 'hnsw')", name=op.f("ck_vector_search_config_mode_valid")
        ),
        sa.CheckConstraint(
            "iterative_scan IN ('off', 'relaxed_order', 'strict_order')",
            name=op.f("ck_vector_search_config_iterative_scan_valid"),
        ),
        sa.CheckConstraint("m BETWEEN 2 AND 100", name=op.f("ck_vector_search_config_m_range")),
        sa.CheckConstraint(
            "ef_construction BETWEEN 4 AND 1000 AND ef_construction >= 2 * m",
            name=op.f("ck_vector_search_config_ef_construction_range"),
        ),
        sa.CheckConstraint(
            "ef_search BETWEEN 1 AND 1000",
            name=op.f("ck_vector_search_config_ef_search_range"),
        ),
        sa.CheckConstraint(
            "max_scan_tuples >= 1",
            name=op.f("ck_vector_search_config_max_scan_tuples_range"),
        ),
        sa.CheckConstraint(
            "scan_mem_multiplier BETWEEN 1 AND 1000",
            name=op.f("ck_vector_search_config_scan_mem_multiplier_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vector_search_config")),
    )
    op.execute(
        "INSERT INTO vector_search_config (id, mode, m, ef_construction, ef_search, "
        "iterative_scan, max_scan_tuples, scan_mem_multiplier) "
        "VALUES (1, 'exact', 16, 64, 40, 'relaxed_order', 20000, 1)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON vector_search_config TO {APP_ROLE}")
    op.execute("ALTER TABLE vector_search_config ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE vector_search_config FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY vector_search_config_read ON vector_search_config "
        f"FOR SELECT TO {APP_ROLE} USING (true)"
    )
    op.execute(
        f"CREATE POLICY vector_search_config_root_write ON vector_search_config "
        f"FOR ALL TO {APP_ROLE} USING ({ROOT_CHECK}) WITH CHECK ({ROOT_CHECK})"
    )


def downgrade() -> None:
    # Drop the worker-built HNSW indexes too; the previous revision is exact-only.
    op.execute(
        """
        DO $$
        DECLARE index_name text;
        BEGIN
            FOR index_name IN
                SELECT c.relname FROM pg_index i
                JOIN pg_class c ON c.oid = i.indexrelid
                WHERE i.indrelid = 'chunk'::regclass
                  AND c.relname LIKE 'ix\\_chunk\\_embedding\\_hnsw\\_%'
            LOOP
                EXECUTE format('DROP INDEX IF EXISTS %I', index_name);
            END LOOP;
        END $$;
        """
    )
    op.execute("DROP POLICY IF EXISTS vector_search_config_root_write ON vector_search_config")
    op.execute("DROP POLICY IF EXISTS vector_search_config_read ON vector_search_config")
    op.drop_table("vector_search_config")
