"""Composition root for account avatars.

Kept apart from ``auth/dependencies.py`` for the same reason as the directory
root: it needs ``require_authenticated``, and ``app.dependency.auth`` itself
imports ``auth/dependencies.py``.
"""

from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependency.auth import require_authenticated
from app.infrastructure.database.session import get_db_session
from app.module.auth.protocol.avatar_protocol import AvatarStorageProtocol
from app.module.auth.repository.auth_repository import UserRepository
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.avatar_service import AvatarService


def get_avatar_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> AvatarService:
    """Assemble the avatar service for the signed-in viewer."""
    return AvatarService(
        repository=UserRepository(session),
        storage=cast(AvatarStorageProtocol, request.app.state.storage),
        viewer_id=user.user_id,
        viewer_role=user.role,
    )
