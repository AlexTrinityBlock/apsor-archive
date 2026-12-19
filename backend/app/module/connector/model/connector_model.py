"""ORM models for connectors (phase 1: Google).

* ``connector_oauth_client`` is global configuration: every account reads it
  (the sign-in button needs to know whether Google is configured) and only
  root writes it. The client secret is encrypted with the secret cipher.
* ``connector_connection`` is private: one account's own linked Google
  account, its granted scopes, and its encrypted refresh token, under forced
  owner-only row-level security.
* ``auth_identity`` and ``connector_oauth_state`` sit outside row-level
  security like ``app_user`` and ``user_session``: a Google sign-in looks them
  up before any user context exists.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow


class ConnectorOAuthClientModel(Base):
    """The deployment's OAuth client for one provider, managed by root."""

    __tablename__ = "connector_oauth_client"
    __table_args__ = (
        UniqueConstraint("provider", name="uq_connector_oauth_client_provider"),
        CheckConstraint("provider IN ('google')", name="provider_valid"),
        CheckConstraint("char_length(client_id) BETWEEN 1 AND 256", name="client_id_length"),
        CheckConstraint("char_length(redirect_uri) BETWEEN 1 AND 2048", name="redirect_uri_length"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    client_id: Mapped[str] = mapped_column(String(256), nullable=False)
    client_secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    redirect_uri: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


class ConnectorConnectionModel(Base):
    """One account's own linked external account (one per provider)."""

    __tablename__ = "connector_connection"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_connector_connection_user_provider"),
        CheckConstraint("provider IN ('google')", name="provider_valid"),
        CheckConstraint("status IN ('active', 'revoked', 'error')", name="status_valid"),
        CheckConstraint(
            "char_length(external_account_id) BETWEEN 1 AND 255",
            name="external_account_id_length",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    external_account_id: Mapped[str] = mapped_column(String(255), nullable=False)
    account_label: Mapped[str] = mapped_column(
        String(320), nullable=False, default="", server_default=text("''")
    )
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


class AuthIdentityModel(Base):
    """An external sign-in identity (provider + subject) bound to one account."""

    __tablename__ = "auth_identity"
    __table_args__ = (
        UniqueConstraint("provider", "subject", name="uq_auth_identity_provider_subject"),
        UniqueConstraint("user_id", "provider", name="uq_auth_identity_user_provider"),
        CheckConstraint("provider IN ('google')", name="provider_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


class ConnectorOAuthStateModel(Base):
    """One pending authorization request: single use, ten minutes.

    Only the SHA-256 of the ``state`` value is stored; the PKCE verifier is
    encrypted with the secret cipher.
    """

    __tablename__ = "connector_oauth_state"
    __table_args__ = (
        UniqueConstraint("state_hash", name="uq_connector_oauth_state_state_hash"),
        CheckConstraint("purpose IN ('link', 'login')", name="purpose_valid"),
        CheckConstraint("provider IN ('google')", name="provider_valid"),
        CheckConstraint("purpose <> 'link' OR user_id IS NOT NULL", name="link_has_user"),
        CheckConstraint("char_length(state_hash) = 64", name="state_hash_length"),
        Index("ix_connector_oauth_state_expires_at", "expires_at"),
        Index("ix_connector_oauth_state_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    purpose: Mapped[str] = mapped_column(String(8), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("app_user.id", ondelete="CASCADE"), nullable=True
    )
    code_verifier_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


__all__ = [
    "AuthIdentityModel",
    "ConnectorConnectionModel",
    "ConnectorOAuthClientModel",
    "ConnectorOAuthStateModel",
]
