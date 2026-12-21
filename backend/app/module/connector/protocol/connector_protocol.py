"""Ports of the connector slice: persistence, the Google libraries, and auth.

Services see only these protocols. The concrete repository, the adapters over
Google's official libraries (``app/infrastructure/google/``), and the auth
slice's session issuer are wired in ``connector/dependencies.py``.
"""

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from app.module.connector.domain.google_domain import (
    GoogleCredentials,
    GoogleTokenGrant,
    OAuthClientConfig,
    Purpose,
)


class SecretBoxProtocol(Protocol):
    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


@dataclass(frozen=True)
class StoredClient:
    client_id: str
    client_secret_encrypted: str
    redirect_uri: str
    enabled: bool
    verified_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class StoredConnection:
    user_id: int
    external_account_id: str
    account_label: str
    scopes: tuple[str, ...]
    refresh_token_encrypted: str | None
    status: str
    last_error_code: str | None
    connected_at: datetime


@dataclass(frozen=True)
class PendingState:
    purpose: Purpose
    user_id: int | None
    code_verifier_encrypted: str
    nonce: str


class ConnectorRepositoryProtocol(Protocol):
    """One transaction's view; row-level security decides what it may touch."""

    async def get_client(self, provider: str) -> StoredClient | None: ...

    async def upsert_client(
        self,
        provider: str,
        *,
        client_id: str,
        client_secret_encrypted: str,
        redirect_uri: str,
        enabled: bool,
        verified_at: datetime,
    ) -> StoredClient: ...

    async def delete_client(self, provider: str) -> bool: ...

    async def get_connection(self, user_id: int, provider: str) -> StoredConnection | None: ...

    async def list_connections(self, user_id: int) -> list[StoredConnection]: ...

    async def save_connection(
        self,
        user_id: int,
        provider: str,
        *,
        external_account_id: str,
        account_label: str,
        scopes: Sequence[str],
        refresh_token_encrypted: str,
        now: datetime,
    ) -> None: ...

    async def mark_connection_error(
        self, user_id: int, provider: str, *, code: str, now: datetime
    ) -> None: ...

    async def delete_connection(self, user_id: int, provider: str) -> bool: ...

    async def identity_owner(self, provider: str, subject: str) -> int | None: ...

    async def save_identity(self, user_id: int, provider: str, subject: str) -> None: ...

    async def delete_identity(self, user_id: int, provider: str) -> None: ...

    async def add_state(
        self,
        *,
        state_hash: str,
        provider: str,
        purpose: Purpose,
        user_id: int | None,
        code_verifier_encrypted: str,
        nonce: str,
        expires_at: datetime,
    ) -> None: ...

    async def consume_state(
        self, state_hash: str, provider: str, *, now: datetime
    ) -> PendingState | None: ...

    async def delete_stale_states(self, *, before: datetime) -> int: ...


class ConnectorScopeProtocol(Protocol):
    """Short transactions: no session is ever held across a call to Google."""

    def public(self) -> AbstractAsyncContextManager[ConnectorRepositoryProtocol]: ...

    def user(
        self, user_id: int, role: str
    ) -> AbstractAsyncContextManager[ConnectorRepositoryProtocol]: ...


ClientTestOutcome = Literal["valid", "invalid", "unreachable"]


class GoogleOAuthProtocol(Protocol):
    """Google's OAuth 2.0 endpoints through ``google-auth`` / ``google-auth-oauthlib``."""

    def authorization_url(
        self,
        client: OAuthClientConfig,
        *,
        scopes: Sequence[str],
        state: str,
        code_verifier: str,
        nonce: str,
        extra: Mapping[str, str],
    ) -> str: ...

    async def exchange_code(
        self, client: OAuthClientConfig, *, code: str, code_verifier: str
    ) -> GoogleTokenGrant: ...

    async def verify_id_token(self, client: OAuthClientConfig, token: str) -> dict[str, Any]:
        """Verified claims (signature, audience, issuer, expiry); raises otherwise."""
        ...

    async def test_client(self, client: OAuthClientConfig) -> ClientTestOutcome: ...

    async def revoke(self, token: str) -> bool: ...


