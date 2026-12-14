"""Composition root for deleting an account.

Kept apart from ``auth/dependencies.py`` for the same reason as the avatar
root: it needs ``require_root``, and ``app.dependency.auth`` itself imports
``auth/dependencies.py``.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependency.auth import require_root
from app.infrastructure.database.session import Database, get_db_session
from app.module.auth.dependencies import build_auth_service
from app.module.auth.protocol.account_deletion_protocol import (
    AccountDeletionRepositoryProtocol,
    AccountDeletionStorageProtocol,
)
from app.module.auth.repository.account_deletion_repository import (
    AccountDeletionRepository,
)
from app.module.auth.repository.auth_repository import UserRepository
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.account_deletion_service import AccountDeletionService


def get_account_deletion_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    root: UserSchema = Depends(require_root),
) -> AccountDeletionService:
    """Root's account deletion: checks in the root session, deletes in the account's own."""
    state = request.app.state
    database = cast(Database, state.db)
    remote_address = request.client.host if request.client else "unknown"

    async def verify_password(password: str) -> None:
        await build_auth_service(session, state).verify_root_password(
            root.user_id,
            password,
            remote_address=remote_address,
            purpose="account-delete",
        )

    def scope(user_id: int) -> AbstractAsyncContextManager[AccountDeletionRepositoryProtocol]:
        @asynccontextmanager
        async def opened() -> AsyncIterator[AccountDeletionRepositoryProtocol]:
            async with database.user_session(user_id, "user") as owner_session:
                yield AccountDeletionRepository(owner_session, user_id)

        return opened()

    return AccountDeletionService(
        users=UserRepository(session),
        scope=scope,
        storage=cast(AccountDeletionStorageProtocol, state.storage),
        verify_password=verify_password,
    )
