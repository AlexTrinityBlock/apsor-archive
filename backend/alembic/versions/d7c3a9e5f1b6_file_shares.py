"""read-only file and folder shares between accounts

Revision ID: d7c3a9e5f1b6
Revises: a9d3f1c7e5b2
Create Date: 2026-11-30 12:00:00.000000

The owner asked for file sharing, a narrow and explicit exception to "one
private archive per account". This revision adds ``file_share``: one row per
(owner, shared item, recipient) with a fixed ``read`` permission.

Access rules, all enforced by row-level security:

- ``file_share_owner`` (FOR ALL): the owner manages their own share rows.
- ``file_share_recipient_read`` (SELECT): a recipient sees the rows addressed
  to them, and nothing else.
- ``file_share_read`` (SELECT) on ``file`` and ``folder``: a recipient may read
  the shared file, or the shared folder and everything under it, but only while
  the transaction also carries ``app.share_scope = 'recipient'``. Only the
  dedicated shared-with-me service sets that marker, around its own reads, so
  ordinary archive queries, search, the agent, and retrieval never see another
  account's rows. Chunks, n-grams, memories, summaries, thumbnails, and chats
  have no share policy at all: shares are for browsing and downloading bytes.
  Share policies are SELECT-only, so a recipient can never modify, move, lock,
  or delete the owner's rows. Deleting a share row revokes access at once.

A folder share stores the folder id plus a denormalized ``folder_path`` so the
``folder`` policy never has to read ``folder`` again (which would recurse).
``trg_folder_share_path`` keeps the path in step when the owner renames or
moves the folder. A file share follows the file across versions:
``trg_file_share_version`` points the share at the new row when a new version
becomes current. Both triggers run as the invoking owner, whose
``file_share_owner`` policy allows the update.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d7c3a9e5f1b6"
down_revision: str | None = "a9d3f1c7e5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
TABLE = "file_share"
CURRENT_USER = "nullif(current_setting('app.user_id', true), '')::bigint"
SHARE_SCOPE = "current_setting('app.share_scope', true) = 'recipient'"

_FILE_SHARE_READ = f"""
CREATE POLICY file_share_read ON file FOR SELECT TO {APP_ROLE}
USING (
    {SHARE_SCOPE}
    AND file.is_current
    AND file.deleted_at IS NULL
    AND EXISTS (
        SELECT 1 FROM file_share s
        WHERE s.recipient_user_id = {CURRENT_USER}
          AND s.user_id = file.user_id
          AND (
              s.file_id = file.id
              OR (
                  s.folder_path IS NOT NULL
                  AND starts_with(file.raw_file_path, s.folder_path || '/')
              )
          )
    )
)
"""

_FOLDER_SHARE_READ = f"""
CREATE POLICY folder_share_read ON folder FOR SELECT TO {APP_ROLE}
USING (
    {SHARE_SCOPE}
    AND EXISTS (
        SELECT 1 FROM file_share s
        WHERE s.recipient_user_id = {CURRENT_USER}
          AND s.user_id = folder.user_id
          AND s.folder_path IS NOT NULL
          AND (
              folder.path = s.folder_path
              OR starts_with(folder.path, s.folder_path || '/')
          )
    )
)
"""

_FOLDER_PATH_FUNCTION = """
CREATE FUNCTION file_share_sync_folder_path() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE file_share
       SET folder_path = NEW.path
     WHERE folder_id = NEW.id
       AND user_id = NEW.user_id;
    RETURN NULL;
END;
$$
"""

_FOLDER_PATH_TRIGGER = """
CREATE TRIGGER trg_folder_share_path
AFTER UPDATE OF path ON folder
FOR EACH ROW
WHEN (OLD.path IS DISTINCT FROM NEW.path)
EXECUTE FUNCTION file_share_sync_folder_path()
"""

_FILE_VERSION_FUNCTION = """
CREATE FUNCTION file_share_follow_version() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.is_current AND NEW.deleted_at IS NULL AND NEW.supersedes_file_id IS NOT NULL THEN
        UPDATE file_share
           SET file_id = NEW.id
         WHERE file_id = NEW.supersedes_file_id
           AND user_id = NEW.user_id;
    END IF;
    RETURN NULL;