class GoogleWorkspaceProtocol(Protocol):
    """Gmail, Calendar, and Contacts through ``google-api-python-client``; returns API JSON."""

    async def gmail_search(
        self,
        credentials: GoogleCredentials,
        *,
        query: str,
        max_results: int,
        page_token: str | None,
    ) -> dict[str, Any]: ...

    async def gmail_get(
        self, credentials: GoogleCredentials, message_id: str, *, full: bool
    ) -> dict[str, Any]: ...

    async def gmail_labels(self, credentials: GoogleCredentials) -> list[dict[str, Any]]: ...

    async def gmail_save_draft(
        self,
        credentials: GoogleCredentials,
        *,
        raw: str,
        thread_id: str | None,
        draft_id: str | None,
    ) -> dict[str, Any]: ...

    async def gmail_get_draft(
        self, credentials: GoogleCredentials, draft_id: str
    ) -> dict[str, Any]: ...

    async def gmail_send_draft(
        self, credentials: GoogleCredentials, draft_id: str
    ) -> dict[str, Any]: ...

    async def gmail_send(
        self, credentials: GoogleCredentials, *, raw: str, thread_id: str | None
    ) -> dict[str, Any]: ...

    async def gmail_modify(
        self,
        credentials: GoogleCredentials,
        message_id: str,
        *,
        add: Sequence[str],
        remove: Sequence[str],
    ) -> dict[str, Any]: ...

    async def gmail_trash(
        self, credentials: GoogleCredentials, message_id: str
    ) -> dict[str, Any]: ...

    async def calendar_list(
        self,
        credentials: GoogleCredentials,
        *,
        calendar_id: str,
        time_min: str | None,
        time_max: str | None,
        query: str | None,
        max_results: int,
        page_token: str | None,
    ) -> dict[str, Any]: ...

    async def calendar_get(
        self, credentials: GoogleCredentials, *, calendar_id: str, event_id: str
    ) -> dict[str, Any]: ...

    async def calendar_insert(
        self, credentials: GoogleCredentials, *, calendar_id: str, body: Mapping[str, Any]
    ) -> dict[str, Any]: ...

    async def calendar_patch(
        self,
        credentials: GoogleCredentials,
        *,
        calendar_id: str,
        event_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    async def calendar_delete(
        self, credentials: GoogleCredentials, *, calendar_id: str, event_id: str
    ) -> None: ...

    async def contacts_search(
        self, credentials: GoogleCredentials, *, query: str, max_results: int
    ) -> dict[str, Any]: ...

    async def contacts_list(
        self, credentials: GoogleCredentials, *, max_results: int, page_token: str | None
    ) -> dict[str, Any]: ...

    async def contacts_get(
        self, credentials: GoogleCredentials, resource_name: str
    ) -> dict[str, Any]: ...

    async def contacts_create(
        self, credentials: GoogleCredentials, *, body: Mapping[str, Any]
    ) -> dict[str, Any]: ...

    async def contacts_update(
        self,
        credentials: GoogleCredentials,
        resource_name: str,
        *,
        body: Mapping[str, Any],
        update_fields: Sequence[str],
    ) -> dict[str, Any]: ...

    async def contacts_delete(self, credentials: GoogleCredentials, resource_name: str) -> None: ...


@dataclass(frozen=True)
class CurrentSession:
    """The browser session a link callback arrives with."""

    user_id: int
    role: str
    impersonating: bool


class SessionIssuerProtocol(Protocol):
    """The auth slice's session handling, reused exactly as password sign-in uses it."""

    async def current(self, token: str | None) -> CurrentSession | None: ...

    async def sign_in(self, user_id: int) -> str:
        """Issue a new session for a linked account; raises when it may not sign in."""
        ...


class SignInThrottleProtocol(Protocol):
    async def acquire(self, remote_address: str) -> bool: ...

    async def clear(self, remote_address: str) -> None: ...


__all__ = [
    "ClientTestOutcome",
    "ConnectorRepositoryProtocol",
    "ConnectorScopeProtocol",
    "CurrentSession",
    "GoogleOAuthProtocol",
    "GoogleWorkspaceProtocol",
    "PendingState",
    "SecretBoxProtocol",
    "SessionIssuerProtocol",
    "SignInThrottleProtocol",
    "StoredClient",
    "StoredConnection",
]
