"""Account avatars: upload, replace, remove, and owner/root-only reads.

The avatar is identity, not archive content. Its metadata lives on
``app_user`` (outside RLS), and its bytes go through the storage router, so a
deployment on R2 or S3 keeps avatars in the same private bucket as the
originals. The bytes are never served by a bucket URL; the API streams them.
"""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

from app.infrastructure.files.storage_errors import StorageError, StorageObjectMissingError
from app.module.auth.domain.avatar_domain import (
    AVATAR_MAX_UPLOAD_BYTES,
    AVATAR_MIME_TYPE,
    avatar_storage_key,
    avatar_version,
    can_view_avatar,
)
from app.module.auth.exception.domain_error import (
    AccountNotFoundError,
    AvatarNotFoundError,
    AvatarStorageError,
    AvatarTooLargeError,
    AvatarUnsupportedError,
)
from app.module.auth.model.auth_model import AppUserModel
from app.module.auth.protocol.avatar_protocol import (
    AvatarRepositoryProtocol,
    AvatarStorageProtocol,
)
from app.module.auth.schema.auth_schema import UserAvatarSchema
from app.module.auth.service.avatar_image import EncodedAvatar, encode_avatar
from app.shared.byte_stream import ByteStream, StreamLimitExceeded, iterate_bytes
from app.shared.spooled_file import spool_stream
from app.shared.time import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AvatarMeta:
    """A stored avatar's cache identity."""

    etag: str
    version: str
    mime_type: str


@dataclass(frozen=True)
class AvatarImage:
    """A stored avatar opened as a chunk stream, plus its cache identity."""

    stream: ByteStream
    meta: AvatarMeta


class AvatarService:
    """Avatar workflows for one signed-in viewer on the request transaction.

    A new object is written before the row points at it and removed again if
    the row update fails. The replaced or removed object is deleted
    afterwards on a best-effort basis; a failed delete is logged and leaves an
    unreferenced object under ``users/{id}/avatars/``.
    """

    def __init__(
        self,
        *,
        repository: AvatarRepositoryProtocol,
        storage: AvatarStorageProtocol,
        viewer_id: int,
        viewer_role: str,
    ) -> None:
        self.repository = repository
        self.storage = storage
        self.viewer_id = viewer_id
        self.viewer_role = viewer_role

    async def upload(self, chunks: AsyncIterator[bytes]) -> UserAvatarSchema:
        """Validate, re-encode, store, and point the viewer at a new avatar."""
        encoded = await self._encode(chunks)
        user = await self._lock_viewer()
        previous = _stored_object(user)
        backend = self.storage.default_backend
        key = avatar_storage_key(self.viewer_id, uuid4().hex)
        try:
            await self.storage.save_stream(key, iterate_bytes(encoded.data), backend=backend)
        except (StorageError, OSError) as exc:
            logger.warning(
                "avatar upload failed at storage user_id=%s reason=%s",
                self.viewer_id,
                type(exc).__name__,
            )
            raise AvatarStorageError() from exc
        try:
            await self.repository.update_avatar(
                user,
                storage_backend=backend,
                storage_key=key,
                sha256=hashlib.sha256(encoded.data).hexdigest(),
                now=utcnow(),
            )
        except BaseException:
            await self._delete_object(key, backend)
            raise
        if previous is not None:
            await self._delete_object(*previous)
        return UserAvatarSchema(avatar_version=avatar_version(user.avatar_sha256))

    async def remove(self) -> None:
        """Clear the viewer's avatar; removing a missing avatar is a no-op."""
        user = await self._lock_viewer()
        previous = _stored_object(user)
        if previous is None:
            return
        await self.repository.update_avatar(
            user,
            storage_backend=None,
            storage_key=None,
            sha256=None,
            now=utcnow(),
        )
        await self._delete_object(*previous)

    async def meta(self, target_id: int) -> AvatarMeta:
        """Return the target's avatar identity when the viewer may see it."""
        user = await self._visible_target(target_id)
        return _meta(user)

    async def image(self, target_id: int) -> AvatarImage:
        """Open the target's avatar bytes when the viewer may see them."""
        user = await self._visible_target(target_id)
        key = user.avatar_storage_key
        if key is None:  # pragma: no cover - guarded by _visible_target
            raise AvatarNotFoundError()
        try:
            stream = await self.storage.open_stream(key, backend=user.avatar_storage_backend)
        except (StorageObjectMissingError, FileNotFoundError) as exc:
            raise AvatarNotFoundError() from exc
        except (StorageError, OSError) as exc:
            raise AvatarStorageError() from exc
        return AvatarImage(stream=stream, meta=_meta(user))

    async def _encode(self, chunks: AsyncIterator[bytes]) -> EncodedAvatar:
        try:
            async with spool_stream(chunks, limit=AVATAR_MAX_UPLOAD_BYTES) as spooled:
                if spooled.size == 0:
                    raise AvatarUnsupportedError()
                return await asyncio.to_thread(encode_avatar, spooled.path)
        except StreamLimitExceeded:
            raise AvatarTooLargeError(AVATAR_MAX_UPLOAD_BYTES) from None

    async def _lock_viewer(self) -> AppUserModel:
        user = await self.repository.lock_by_id(self.viewer_id)
        if user is None:
            raise AccountNotFoundError(self.viewer_id)
        return user

    async def _visible_target(self, target_id: int) -> AppUserModel:
        # A hidden avatar and a missing one look the same, so the route does
        # not reveal which account ids exist or have an avatar.
        if not can_view_avatar(
            viewer_id=self.viewer_id,
            viewer_role=self.viewer_role,
            target_id=target_id,
        ):
            raise AvatarNotFoundError()
        user = await self.repository.get_by_id(target_id)
        if user is None or user.avatar_storage_key is None or user.avatar_sha256 is None:
            raise AvatarNotFoundError()
        return user

    async def _delete_object(self, key: str, backend: str) -> None:
        try:
            await self.storage.delete(key, backend=backend)
        except (StorageError, OSError) as exc:
            logger.warning(
                "avatar object cleanup failed user_id=%s reason=%s",
                self.viewer_id,
                type(exc).__name__,
            )


def _stored_object(user: AppUserModel) -> tuple[str, str] | None:
    if user.avatar_storage_key is None or user.avatar_storage_backend is None:
        return None
    return (user.avatar_storage_key, user.avatar_storage_backend)


def _meta(user: AppUserModel) -> AvatarMeta:
    sha256 = user.avatar_sha256 or ""
    return AvatarMeta(
        etag=sha256,
        version=avatar_version(sha256) or "",
        mime_type=AVATAR_MIME_TYPE,
    )


__all__ = ["AvatarImage", "AvatarMeta", "AvatarService"]
