"""Ports of the one-time move of retired chat images into the archive."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.model.chat_upload_backfill_model import ChatUploadBackfillModel


class ChatUploadImporterProtocol(Protocol):
    """Save bytes as a chat upload in the owner's chat-upload folder."""

    async def upload_bytes(self, *, file_name: str, data: bytes, mime_type: str) -> int:
        """Queue the upload inside the caller's session; return its reserved file id."""
        ...


# Build the importer for one owner inside that owner's ``user_session``.
ChatUploadImporterFactory = Callable[[AsyncSession, int], Awaitable[ChatUploadImporterProtocol]]


class BackfillLedgerProtocol(Protocol):
    """One owner's ledger rows and the transcript entries that name them."""

    async def lock(self, row_id: int) -> ChatUploadBackfillModel | None: ...

    async def rewrite_entries(self, attachment_id: int, item: Mapping[str, Any]) -> int: ...


# The ledger of one owner inside that owner's ``user_session``.
BackfillLedgerFactory = Callable[[AsyncSession, int], BackfillLedgerProtocol]
# ``(id, user_id)`` of open rows after an id, across owners (ids only).
BackfillDiscovery = Callable[[int, int], Awaitable[list[tuple[int, int]]]]


class BackfillStorageProtocol(Protocol):
    """The storage router: read the old object, then delete it."""

    async def read(self, key: str, *, backend: str | None = None) -> bytes: ...

    async def delete(self, key: str, *, backend: str | None = None) -> None: ...


__all__ = [
    "BackfillDiscovery",
    "BackfillLedgerFactory",
    "BackfillLedgerProtocol",
    "BackfillStorageProtocol",
    "ChatUploadImporterFactory",
    "ChatUploadImporterProtocol",
]
