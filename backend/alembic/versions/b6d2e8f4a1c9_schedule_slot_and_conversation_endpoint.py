"""model choice: a schedule slot, per-account grants, per-conversation endpoint

Revision ID: b6d2e8f4a1c9
Revises: f3a8d1c6b2e9
Create Date: 2026-12-26 00:00:00.000000

Three additions let an account run its daily schedules and single
conversations on endpoints other than its primary:

* ``app_user.schedule_provider_config_id`` and
  ``schedule_backup_provider_config_id`` are the schedule slot and its backup.
  A NULL schedule slot inherits the primary endpoint; a NULL schedule backup
  then inherits the primary backup. Deleting an endpoint sets them to NULL.
* ``account_chat_endpoint_grant`` lists the extra endpoints root lets an
  account choose for one conversation. Every endpoint already assigned to one
  of the account's slots is selectable without a grant row. The owner may read
  their own grants; only root writes them, and root's own transactions (the
  ``system_session`` the agent reads assignments in) may read every row.
  Deleting the account or the endpoint deletes the grant.
* ``agent_conversation.chat_provider_config_id`` is the conversation's chosen
  endpoint. NULL means the conversation follows its slot: the schedule slot
  when a schedule owns it, otherwise the primary.
* ``agent_schedule.chat_provider_config_id`` is the chosen endpoint of a
  schedule's conversation. It is stored on the schedule because the
  conversation may not exist before the first firing; a conversation a
  schedule owns reads its choice from here.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b6d2e8f4a1c9"
down_revision: str | None = "f3a8d1c6b2e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
ROOT_CHECK = "current_setting('app.user_role', true) = 'root'"

_SLOT_COLUMNS = (
    (
        "schedule_provider_config_id",
        "fk_app_user_schedule_provider_config",
    ),
    (
        "schedule_backup_provider_config_id",
        "fk_app_user_schedule_backup_provider_config",
    ),
)


def upgrade() -> None:
    for column, constraint in _SLOT_COLUMNS:
        op.add_column("app_user", sa.Column(column, sa.BigInteger(), nullable=True))
        op.create_foreign_key(
            constraint,
            "app_user",
            "chat_provider_config",
            [column],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "account_chat_endpoint_grant",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_provider_config_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_account_chat_endpoint_grant_user_id_app_user"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chat_provider_config_id"],
            ["chat_provider_config.id"],
            name=op.f("fk_account_chat_endpoint_grant_endpoint"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "user_id", "chat_provider_config_id", name=op.f("pk_account_chat_endpoint_grant")
        ),
    )
    op.create_index(
        "ix_account_chat_endpoint_grant_endpoint",
        "account_chat_endpoint_grant",
        ["chat_provider_config_id"],
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON account_chat_endpoint_grant TO {APP_ROLE}")
    op.execute("ALTER TABLE account_chat_endpoint_grant ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE account_chat_endpoint_grant FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY account_chat_endpoint_grant_owner_read ON account_chat_endpoint_grant "
        f"FOR SELECT TO {APP_ROLE} USING ({OWNER_CHECK})"
    )
    op.execute(
        "CREATE POLICY account_chat_endpoint_grant_root_write ON account_chat_endpoint_grant "
        f"FOR ALL TO {APP_ROLE} USING ({ROOT_CHECK}) WITH CHECK ({ROOT_CHECK})"
    )

    op.add_column(
        "agent_conversation",
        sa.Column("chat_provider_config_id", sa.BigInteger(), nullable=True),
    )
    op.create_foreign_key(
        "fk_agent_conversation_chat_provider_config",
        "agent_conversation",
        "chat_provider_config",
        ["chat_provider_config_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "agent_schedule",
        sa.Column("chat_provider_config_id", sa.BigInteger(), nullable=True),
    )
    op.create_foreign_key(
        "fk_agent_schedule_chat_provider_config",
        "agent_schedule",
        "chat_provider_config",
        ["chat_provider_config_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_agent_schedule_chat_provider_config", "agent_schedule", type_="foreignkey"
    )
    op.drop_column("agent_schedule", "chat_provider_config_id")
    op.drop_constraint(
        "fk_agent_conversation_chat_provider_config",
        "agent_conversation",
        type_="foreignkey",
    )
    op.drop_column("agent_conversation", "chat_provider_config_id")
    op.drop_table("account_chat_endpoint_grant")
    for column, constraint in reversed(_SLOT_COLUMNS):
        op.drop_constraint(constraint, "app_user", type_="foreignkey")
        op.drop_column("app_user", column)
