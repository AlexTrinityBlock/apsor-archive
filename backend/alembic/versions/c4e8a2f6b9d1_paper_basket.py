"""Paper basket: deletion records for soft-deleted files and folders

Revision ID: c4e8a2f6b9d1
Revises: 893be38f6054
Create Date: 2026-12-05 20:00:00.000000

Deleting from the File Library already keeps the file rows, chunks, and
stored bytes (``file.deleted_at``). This revision groups those deletions into
the paper basket:

* ``trash_entry`` (private) is one item in an account's basket: a deleted file
  or a deleted folder (one entry for the whole folder), with the original path,
  the subfolder paths of a deleted folder, the remaining file count and size,
  who deleted it (``user`` or ``agent``), and, for the agent, the conversation.
  The optional conversation reference is the owner-safe composite foreign key
  ``(conversation_id, user_id)`` to ``agent_conversation`` and becomes NULL
  when that conversation row is removed.
* ``file.trash_entry_id`` links each deleted version to its entry through the
  owner-safe composite ``(trash_entry_id, user_id)`` foreign key. Only a
  deleted row may carry it.

Every file row deleted before this revision becomes its own file entry (the
person deleted it), so earlier deletions can be restored too.

``trash_entry`` gets the four DML grants for ``apsor_app`` and a forced
owner-only RLS policy. Downgrade drops the link column and the table; the
deleted file rows stay deleted.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4e8a2f6b9d1"
down_revision: str | None = "893be38f6054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"


def upgrade() -> None:
    op.create_table(
        "trash_entry",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("original_path", sa.Text(), nullable=False),
        sa.Column("parent_path", sa.Text(), nullable=False),
        sa.Column(
            "folder_paths",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("folder_count", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("deleted_by", sa.String(length=8), nullable=False),
        sa.Column("conversation_id", sa.BigInteger(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('file', 'folder')", name=op.f("ck_trash_entry_kind_valid")),
        sa.CheckConstraint(
            "deleted_by IN ('user', 'agent')", name=op.f("ck_trash_entry_deleted_by_valid")
        ),
        sa.CheckConstraint(
            "conversation_id IS NULL OR deleted_by = 'agent'",
            name=op.f("ck_trash_entry_conversation_agent_only"),
        ),
        sa.CheckConstraint(
            "file_count >= 0 AND folder_count >= 0 AND size_bytes >= 0",
            name=op.f("ck_trash_entry_counts_non_negative"),
        ),
        sa.CheckConstraint(
            "kind = 'folder' OR (folder_count = 0 AND cardinality(folder_paths) = 0)",
            name=op.f("ck_trash_entry_file_has_no_folders"),
        ),
        sa.CheckConstraint("char_length(name) >= 1", name=op.f("ck_trash_entry_name_not_empty")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_trash_entry_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_trash_entry_conversation_user",
            ondelete="SET NULL (conversation_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trash_entry")),
        sa.UniqueConstraint("id", "user_id", name="uq_trash_entry_id_user_id"),
    )
    op.create_index("ix_trash_entry_user_id_id", "trash_entry", ["user_id", "id"])
    op.create_index(
        "ix_trash_entry_user_id_parent_path",
        "trash_entry",
        ["user_id", "parent_path", "id"],
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON trash_entry TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE trash_entry_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE trash_entry ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trash_entry FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY trash_entry_owner ON trash_entry FOR ALL TO {APP_ROLE} "
        f"USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )

    op.add_column("file", sa.Column("trash_entry_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_file_trash_entry_user",
        "file",
        "trash_entry",
        ["trash_entry_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (trash_entry_id)",
    )
    op.create_index(
        "ix_file_user_id_trash_entry_id",
        "file",
        ["user_id", "trash_entry_id"],
        postgresql_where=sa.text("trash_entry_id IS NOT NULL"),
    )
    op.create_check_constraint(
        op.f("ck_file_trash_entry_deleted_only"),
        "file",
        "trash_entry_id IS NULL OR deleted_at IS NOT NULL",
    )

    # Earlier deletions become one file entry each, oldest first so entry ids
    # follow deletion order.
    op.execute(
        """
        DO $$
        DECLARE
            deleted_file RECORD;
            new_entry_id BIGINT;
        BEGIN
            FOR deleted_file IN
                SELECT id, user_id, file_name, raw_file_path, size_bytes, deleted_at
                FROM file
                WHERE deleted_at IS NOT NULL
                ORDER BY deleted_at, id
            LOOP
                INSERT INTO trash_entry (
                    user_id, kind, name, original_path, parent_path, folder_paths,
                    file_count, folder_count, size_bytes, deleted_by, deleted_at, updated_at
                )
                VALUES (
                    deleted_file.user_id,
                    'file',
                    deleted_file.file_name,
                    deleted_file.raw_file_path,
                    COALESCE(
                        NULLIF(regexp_replace(deleted_file.raw_file_path, '/[^/]*$', ''), ''),
                        '/'
                    ),
                    '{}'::text[],
                    1,
                    0,
                    deleted_file.size_bytes,
                    'user',
                    deleted_file.deleted_at,
                    deleted_file.deleted_at
                )
                RETURNING id INTO new_entry_id;
                UPDATE file SET trash_entry_id = new_entry_id WHERE id = deleted_file.id;
            END LOOP;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_file_trash_entry_deleted_only"), "file", type_="check")
    op.drop_index("ix_file_user_id_trash_entry_id", table_name="file")
    op.drop_constraint("fk_file_trash_entry_user", "file", type_="foreignkey")
    op.drop_column("file", "trash_entry_id")
    op.execute("DROP POLICY IF EXISTS trash_entry_owner ON trash_entry")
    op.drop_index("ix_trash_entry_user_id_parent_path", table_name="trash_entry")
    op.drop_index("ix_trash_entry_user_id_id", table_name="trash_entry")
    op.drop_table("trash_entry")
