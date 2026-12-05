"""librarian access: per-account "ask before" switches for library changes

Revision ID: d4b8e2f6a9c3
Revises: a3d7e1c9b5f2
Create Date: 2026-12-05 18:00:00.000000

Migration decisions:
- ``librarian_access`` holds one optional row per account with three switches:
  ask before writing files (``text_edit``), before moving files
  (``move_file_directory``), and before the paper basket's delete and restore
  (``trash``). Each defaults to ``false`` (automatic), which is the behaviour
  before the switches existed, so no row is backfilled: a missing row reads as
  every switch off.
- The table is private: owner-only RLS (``librarian_access_owner``), forced,
  with grants for ``apsor_app``. Root has no cross-account policy; the switches
  are personal settings, not global configuration.
- ``user_id`` is the primary key and cascades with the account, like the other
  personal profile rows.
- ``file_ingest_job`` gains the publish fence of moves: ``base_file_id``
  (the current file at the job's path when it was enqueued, NULL when the
  path was free) and ``base_known`` (``false`` by default, so jobs written
  before this revision are not checked). A worker publishes an upload or a
  text job only while that is still the current file at the path; otherwise
  the job fails with ``ingest_target_changed`` instead of hiding a file that
  was moved onto or away from the path. No foreign key: the fence compares
  ids and must not stop a later purge of that version.
- Downgrade drops the table and the two job columns; the switches are lost
  and every change is automatic again, which is the pre-upgrade behaviour.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4b8e2f6a9c3"
down_revision: str | Sequence[str] | None = "a3d7e1c9b5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"


def upgrade() -> None:
    op.create_table(
        "librarian_access",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "ask_before_write", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("ask_before_move", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "ask_before_trash", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_librarian_access_user_id_app_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_librarian_access")),
    )
    op.add_column("file_ingest_job", sa.Column("base_file_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "file_ingest_job",
        sa.Column("base_known", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON librarian_access TO {APP_ROLE}")
    op.execute("ALTER TABLE librarian_access ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE librarian_access FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY librarian_access_owner ON librarian_access "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS librarian_access_owner ON librarian_access")
    op.drop_table("librarian_access")
    op.drop_column("file_ingest_job", "base_known")
    op.drop_column("file_ingest_job", "base_file_id")
