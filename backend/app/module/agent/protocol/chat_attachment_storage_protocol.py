"""Object-storage contract used by temporary chat images."""

from collections.abc import AsyncIterator
from typing import Protocol

from app.shared.byte_stream import ByteStream, SavedObject


class ChatAttachmentStorageProtocol(Protocol):
    """Persist, retrieve, and delete opaque bytes on a selectable backend.

    Writes and the authenticated content response use the chunked
    ``save_stream``/``open_stream`` pair; ``read`` remains for the agent turn,
    which must hand each image to the provider as one inline buffer.
    """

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

    async def read(self, key: str, *, backend: str | None = None) -> bytes: ...

    async def delete(self, key: str, *, backend: str | None = None) -> None: ...


__all__ = ["ChatAttachmentStorageProtocol"]
