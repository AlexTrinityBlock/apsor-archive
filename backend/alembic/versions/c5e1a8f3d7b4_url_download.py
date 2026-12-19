"""url downloads: the agent's download_url queue and progress ledger

Revision ID: c5e1a8f3d7b4
Revises: b7e4d2a9c613
Create Date: 2026-12-19 12:00:00.000000

``url_download`` (private) holds one download of a public URL into the
owner's File Library. The agent tool inserts it as ``queued``; the dedicated
worker claims it with a lease (attempt-token fenced), streams the body into
storage, and hands the bytes to an ordinary upload ingest job. Forced
owner-only RLS, grants for ``apsor_app``, ``user_id`` cascades from
``app_user`` (account hard delete), and the conversation is an owner-safe
composite foreign key that cascades too. ``file_id`` and ``ingest_job_id`` are
weak references, like ``file_ingest_job.target_file_id``.

Downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5e1a8f3d7b4"
down_revision: str | None = "b7e4d2a9c613"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"


def upgrade() -> None:
    op.create_table(
        "url_download",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("conversation_id", sa.BigInteger(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("folder_path", sa.Text(), nullable=False),
        sa.Column("requested_file_name", sa.Text(), nullable=True),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("target_path", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("bytes_done", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("bytes_total", sa.BigInteger(), nullable=True),
        sa.Column("bytes_per_second", sa.BigInteger(), nullable=True),
        sa.Column("mime_type", sa.String(length=255), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=True),
        sa.Column("storage_backend", sa.String(length=16), nullable=True),
        sa.Column("ingest_job_id", sa.BigInteger(), nullable=True),
        sa.Column("file_id", sa.BigInteger(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("attempt_token", sa.String(length=36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "cancel_requested",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'downloading', 'ingesting', 'ready', 'failed', 'canceled')",
            name=op.f("ck_url_download_status_valid"),
        ),
        sa.CheckConstraint(
            "storage_backend IS NULL OR storage_backend IN ('local', 'r2', 's3')",
            name=op.f("ck_url_download_storage_backend_valid"),
        ),
        sa.CheckConstraint(
            "(storage_key IS NULL) = (storage_backend IS NULL)",
            name=op.f("ck_url_download_storage_backend_key_pair"),
        ),
        sa.CheckConstraint("bytes_done >= 0", name=op.f("ck_url_download_bytes_done_non_negative")),
        sa.CheckConstraint(
            "bytes_total IS NULL OR bytes_total >= 0",
            name=op.f("ck_url_download_bytes_total_non_negative"),
        ),
        sa.CheckConstraint(
            "bytes_per_second IS NULL OR bytes_per_second >= 0",
            name=op.f("ck_url_download_bytes_per_second_non_negative"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_url_download_attempts_non_negative")),
        sa.CheckConstraint(
            "char_length(url) >= 1 AND char_length(url) <= 2048",
            name=op.f("ck_url_download_url_length"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_url_download_user_id_app_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_url_download_conversation_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_url_download")),
    )
    op.create_index("ix_url_download_status_created", "url_download", ["status", "created_at"])
    op.create_index("ix_url_download_user_id_created", "url_download", ["user_id", "created_at"])
    op.create_index(
        "ix_url_download_user_id_conversation",
        "url_download",
        ["user_id", "conversation_id"],
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON url_download TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE url_download_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE url_download ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE url_download FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY url_download_owner ON url_download "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS url_download_owner ON url_download")
    op.drop_index("ix_url_download_user_id_conversation", table_name="url_download")
    op.drop_index("ix_url_download_user_id_created", table_name="url_download")
    op.drop_index("ix_url_download_status_created", table_name="url_download")
    op.drop_table("url_download")
