"""chat uploads become ordinary archive files

Revision ID: e3c9a7d1f5b8
Revises: bff9e9e9f736
Create Date: 2026-12-07 18:00:00.000000

Owner decision 2026-12-07: a file sent with a chat message is an ordinary
archive file in the account's chat-upload folder. The temporary chat-image
system is retired.

Upgrade:

- ``folder.system_role`` (NULL, or ``'chat_upload'``) with a partial unique
  index per owner: the chat-upload folder is found by this flag, never by its
  name. The folder's existing owner policies and share policies cover it.
- ``chat_upload_backfill``, a private owner-only ledger, receives every
  ``agent_chat_attachment`` row that is still stored (``deleted_at IS NULL``,
  sent or not). Moving bytes needs the storage backend (local or R2) and an
  ingest job, which a migration cannot run, so the worker's
  ``ChatUploadBackfill`` moves each row in its owner's session, rewrites the
  transcript items that named it, and keeps the row as the
  attachment-id → file-id map.
- ``agent_chat_attachment`` is dropped, and so are the two
  ``agent_config`` columns of the retired cleanup sweep.

Downgrade (honest, not a full reversal): the table and the config columns
are recreated with their old constraints, grants, and policy. Ledger rows
that were not moved yet (``pending``, ``missing``, ``failed``) go back as live
attachment rows, because their objects are still at the old keys. Rows that
were moved stay archive files in the chat-upload folder: their old objects
were deleted, so they come back as soft-deleted rows and their transcript
items regain the old ``id``, ``width``, and ``height`` (the old code shows its
"could not be loaded" note) while keeping ``file_id`` and ``image_ref``, so an
upgrade after the downgrade resolves them to the archive files again. Chat uploads sent after the upgrade are not converted back.
The ledger and ``folder.system_role`` are dropped; the chat-upload folder
becomes an ordinary folder.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e3c9a7d1f5b8"
down_revision: str | None = "bff9e9e9f736"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"


def _owner_policy(table: str) -> None:
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_owner ON {table} FOR ALL TO {APP_ROLE} "
        f"USING ({OWNER}) WITH CHECK ({OWNER})"
    )


def upgrade() -> None:
    op.add_column("folder", sa.Column("system_role", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_folder_system_role_valid"),
        "folder",
        "system_role IS NULL OR system_role IN ('chat_upload')",
    )
    op.create_index(
        "uq_folder_user_system_role",
        "folder",
        ["user_id", "system_role"],
        unique=True,
        postgresql_where=sa.text("system_role IS NOT NULL"),
    )

    op.create_table(
        "chat_upload_backfill",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("conversation_id", sa.BigInteger(), nullable=True),
        sa.Column("entry_id", sa.BigInteger(), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("storage_backend", sa.String(length=16), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'moved', 'done', 'missing', 'failed')",
            name=op.f("ck_chat_upload_backfill_status_valid"),
        ),
        sa.CheckConstraint(
            "storage_backend IN ('local', 'r2', 's3')",
            name=op.f("ck_chat_upload_backfill_storage_backend_valid"),
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name=op.f("ck_chat_upload_backfill_attempts_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name=op.f("fk_chat_upload_backfill_conversation_user"),
            ondelete="SET NULL (conversation_id)",
        ),
        sa.ForeignKeyConstraint(
            ["entry_id", "user_id"],
            ["agent_entry.id", "agent_entry.user_id"],
            name=op.f("fk_chat_upload_backfill_entry_user"),
            ondelete="SET NULL (entry_id)",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_chat_upload_backfill_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_upload_backfill")),
    )
    op.create_index(
        "ix_chat_upload_backfill_user_status",
        "chat_upload_backfill",
        ["user_id", "status"],
    )
    _owner_policy("chat_upload_backfill")
    op.execute(
        """
        INSERT INTO chat_upload_backfill (
            id, user_id, conversation_id, entry_id, storage_key, storage_backend,
            file_name, mime_type, size_bytes, width, height, content_hash,
            created_at, status, attempts, updated_at
        )
        SELECT id, user_id, conversation_id, entry_id, storage_key, storage_backend,
               file_name, mime_type, size_bytes, width, height, content_hash,
               created_at, 'pending', 0, now()
        FROM agent_chat_attachment
        WHERE deleted_at IS NULL
        """
    )

    op.drop_table("agent_chat_attachment")
    op.drop_constraint(
        "ck_agent_config_chat_attachment_staged_ttl_range", "agent_config", type_="check"
    )
    op.drop_constraint(
        "ck_agent_config_chat_attachment_cleanup_interval_range", "agent_config", type_="check"
    )
    op.drop_column("agent_config", "chat_attachment_cleanup_interval_seconds")
    op.drop_column("agent_config", "chat_attachment_staged_ttl_hours")


def downgrade() -> None:
    op.add_column(
        "agent_config",
        sa.Column(
            "chat_attachment_staged_ttl_hours",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
    )
    op.add_column(
        "agent_config",
        sa.Column(
            "chat_attachment_cleanup_interval_seconds",
            sa.Integer(),
            server_default=sa.text("900"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_agent_config_chat_attachment_staged_ttl_range",
        "agent_config",
        "chat_attachment_staged_ttl_hours BETWEEN 1 AND 168",
    )
    op.create_check_constraint(
        "ck_agent_config_chat_attachment_cleanup_interval_range",
        "agent_config",
        "chat_attachment_cleanup_interval_seconds BETWEEN 60 AND 86400",
    )

    op.create_table(
        "agent_chat_attachment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("conversation_id", sa.BigInteger(), nullable=True),
        sa.Column("entry_id", sa.BigInteger(), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("storage_backend", sa.String(length=16), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("client_token", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "mime_type IN ('image/png', 'image/jpeg', 'image/webp')",
            name=op.f("ck_agent_chat_attachment_mime_type_valid"),
        ),
        sa.CheckConstraint(
            "storage_backend IN ('local', 'r2', 's3')",
            name=op.f("ck_agent_chat_attachment_storage_backend_valid"),
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_agent_chat_attachment_size_positive")),
        sa.CheckConstraint(
            "width > 0 AND height > 0",
            name=op.f("ck_agent_chat_attachment_dimensions_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name=op.f("fk_agent_chat_attachment_conversation_user"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["entry_id", "user_id"],
            ["agent_entry.id", "agent_entry.user_id"],
            name=op.f("fk_agent_chat_attachment_entry_user"),
            ondelete="SET NULL (entry_id)",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_agent_chat_attachment_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_chat_attachment")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_agent_chat_attachment_storage_key")),
        sa.UniqueConstraint(
            "user_id",
            "client_token",
            name=op.f("uq_agent_chat_attachment_user_client_token"),
        ),
    )
    op.create_index(
        "ix_agent_chat_attachment_user_created",
        "agent_chat_attachment",
        ["user_id", "created_at"],
    )
    op.create_index(
        "ix_agent_chat_attachment_user_entry",
        "agent_chat_attachment",
        ["user_id", "entry_id"],
    )
    op.create_index("ix_agent_chat_attachment_entry", "agent_chat_attachment", ["entry_id"])
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE agent_chat_attachment_id_seq TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_chat_attachment TO {APP_ROLE}")
    op.execute("ALTER TABLE agent_chat_attachment ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent_chat_attachment FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY agent_chat_attachment_owner ON agent_chat_attachment "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER}) WITH CHECK ({OWNER})"
    )

    # Rows not moved yet still have their objects; moved ones come back as
    # soft-deleted rows (their objects were deleted after the move).
    op.execute(
        """
        INSERT INTO agent_chat_attachment (
            id, user_id, conversation_id, entry_id, storage_key, storage_backend,
            file_name, mime_type, size_bytes, width, height, content_hash,
            created_at, deleted_at
        ) OVERRIDING SYSTEM VALUE
        SELECT id, user_id, conversation_id, entry_id, storage_key, storage_backend,
               file_name, mime_type, size_bytes, width, height, content_hash,
               created_at,
               CASE WHEN status IN ('moved', 'done') THEN now() END
        FROM chat_upload_backfill
        WHERE mime_type IN ('image/png', 'image/jpeg', 'image/webp')
          AND size_bytes > 0 AND width > 0 AND height > 0
        """
    )
    op.execute(
        "SELECT setval(pg_get_serial_sequence('agent_chat_attachment', 'id'), "
        "GREATEST((SELECT coalesce(max(id), 0) FROM agent_chat_attachment), 1))"
    )
    # Moved items regain the old ``id``, ``width``, and ``height`` so the old
    # code can name them (their image is gone from the old store); they keep
    # ``file_id`` and ``image_ref``, so after a later upgrade they resolve to
    # their archive files again.
    op.execute(
        """
        UPDATE agent_entry AS e
        SET data = jsonb_set(
            e.data,
            '{attachments}',
            (
                SELECT jsonb_agg(
                    CASE
                        WHEN b.id IS NOT NULL THEN item || jsonb_build_object(
                            'id', b.id,
                            'width', b.width,
                            'height', b.height
                        )
                        ELSE item
                    END
                    ORDER BY ordinality
                )
                FROM jsonb_array_elements(e.data -> 'attachments') WITH ORDINALITY AS a(item, ordinality)
                LEFT JOIN chat_upload_backfill AS b
                  ON b.user_id = e.user_id
                 AND b.file_id IS NOT NULL
                 AND b.file_id = (item ->> 'file_id')::bigint
            )
        )
        WHERE jsonb_typeof(e.data -> 'attachments') = 'array'
          AND jsonb_array_length(e.data -> 'attachments') > 0
          AND EXISTS (
              SELECT 1
              FROM jsonb_array_elements(e.data -> 'attachments') AS x(item)
              JOIN chat_upload_backfill AS b
                ON b.user_id = e.user_id
               AND b.file_id = (x.item ->> 'file_id')::bigint
          )
        """
    )

    op.drop_index("ix_chat_upload_backfill_user_status", table_name="chat_upload_backfill")
    op.drop_table("chat_upload_backfill")
    op.drop_index("uq_folder_user_system_role", table_name="folder")
    op.drop_constraint(op.f("ck_folder_system_role_valid"), "folder", type_="check")
    op.drop_column("folder", "system_role")
