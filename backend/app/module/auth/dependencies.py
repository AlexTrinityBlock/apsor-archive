"""Composition root for the auth slice."""

from typing import cast

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import Database, get_db_session
from app.infrastructure.security.initial_password_file import InitialRootPasswordFile
from app.infrastructure.security.login_throttle import LimitsLoginThrottle
from app.infrastructure.security.password_hasher import Argon2PasswordHasher
from app.infrastructure.security.session_token import SessionTokenGenerator
from app.module.auth.exception.domain_error import SetupAlreadyCompleteError
from app.module.auth.repository.auth_repository import SessionRepository, UserRepository
from app.module.auth.service.account_service import AccountService
from app.module.auth.service.auth_service import AuthService
from app.module.auth.service.root_account_service import RootAccountService
from app.module.knowledge.model.provider_config_model import ChatProviderConfigModel


def build_initial_password_store(settings: Settings) -> InitialRootPasswordFile:
    """The owner-only first-run root password file under the data directory."""
    return InitialRootPasswordFile(settings.data_dir)


def get_auth_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_cookie_token(
    request: Request,
    settings: Settings = Depends(get_auth_settings),
) -> str | None:
    return request.cookies.get(settings.cookie_name)


def get_login_throttle(state: State) -> LimitsLoginThrottle:
    """The process-wide failed-password window built by ``bootstrap``."""
    return cast(LimitsLoginThrottle, state.login_throttle)


def build_auth_service(session: AsyncSession, state: State) -> AuthService:
    """Build the auth service on an explicit session.

    Streaming routes use this with a short-lived public session so they do not
    pin the request transaction for the lifetime of an SSE response.
    """
    settings = cast(Settings, state.settings)
    return AuthService(
        user_repository=UserRepository(session),
        session_repository=SessionRepository(session),
        password_hasher=Argon2PasswordHasher(),
        token_generator=SessionTokenGenerator(),
        session_ttl_hours=settings.session_ttl_hours,
        login_throttle=get_login_throttle(state),
        initial_password_store=build_initial_password_store(settings),
    )


def build_root_account_service(session: AsyncSession, settings: Settings) -> RootAccountService:
    """Build the host-side root initialization and recovery service.

    Auth tables sit outside row-level security, so the caller passes an
    ordinary ``public_session``; no owner or maintenance privilege is needed.
    """
    return RootAccountService(
        user_repository=UserRepository(session),
        session_repository=SessionRepository(session),
        password_hasher=Argon2PasswordHasher(),
        initial_password_store=build_initial_password_store(settings),
    )


async def auto_initialize_root(database: Database, settings: Settings) -> bool:
    """Create root on the first start when ``APSOR_ROOT_AUTO_INIT`` allows it.

    Safe to call from every process at startup: the service takes the
    root-bootstrap advisory lock, so the API and the worker racing each other
    create root exactly once. Returns whether this call created it.
    """
    if not settings.root_auto_init:
        return False
    async with database.public_session() as session:
        repository = UserRepository(session)
        if await repository.get_root() is not None:
            return False
        try:
            await build_root_account_service(session, settings).initialize_root(
                settings.root_username,
                write_password_file=True,
            )
        except SetupAlreadyCompleteError:
            return False
    return True


def get_auth_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> AuthService:
    return build_auth_service(session, request.app.state)


class ChatProviderDefaults:
    """Resolve the deployment's primary chat endpoint for new accounts.

    This adapter lives in the auth composition root because it reads the
    knowledge slice's provider table. ``AccountService`` only sees the narrow
    ``ChatDefaultsProtocol``.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def primary_endpoint(self) -> tuple[int, str] | None:
        row = (
            await self._session.execute(
                select(
                    ChatProviderConfigModel.id,
                    ChatProviderConfigModel.model,
                )
                .where(
                    ChatProviderConfigModel.is_active.is_(True),
                    ChatProviderConfigModel.provider != "none",
                )
                .order_by(
                    ChatProviderConfigModel.priority,
                    ChatProviderConfigModel.id,
                )
                .limit(1)
            )
        ).first()
        if row is None or not row.model:
            return None
        return (int(row.id), str(row.model))


def get_account_service(
    session: AsyncSession = Depends(get_db_session),
) -> AccountService:
    """Assemble the root-only account management service."""
    return AccountService(
        user_repository=UserRepository(session),
        session_repository=SessionRepository(session),
        password_hasher=Argon2PasswordHasher(),
        chat_defaults=ChatProviderDefaults(session),
    )
