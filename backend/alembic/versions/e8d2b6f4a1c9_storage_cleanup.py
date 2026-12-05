"""Root storage cleanup: run ledger and audit (root-only), owner notices (private)

Revision ID: e8d2b6f4a1c9
Revises: c4e8a2f6b9d1
Create Date: 2026-12-05 22:00:00.000000

Root may empty paper baskets or prune old file versions for one account or
every account. This is a narrow, documented exception to "root is not a data
superuser": root sees per-account counts and bytes only, never names, paths,
or content, and the rows are removed in each owner's own RLS session.

* ``storage_cleanup_run`` (root-only) is the durable job the worker drains and
  the audit of every run: who, when, the options, the per-account preview, and
  the per-account counts and bytes removed. It has full DML grants for
  ``apsor_app`` and one forced policy, ``storage_cleanup_run_root``, that
  requires ``app.user_role = 'root'`` for every command. A partial unique
  index allows one queued or running run at a time.
  ``targets`` holds the entry or file ids counted when the run was started,
  per account (ids only, never names), so a run never removes more than it
  showed.
* ``storage_cleanup_notice`` (private) is accumulated by the worker in the
  owner's session, in the same transaction as each purge batch, one row per
  run and account (``uq_storage_cleanup_notice_run_user``); the owner reads it
  on the paper basket page and may dismiss it. Forced owner-only RLS.
* ``storage_cleanup_tombstone`` (private) records each file version a prune
  removed, in the same owner transaction, so a link to it reads
  ``file_version_cleaned_up`` instead of a plain not-found. Forced owner-only
  RLS.

No archive table gains a policy. Downgrade drops the three tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e8d2b6f4a1c9"
down_revision: str | None = "c4e8a2f6b9d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
ROOT_CHECK = "current_setting('app.user_role', true) = 'root'"
ACTIONS = "action IN ('empty_basket', 'prune_versions')"


def upgrade() -> None:
    op.create_table(
        "storage_cleanup_run",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("requested_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("requested_by_username", sa.Text(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("target_user_id", sa.BigInteger(), nullable=True),
        sa.Column("older_than_days", sa.Integer(), nullable=False),
        sa.Column("keep_versions", sa.Integer(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutoff_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "preview",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "results",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "targets",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("accounts_total", sa.Integer(), nullable=False),
        sa.Column("accounts_done", sa.Integer(), nullable=False),
        sa.Column("items_deleted", sa.BigInteger(), nullable=False),
        sa.Column("files_deleted", sa.BigInteger(), nullable=False),
        sa.Column("bytes_deleted", sa.BigInteger(), nullable=False),
        sa.Column("items_skipped", sa.Integer(), nullable=False),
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
        sa.CheckConstraint(ACTIONS, name=op.f("ck_storage_cleanup_run_action_valid")),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name=op.f("ck_storage_cleanup_run_status_valid"),
        ),
        sa.CheckConstraint(
            "older_than_days BETWEEN 0 AND 36500",
            name=op.f("ck_storage_cleanup_run_older_than_days_range"),
        ),
        sa.CheckConstraint(
            "keep_versions BETWEEN 0 AND 1000",
            name=op.f("ck_storage_cleanup_run_keep_versions_range"),
        ),
        sa.CheckConstraint(
            "action = 'prune_versions' OR keep_versions = 0",
            name=op.f("ck_storage_cleanup_run_keep_versions_prune_only"),
        ),
        sa.CheckConstraint(
            "accounts_total >= 0 AND accounts_done >= 0 AND items_deleted >= 0 "
            "AND files_deleted >= 0 AND bytes_deleted >= 0 AND items_skipped >= 0 "
            "AND attempts >= 0",
            name=op.f("ck_storage_cleanup_run_counters_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["app_user.id"],
            name="fk_storage_cleanup_run_requested_by_user_id_app_user",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["app_user.id"],
            name="fk_storage_cleanup_run_target_user_id_app_user",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_cleanup_run")),
    )
    op.create_index(
        "uq_storage_cleanup_run_active",
        "storage_cleanup_run",
        [sa.text("(status IN ('queued', 'running'))")],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_storage_cleanup_run_created_at",
        "storage_cleanup_run",
        ["created_at"],
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON storage_cleanup_run TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE storage_cleanup_run_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE storage_cleanup_run ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE storage_cleanup_run FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY storage_cleanup_run_root ON storage_cleanup_run FOR ALL TO {APP_ROLE} "
        f"USING ({ROOT_CHECK}) WITH CHECK ({ROOT_CHECK})"
    )

    op.create_table(
        "storage_cleanup_notice",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.Column("files", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(ACTIONS, name=op.f("ck_storage_cleanup_notice_action_valid")),
        sa.CheckConstraint(
            "items >= 0 AND files >= 0 AND bytes >= 0",
            name=op.f("ck_storage_cleanup_notice_counts_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_storage_cleanup_notice_user_id_app_user",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["storage_cleanup_run.id"],
            name="fk_storage_cleanup_notice_run_id_storage_cleanup_run",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_cleanup_notice")),
        sa.UniqueConstraint("id", "user_id", name="uq_storage_cleanup_notice_id_user_id"),
    )
    op.create_index(
        "ix_storage_cleanup_notice_user_id_id",
        "storage_cleanup_notice",
        ["user_id", "id"],
    )
    op.create_index(
        "uq_storage_cleanup_notice_run_user",
        "storage_cleanup_notice",
        ["run_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("run_id IS NOT NULL"),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON storage_cleanup_notice TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE storage_cleanup_notice_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE storage_cleanup_notice ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE storage_cleanup_notice FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY storage_cleanup_notice_owner ON storage_cleanup_notice "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )

    op.create_table(
        "storage_cleanup_tombstone",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_storage_cleanup_tombstone_user_id_app_user",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["storage_cleanup_run.id"],
            name="fk_storage_cleanup_tombstone_run_id_storage_cleanup_run",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("user_id", "file_id", name=op.f("pk_storage_cleanup_tombstone")),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON storage_cleanup_tombstone TO {APP_ROLE}")
    op.execute("ALTER TABLE storage_cleanup_tombstone ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE storage_cleanup_tombstone FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY storage_cleanup_tombstone_owner ON storage_cleanup_tombstone "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS storage_cleanup_tombstone_owner ON storage_cleanup_tombstone"
    )
    op.drop_table("storage_cleanup_tombstone")
    op.execute("DROP POLICY IF EXISTS storage_cleanup_notice_owner ON storage_cleanup_notice")
    op.drop_index("uq_storage_cleanup_notice_run_user", table_name="storage_cleanup_notice")
    op.drop_index("ix_storage_cleanup_notice_user_id_id", table_name="storage_cleanup_notice")
    op.drop_table("storage_cleanup_notice")
    op.execute("DROP POLICY IF EXISTS storage_cleanup_run_root ON storage_cleanup_run")
    op.drop_index("ix_storage_cleanup_run_created_at", table_name="storage_cleanup_run")
    op.drop_index("uq_storage_cleanup_run_active", table_name="storage_cleanup_run")
    op.drop_table("storage_cleanup_run")
