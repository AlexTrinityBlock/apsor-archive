"""google connector: root OAuth client, per-account connection, SSO identity

Revision ID: c7a4e2f9b1d6
Revises: e8b3f1a6c2d9
Create Date: 2026-12-19 22:00:00.000000

Owner decision: each account may link its own Google account for Google
sign-in and for the agent's Gmail and Calendar tools.

* ``connector_oauth_client`` (global, read-all/root-write) is the
  deployment's Google OAuth client: client id, encrypted client secret, the
  redirect URI the wizard computed, an enabled flag, and when its credential
  test last passed.
* ``connector_connection`` (private, forced owner-only RLS) is one account's
  linked Google account: the Google ``sub``, the email as a label, the
  granted scopes, the encrypted refresh token, and a status. One per account
  and provider; deleting the account cascades.
* ``auth_identity`` (outside RLS, like ``app_user``) binds a Google ``sub``
  to one account so a sign-in can find the account before a user context
  exists. A ``sub`` belongs to at most one account, and an account has at
  most one identity per provider.
* ``connector_oauth_state`` (outside RLS, like ``user_session``) holds the
  pending authorization requests: the SHA-256 of the ``state``, the encrypted
  PKCE verifier, the nonce, the purpose, and a ten-minute expiry. Rows are
  single use.

Every table gets the four DML grants for ``apsor_app``. Downgrade drops the
four tables (linked accounts are forgotten; Google tokens are not revoked).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c7a4e2f9b1d6"
down_revision: str | None = "e8b3f1a6c2d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
ROOT_CHECK = "current_setting('app.user_role', true) = 'root'"


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _updated_at() -> sa.Column:
    return sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _grant(table: str) -> None:
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO {APP_ROLE}")


def upgrade() -> None:
    op.create_table(
        "connector_oauth_client",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("client_id", sa.String(length=256), nullable=False),
        sa.Column("client_secret_encrypted", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(
            "provider IN ('google')", name=op.f("ck_connector_oauth_client_provider_valid")
        ),
        sa.CheckConstraint(
            "char_length(client_id) BETWEEN 1 AND 256",
            name=op.f("ck_connector_oauth_client_client_id_length"),
        ),
        sa.CheckConstraint(
            "char_length(redirect_uri) BETWEEN 1 AND 2048",
            name=op.f("ck_connector_oauth_client_redirect_uri_length"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connector_oauth_client")),
        sa.UniqueConstraint("provider", name="uq_connector_oauth_client_provider"),
    )
    _grant("connector_oauth_client")
    op.execute("ALTER TABLE connector_oauth_client ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE connector_oauth_client FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY connector_oauth_client_read ON connector_oauth_client "
        f"FOR SELECT TO {APP_ROLE} USING (true)"
    )
    op.execute(
        "CREATE POLICY connector_oauth_client_root_write ON connector_oauth_client "
        f"FOR ALL TO {APP_ROLE} USING ({ROOT_CHECK}) WITH CHECK ({ROOT_CHECK})"
    )

    op.create_table(
        "connector_connection",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("external_account_id", sa.String(length=255), nullable=False),
        sa.Column(
            "account_label", sa.String(length=320), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "scopes",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("refresh_token_encrypted", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("last_error_code", sa.String(length=48), nullable=True),
        sa.Column(
            "connected_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(
            "provider IN ('google')", name=op.f("ck_connector_connection_provider_valid")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked', 'error')",
            name=op.f("ck_connector_connection_status_valid"),
        ),
        sa.CheckConstraint(
            "char_length(external_account_id) BETWEEN 1 AND 255",
            name=op.f("ck_connector_connection_external_account_id_length"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_connector_connection_user_id_app_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connector_connection")),
        sa.UniqueConstraint("user_id", "provider", name="uq_connector_connection_user_provider"),
    )
    _grant("connector_connection")
    op.execute("ALTER TABLE connector_connection ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE connector_connection FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY connector_connection_owner ON connector_connection "
        f"FOR ALL TO {APP_ROLE} USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )

    op.create_table(
        "auth_identity",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        _created_at(),
        sa.CheckConstraint("provider IN ('google')", name=op.f("ck_auth_identity_provider_valid")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_auth_identity_user_id_app_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_identity")),
        sa.UniqueConstraint("provider", "subject", name="uq_auth_identity_provider_subject"),
        sa.UniqueConstraint("user_id", "provider", name="uq_auth_identity_user_provider"),
    )
    _grant("auth_identity")

    op.create_table(
        "connector_oauth_state",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("purpose", sa.String(length=8), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("code_verifier_encrypted", sa.Text(), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.CheckConstraint(
            "purpose IN ('link', 'login')", name=op.f("ck_connector_oauth_state_purpose_valid")
        ),
        sa.CheckConstraint(
            "provider IN ('google')", name=op.f("ck_connector_oauth_state_provider_valid")
        ),
        sa.CheckConstraint(
            "purpose <> 'link' OR user_id IS NOT NULL",
            name=op.f("ck_connector_oauth_state_link_has_user"),
        ),
        sa.CheckConstraint(
            "char_length(state_hash) = 64",
            name=op.f("ck_connector_oauth_state_state_hash_length"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_connector_oauth_state_user_id_app_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connector_oauth_state")),
        sa.UniqueConstraint("state_hash", name="uq_connector_oauth_state_state_hash"),
    )
    op.create_index("ix_connector_oauth_state_expires_at", "connector_oauth_state", ["expires_at"])
    op.create_index("ix_connector_oauth_state_user_id", "connector_oauth_state", ["user_id"])
    _grant("connector_oauth_state")


def downgrade() -> None:
    op.drop_index("ix_connector_oauth_state_user_id", table_name="connector_oauth_state")
    op.drop_index("ix_connector_oauth_state_expires_at", table_name="connector_oauth_state")
    op.drop_table("connector_oauth_state")
    op.drop_table("auth_identity")
    op.drop_table("connector_connection")
    op.drop_table("connector_oauth_client")
