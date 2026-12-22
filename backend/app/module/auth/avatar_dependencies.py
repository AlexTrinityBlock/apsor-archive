"""Composition root for account avatars.

Kept apart from ``auth/dependencies.py`` for the same reason as the directory
root: it needs ``require_authenticated``, and ``app.dependency.auth`` itself
imports ``auth/dependencies.py``.
"""

from dataclasses import dataclass
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.dependency.auth import require_authenticated
from app.infrastructure.database.session import get_db_session
from app.module.auth.exception.domain_error import AvatarNotFoundError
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


@dataclass(frozen=True)
class OwnAvatar:
    """The account's own avatar, if any, and the name that stands in for it.

    ``data`` and ``version`` are ``None`` when the account has no avatar;
    ``name`` is the display name, else the username.
    """

    data: bytes | None
    version: str | None
    name: str


async def read_own_avatar(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    role: str,
) -> OwnAvatar | None:
    """The account's own avatar and name; ``None`` when the account is gone.

    The viewer and the target are the same account, so only its own avatar is
    ever read (root's wider view does not apply). A storage failure raises
    ``AvatarStorageError``.
    """
    repository = UserRepository(session)
    user = await repository.get_by_id(user_id)
    if user is None:
        return None
    name = (user.display_name or "").strip() or user.username
    service = AvatarService(
        repository=repository,
        storage=cast(AvatarStorageProtocol, state.storage),
        viewer_id=user_id,
        viewer_role=role,
    )
    try:
        image = await service.image(user_id)
    except AvatarNotFoundError:
        return OwnAvatar(data=None, version=None, name=name)
    try:
        data = b"".join([chunk async for chunk in image.stream])
    finally:
        await image.stream.aclose()
    return OwnAvatar(data=data, version=image.meta.version, name=name)
