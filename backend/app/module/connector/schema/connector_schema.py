"""HTTP schemas of the connector slice. No schema ever carries a token or secret."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GoogleClientSchema(BaseModel):
    """The deployment's Google OAuth client as root sees it (never the secret)."""

    model_config = ConfigDict(frozen=True)

    configured: bool
    client_id: str | None = None
    redirect_uri: str | None = None
    enabled: bool = False
    has_secret: bool = False
    verified_at: datetime | None = None
    updated_at: datetime | None = None


class GoogleClientUpdateSchema(BaseModel):
    """Create or replace the Google OAuth client. A blank secret keeps the stored one."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    client_id: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9._-]+$")
    client_secret: str | None = Field(default=None, max_length=512)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    enabled: bool = True


class GoogleSignInStatusSchema(BaseModel):
    """Whether the sign-in page should offer "Sign in with Google"."""

    model_config = ConfigDict(frozen=True)

    enabled: bool


class ConnectorConnectionSchema(BaseModel):
    """One linked external account of the signed-in account."""

    model_config = ConfigDict(frozen=True)

    provider: Literal["google"]
    account_label: str
    scopes: list[str]
    status: Literal["active", "revoked", "error"]
    last_error_code: str | None
    connected_at: datetime
    gmail_enabled: bool
    calendar_enabled: bool
    # False on a connection made before Contacts was asked for: reconnecting
    # Google grants it (archive-tools-v47).
    contacts_enabled: bool


class ConnectorListSchema(BaseModel):
    """The signed-in account's connections, and whether root configured Google."""

    model_config = ConfigDict(frozen=True)

    google_configured: bool
    connections: list[ConnectorConnectionSchema]


class GoogleLinkSchema(BaseModel):
    """Where the browser goes to grant access."""

    model_config = ConfigDict(frozen=True)

    authorization_url: str


__all__ = [
    "ConnectorConnectionSchema",
    "ConnectorListSchema",
    "GoogleClientSchema",
    "GoogleClientUpdateSchema",
    "GoogleLinkSchema",
    "GoogleSignInStatusSchema",
]
