"""Composition root for the connector slice.

Every service opens its own short transactions, so a call to Google (a code
exchange, a credential test, a Gmail request) never pins a database
connection. The two Google adapters are process-wide and live on
``app.state``; tests replace ``app.state.google_oauth`` and
``app.state.google_workspace`` with offline fakes, so no test reaches Google.

The auth slice's session handling is reached through two small adapters
here, so a Google sign-in issues exactly the session a password sign-in does
and is throttled by the same window.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import cast

from fastapi import Depends, Request
from starlette.datastructures import State

from app.dependency.auth import require_stateless_authenticated
from app.infrastructure.database.session import Database
from app.infrastructure.google.oauth_client import GoogleOAuthClient
from app.infrastructure.google.workspace_client import GoogleWorkspaceClient
from app.module.auth.dependencies import build_auth_service, get_cookie_token
from app.module.auth.domain.auth_domain import AuthDomain
from app.module.auth.exception.domain_error import (
    AccountDisabledError,
    AccountNotFoundError,
    ForbiddenError,
)
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.auth_service import LOGIN_ADDRESS_LIMIT_SCALE
from app.module.connector.exception.domain_error import (
    GoogleAccountDisabledError,
    GoogleNotLinkedError,
    GoogleRootPasswordOnlyError,
)
from app.module.connector.protocol.connector_protocol import (
    ConnectorRepositoryProtocol,
    CurrentSession,
    GoogleOAuthProtocol,
    GoogleWorkspaceProtocol,
    SecretBoxProtocol,
)
from app.module.connector.repository.connector_repository import ConnectorRepository
from app.module.connector.service.connection_service import ConnectionService
from app.module.connector.service.google_agent_service import GoogleAgentService
from app.module.connector.service.google_client_service import GoogleClientService
from app.module.connector.service.google_oauth_service import GoogleOAuthService

GOOGLE_SIGN_IN_THROTTLE = "google-sign-in"


def google_oauth(state: State) -> GoogleOAuthProtocol:
    """The process-wide OAuth adapter (Google's official libraries)."""
    client = getattr(state, "google_oauth", None)
    if client is None:
        client = GoogleOAuthClient()
        state.google_oauth = client
    return cast(GoogleOAuthProtocol, client)


def google_workspace(state: State) -> GoogleWorkspaceProtocol:
    """The process-wide Gmail and Calendar adapter."""
    client = getattr(state, "google_workspace", None)
    if client is None:
        client = GoogleWorkspaceClient()
        state.google_workspace = client
    return cast(GoogleWorkspaceProtocol, client)


class _Scope:
    def __init__(self, database: Database) -> None:
        self.database = database

    def public(self) -> AbstractAsyncContextManager[ConnectorRepositoryProtocol]:
        return self._public()

    def user(
        self, user_id: int, role: str
    ) -> AbstractAsyncContextManager[ConnectorRepositoryProtocol]:
        return self._user(user_id, role)

    @asynccontextmanager
    async def _public(self) -> AsyncIterator[ConnectorRepositoryProtocol]:
        async with self.database.public_session() as session:
            yield ConnectorRepository(session)

    @asynccontextmanager
    async def _user(self, user_id: int, role: str) -> AsyncIterator[ConnectorRepositoryProtocol]:
        async with self.database.user_session(user_id, role) as session:
            yield ConnectorRepository(session)


class _SessionIssuer:
    """The auth slice's sessions, in their own short public transactions."""

    def __init__(self, state: State) -> None:
        self.state = state

    async def current(self, token: str | None) -> CurrentSession | None:
        database = cast(Database, self.state.db)
        async with database.public_session() as session:
            found = await build_auth_service(session, self.state).session_details(token)
        if found is None:
            return None
        user, impersonating = found
        return CurrentSession(user_id=user.user_id, role=user.role, impersonating=impersonating)

    async def sign_in(self, user_id: int) -> str:
        database = cast(Database, self.state.db)
        try:
            async with database.public_session() as session:
                _, token = await build_auth_service(session, self.state).sign_in_linked_account(
                    user_id
                )
        except AccountDisabledError:
            raise GoogleAccountDisabledError() from None
        except AccountNotFoundError:
            raise GoogleNotLinkedError() from None
        except ForbiddenError:
            raise GoogleRootPasswordOnlyError() from None
        return token


class _SignInThrottle:
    """The password sign-in window, keyed per address like a password sign-in."""

    def __init__(self, state: State) -> None:
        self.state = state

    async def acquire(self, remote_address: str) -> bool:
        throttle = getattr(self.state, "login_throttle", None)
        if throttle is None:
            return True
        return bool(
            await throttle.acquire(
                GOOGLE_SIGN_IN_THROTTLE,
                AuthDomain.throttle_address(remote_address),
                scale=LOGIN_ADDRESS_LIMIT_SCALE,
            )
        )

    async def clear(self, remote_address: str) -> None:
        throttle = getattr(self.state, "login_throttle", None)
        if throttle is None:
            return
        await throttle.clear(
            GOOGLE_SIGN_IN_THROTTLE,
            AuthDomain.throttle_address(remote_address),
            scale=LOGIN_ADDRESS_LIMIT_SCALE,
        )


def _secrets(state: State) -> SecretBoxProtocol:
    return cast(SecretBoxProtocol, state.secret_cipher)


def _scope(state: State) -> _Scope:
    return _Scope(cast(Database, state.db))


def build_google_agent_service(state: State, *, user_id: int, role: str) -> GoogleAgentService:
    """The agent's view of one account's own Google account (wired by the agent slice)."""
    return GoogleAgentService(
        user_id=user_id,
        role=role,
        scope=_scope(state),
        secrets=_secrets(state),
        workspace=google_workspace(state),
    )


def get_google_client_service(request: Request) -> GoogleClientService:
    state = request.app.state
    return GoogleClientService(
        scope=_scope(state), oauth=google_oauth(state), secrets=_secrets(state)
    )


def get_connection_service(request: Request) -> ConnectionService:
    state = request.app.state
    return ConnectionService(
        scope=_scope(state), oauth=google_oauth(state), secrets=_secrets(state)
    )


def get_google_oauth_service(request: Request) -> GoogleOAuthService:
    state = request.app.state
    return GoogleOAuthService(
        scope=_scope(state),
        oauth=google_oauth(state),
        secrets_box=_secrets(state),
        sessions=_SessionIssuer(state),
        throttle=_SignInThrottle(state),
    )


async def require_stateless_root(
    user: UserSchema = Depends(require_stateless_authenticated),
) -> UserSchema:
    """Root only, without holding the request session across a call to Google."""
    if user.role != "root":
        raise ForbiddenError()
    return user


async def get_current_session(
    request: Request,
    _user: UserSchema = Depends(require_stateless_authenticated),
    token: str | None = Depends(get_cookie_token),
) -> CurrentSession:
    """The signed-in session, including whether root is impersonating it."""
    current = await _SessionIssuer(request.app.state).current(token)
    if current is None:
        # The guard above already resolved this cookie; it expired in between.
        raise ForbiddenError()
    return current


__all__ = [
    "build_google_agent_service",
    "get_connection_service",
    "get_current_session",
    "get_google_client_service",
    "get_google_oauth_service",
    "google_oauth",
    "google_workspace",
    "require_stateless_root",
]
