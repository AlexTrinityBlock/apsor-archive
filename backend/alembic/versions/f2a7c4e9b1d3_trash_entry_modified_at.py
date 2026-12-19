"""paper basket table view: trash_entry.modified_at and sort indexes

Revision ID: f2a7c4e9b1d3
Revises: c5e1a8f3d7b4
Create Date: 2026-12-19 18:00:00.000000

``trash_entry.modified_at`` is the "Date modified" the File Library showed
just before the deletion: a file's ``updated_at``, and for a folder the newest
``updated_at`` among the files it held (the folder's own ``updated_at`` when it
held none). New deletions record the exact value.

Existing rows cannot recover it: a soft delete overwrites the file's
``updated_at`` with the deletion time and removes the folder rows. The backfill
is the best value left, never later than ``deleted_at``:

- a file entry: the ``created_at`` of the deleted version (when that version
  was written; a later rename or move of it is lost);
- a folder entry: the newest ``created_at`` among the files it still holds;
- an entry with no file rows left: its ``deleted_at``.

The backfill reads and writes forced-RLS tables across accounts, so the
upgrade requires a migration role that is a superuser or has ``BYPASSRLS``
(the ``apsor`` role of every supported deployment); otherwise RLS would hide
the rows and leave them unfilled. The column becomes NOT NULL after the
backfill. Two indexes serve the table's default sort (``deleted_at``) and its
name sort (``lower(name)``), both with ``id`` as the keyset tie-break. ``trash_entry`` already has owner-only RLS and
grants; a new column needs neither.

Downgrade drops the indexes and the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f2a7c4e9b1d3"
down_revision: str | None = "c5e1a8f3d7b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The best "Date modified" left for an entry deleted before it was recorded.
BACKFILL_SQL = """
UPDATE trash_entry AS entry
SET modified_at = LEAST(
    entry.deleted_at,
    COALESCE(
        (
            SELECT max(file.created_at)
            FROM file
            WHERE file.user_id = entry.user_id
              AND file.trash_entry_id = entry.id
        ),
        entry.deleted_at
    )
)
WHERE entry.modified_at IS NULL
"""


def _assert_migration_role_can_bypass_rls() -> None:
    """Fail loudly if FORCE RLS would hide rows from the backfill."""
    privileged = (
        op.get_bind()
        .execute(
            sa.text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
        .scalar_one_or_none()
    )
    if not privileged:
        raise RuntimeError(
            "Migration f2a7c4e9b1d3 must run as a superuser or a role with BYPASSRLS "
            "so the trash_entry.modified_at backfill can read forced-RLS tables."
        )


def upgrade() -> None:
    _assert_migration_role_can_bypass_rls()
    op.add_column(
        "trash_entry",
        sa.Column("modified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(BACKFILL_SQL)
    op.alter_column("trash_entry", "modified_at", nullable=False)
    op.create_index(
        "ix_trash_entry_user_id_deleted_at",
        "trash_entry",
        ["user_id", "deleted_at", "id"],
    )
    op.create_index(
        "ix_trash_entry_user_id_lower_name",
        "trash_entry",
        ["user_id", sa.text("lower(name)"), "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_trash_entry_user_id_lower_name", table_name="trash_entry")
    op.drop_index("ix_trash_entry_user_id_deleted_at", table_name="trash_entry")
    op.drop_column("trash_entry", "modified_at")