END;
$$
"""

_FILE_VERSION_TRIGGER = """
CREATE TRIGGER trg_file_share_version
AFTER INSERT OR UPDATE OF is_current, supersedes_file_id ON file
FOR EACH ROW
EXECUTE FUNCTION file_share_follow_version()
"""


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("recipient_user_id", sa.BigInteger(), nullable=False),
        sa.Column("item_kind", sa.String(length=16), nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=True),
        sa.Column("folder_id", sa.BigInteger(), nullable=True),
        sa.Column("folder_path", sa.Text(), nullable=True),
        sa.Column(
            "permission",
            sa.String(length=16),
            server_default=sa.text("'read'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "item_kind IN ('file', 'folder')",
            name=op.f("ck_file_share_item_kind_valid"),
        ),
        sa.CheckConstraint(
            "(item_kind = 'file' AND file_id IS NOT NULL AND folder_id IS NULL "
            "AND folder_path IS NULL) OR (item_kind = 'folder' AND folder_id IS NOT NULL "
            "AND file_id IS NULL AND folder_path IS NOT NULL)",
            name=op.f("ck_file_share_item_target"),
        ),
        sa.CheckConstraint(
            "permission = 'read'",
            name=op.f("ck_file_share_permission_read_only"),
        ),
        sa.CheckConstraint(
            "recipient_user_id <> user_id",
            name=op.f("ck_file_share_not_self"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_file_share_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["recipient_user_id"],
            ["app_user.id"],
            name=op.f("fk_file_share_recipient_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "user_id"],
            ["file.id", "file.user_id"],
            name="fk_file_share_file_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["folder_id", "user_id"],
            ["folder.id", "folder.user_id"],
            name="fk_file_share_folder_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_share")),
    )
    op.create_index(
        "uq_file_share_file_recipient",
        TABLE,
        ["user_id", "file_id", "recipient_user_id"],
        unique=True,
        postgresql_where=sa.text("file_id IS NOT NULL"),
    )
    op.create_index(
        "uq_file_share_folder_recipient",
        TABLE,
        ["user_id", "folder_id", "recipient_user_id"],
        unique=True,
        postgresql_where=sa.text("folder_id IS NOT NULL"),
    )
    op.create_index("ix_file_share_recipient_user_id", TABLE, ["recipient_user_id"])

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {TABLE}_id_seq TO {APP_ROLE}")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {TABLE}_owner ON {TABLE} FOR ALL TO {APP_ROLE} "
        f"USING (user_id = {CURRENT_USER}) "
        f"WITH CHECK (user_id = {CURRENT_USER})"
    )
    op.execute(
        f"CREATE POLICY {TABLE}_recipient_read ON {TABLE} FOR SELECT TO {APP_ROLE} "
        f"USING (recipient_user_id = {CURRENT_USER})"
    )
    op.execute(_FILE_SHARE_READ)
    op.execute(_FOLDER_SHARE_READ)

    op.execute(_FOLDER_PATH_FUNCTION)
    op.execute(_FOLDER_PATH_TRIGGER)
    op.execute(_FILE_VERSION_FUNCTION)
    op.execute(_FILE_VERSION_TRIGGER)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_file_share_version ON file")
    op.execute("DROP FUNCTION IF EXISTS file_share_follow_version()")
    op.execute("DROP TRIGGER IF EXISTS trg_folder_share_path ON folder")
    op.execute("DROP FUNCTION IF EXISTS file_share_sync_folder_path()")
    op.execute("DROP POLICY IF EXISTS folder_share_read ON folder")
    op.execute("DROP POLICY IF EXISTS file_share_read ON file")
    op.drop_index("ix_file_share_recipient_user_id", table_name=TABLE)
    op.drop_index("uq_file_share_folder_recipient", table_name=TABLE)
    op.drop_index("uq_file_share_file_recipient", table_name=TABLE)
    op.drop_table(TABLE)
