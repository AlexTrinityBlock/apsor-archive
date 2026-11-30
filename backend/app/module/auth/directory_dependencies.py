"""Composition root for the account directory (share recipient search).

Kept apart from ``auth/dependencies.py`` because it needs the shared
``require_authenticated`` guard, and ``app.dependency.auth`` itself imports
``auth/dependencies.py``.
"""

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependency.auth import require_authenticated
from app.infrastructure.database.session import get_db_session
from app.module.auth.repository.auth_repository import UserRepository
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.directory_service import UserDirectoryService


def get_user_directory_service(
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> UserDirectoryService:
    """Assemble the share-recipient search for the signed-in account."""
    return UserDirectoryService(user_id=user.user_id, repository=UserRepository(session))
