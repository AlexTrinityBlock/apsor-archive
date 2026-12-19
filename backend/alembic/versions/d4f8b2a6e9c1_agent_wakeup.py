"""agent wake-ups: headless runs, the wake-up ledger, and its producer trigger

Revision ID: d4f8b2a6e9c1
Revises: d6f2b9e4a1c8
Create Date: 2026-12-19 18:00:00.000000

- ``agent_run`` gains ``origin`` (``user`` | ``wakeup``), ``headless``, and the
  executor's ``attempt_token`` / ``lease_expires_at``: a headless run executes
  in the worker with no browser request, claimed once and kept under a lease.
- ``agent_conversation`` gains ``seen_at`` and ``background_activity_at``, the
  minimal unread marker for work that happened while the person was away.
- ``url_download`` gains ``origin_run_id`` (weak reference to the agent run
  whose tool call queued it) and ``wake_agent``.
- ``agent_wakeup`` (private) is the wake-up ledger: forced owner-only RLS
  (``agent_wakeup_owner``), grants for ``apsor_app``, ``user_id`` cascades from
  ``app_user`` (account hard delete), and the conversation and runs are
  owner-safe composite foreign keys. ``UNIQUE (user_id, wakeup_key)`` makes a
  repeated terminal transition insert nothing.
- ``trg_url_download_wakeup`` is the producer: in the same transaction as a
  download's terminal transition (``ready`` only after its ingest job finished,
  ``failed``, ``canceled``) it inserts the wake-up row when the download asked
  for one, and releases the fan-in barrier of the wake-ups its run already
  produced. The function runs as the invoker, so an owner session satisfies
  the owner policy and the worker's maintenance session its own grants.

Downgrade drops the trigger, the function, the table, and the columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d4f8b2a6e9c1"
down_revision: str | None = "d6f2b9e4a1c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"

_PRODUCER_FUNCTION = """
CREATE OR REPLACE FUNCTION agent_wakeup_from_url_download() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.wake_agent
       AND NEW.conversation_id IS NOT NULL
       AND NEW.origin_run_id IS NOT NULL
       AND NEW.status IN ('ready', 'failed', 'canceled')
       AND OLD.status NOT IN ('ready', 'failed', 'canceled') THEN
        INSERT INTO agent_wakeup (
            user_id, conversation_id, origin_run_id, source_kind, source_id,
            wakeup_key, status, payload, created_at, deliver_after
        ) VALUES (
            NEW.user_id, NEW.conversation_id, NEW.origin_run_id, 'url_download', NEW.id,
            'url_download:' || NEW.id::text, 'pending',
            jsonb_build_object(
                'source', 'download_url',
                'download_id', NEW.id,
                'status', NEW.status,
                'url', NEW.url,
                'file_id', NEW.file_id,
                'path', NEW.target_path,
                'file_name', NEW.file_name,
                'size_bytes', NEW.bytes_done,
                'mime_type', NEW.mime_type,
                'error_code', NEW.error_code,
                'error_detail', left(NEW.error_detail, 500)
            ),
            now(), now()
        )
        ON CONFLICT (user_id, wakeup_key) DO NOTHING;
        -- The run's other results wait at the barrier for this one: look again.
        UPDATE agent_wakeup
           SET deliver_after = now()
         WHERE user_id = NEW.user_id
           AND origin_run_id = NEW.origin_run_id
           AND status = 'waiting_barrier';
    END IF;
    RETURN NEW;
END;
$$
"""


def upgrade() -> None:
    op.add_column(
        "agent_run",
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
    )
    op.add_column(
        "agent_run",
        sa.Column("headless", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("agent_run", sa.Column("attempt_token", sa.String(length=36), nullable=True))
    op.add_column(
        "agent_run", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_agent_run_origin_valid"), "agent_run", "origin IN ('user', 'wakeup')"
    )
    op.create_index(
        "ix_agent_run_headless_running",
        "agent_run",
        ["id"],
        postgresql_where=sa.text("headless AND status = 'running'"),
    )

    op.add_column(
        "agent_conversation", sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "agent_conversation",
        sa.Column("background_activity_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.add_column("url_download", sa.Column("origin_run_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "url_download",
        sa.Column("wake_agent", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index(
        "ix_url_download_origin_run",
        "url_download",
        ["user_id", "origin_run_id"],
        postgresql_where=sa.text("origin_run_id IS NOT NULL"),
    )

    op.create_table(
        "agent_wakeup",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("conversation_id", sa.BigInteger(), nullable=False),
        sa.Column("origin_run_id", sa.BigInteger(), nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("wakeup_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "deliver_after",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_run_id", sa.BigInteger(), nullable=True),
        sa.Column("attempt_token", sa.String(length=36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'waiting_barrier', 'delivered', 'merged', "
            "'capped', 'canceled', 'failed')",
            name=op.f("ck_agent_wakeup_status_valid"),
        ),
        sa.CheckConstraint(
            "source_kind IN ('url_download')",
            name=op.f("ck_agent_wakeup_source_kind_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_agent_wakeup_user_id_app_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_agent_wakeup_conversation_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["origin_run_id", "user_id"],
            ["agent_run.id", "agent_run.user_id"],
            name="fk_agent_wakeup_origin_run_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["delivered_run_id", "user_id"],
            ["agent_run.id", "agent_run.user_id"],
            name="fk_agent_wakeup_delivered_run_user",
            ondelete="SET NULL (delivered_run_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_wakeup")),
        sa.UniqueConstraint("user_id", "wakeup_key", name="uq_agent_wakeup_user_key"),
    )
    op.create_index(
        "ix_agent_wakeup_due",
        "agent_wakeup",
        ["deliver_after"],
        postgresql_where=sa.text("status IN ('pending', 'waiting_barrier')"),
    )
    op.create_index(
        "ix_agent_wakeup_origin",
        "agent_wakeup",
        ["user_id", "conversation_id", "origin_run_id"],
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_wakeup TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE agent_wakeup_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE agent_wakeup ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent_wakeup FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY agent_wakeup_owner ON agent_wakeup "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )

    op.execute(_PRODUCER_FUNCTION)
    op.execute(
        "CREATE TRIGGER trg_url_download_wakeup AFTER UPDATE OF status ON url_download "
        "FOR EACH ROW EXECUTE FUNCTION agent_wakeup_from_url_download()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_url_download_wakeup ON url_download")
    op.execute("DROP FUNCTION IF EXISTS agent_wakeup_from_url_download()")
    op.execute("DROP POLICY IF EXISTS agent_wakeup_owner ON agent_wakeup")
    op.drop_index("ix_agent_wakeup_origin", table_name="agent_wakeup")
    op.drop_index("ix_agent_wakeup_due", table_name="agent_wakeup")
    op.drop_table("agent_wakeup")

    op.drop_index("ix_url_download_origin_run", table_name="url_download")
    op.drop_column("url_download", "wake_agent")
    op.drop_column("url_download", "origin_run_id")

    op.drop_column("agent_conversation", "background_activity_at")
    op.drop_column("agent_conversation", "seen_at")

    op.drop_index("ix_agent_run_headless_running", table_name="agent_run")
    op.drop_constraint(op.f("ck_agent_run_origin_valid"), "agent_run", type_="check")
    op.drop_column("agent_run", "lease_expires_at")
    op.drop_column("agent_run", "attempt_token")
    op.drop_column("agent_run", "headless")
    op.drop_column("agent_run", "origin")
