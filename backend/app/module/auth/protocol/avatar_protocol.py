"""Storage and persistence contracts for account avatars."""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Protocol

from app.module.auth.model.auth_model import AppUserModel
from app.shared.byte_stream import ByteStream, SavedObject


class AvatarStorageProtocol(Protocol):
    """The storage router's surface the avatar service needs."""

    @property
    def default_backend(self) -> str: ...

    async def save_stream(
        self,
        key: str,
        chunks: AsyncIterator[bytes],
        *,
        backend: str | None = None,
    ) -> SavedObject: ...

    async def open_stream(
        self,
        key: str,
        *,
        backend: str | None = None,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream: ...

    async def delete(self, key: str, *, backend: str | None = None) -> None: ...


class AvatarRepositoryProtocol(Protocol):
    """Read an account and replace or clear its avatar columns."""

    async def get_by_id(self, user_id: int) -> AppUserModel | None: ...

    async def lock_by_id(self, user_id: int) -> AppUserModel | None: ...

    async def update_avatar(
        self,
        user: AppUserModel,
        *,
        storage_backend: str | None,
        storage_key: str | None,
        sha256: str | None,
        now: datetime,
    ) -> AppUserModel: ...


__all__ = ["AvatarRepositoryProtocol", "AvatarStorageProtocol"]
