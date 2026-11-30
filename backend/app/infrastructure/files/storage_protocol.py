"""Structural file-storage contract owned by the infrastructure layer.

This mirrors the knowledge slice's ``FileStorageProtocol`` without importing
it, so infrastructure adapters stay independent of any module package. The
knowledge protocol is satisfied structurally.
"""

from collections.abc import AsyncIterator
from typing import Protocol

from app.shared.byte_stream import ByteStream, SavedObject


class StorageAdapterProtocol(Protocol):
    """Persist, retrieve, and delete opaque file bytes.

    ``save``/``read`` move whole buffers and remain for small payloads (chat
    images, companion frames, parser input). ``save_stream``/``open_stream``
    move bytes in bounded chunks so an upload or download never needs the
    whole original in memory.
    """

    async def save(self, key: str, data: bytes) -> str: ...

    async def save_stream(self, key: str, chunks: AsyncIterator[bytes]) -> SavedObject: ...

    async def read(self, key: str) -> bytes: ...

    async def size(self, key: str) -> int: ...

    async def open_stream(
        self,
        key: str,
        *,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream: ...

    async def delete(self, key: str) -> None: ...
