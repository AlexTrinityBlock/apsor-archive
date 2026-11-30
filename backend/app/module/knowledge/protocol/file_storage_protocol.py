"""Pure contract for storing original file bytes.

The application-level implementation is a backend router: new writes go to the
configured default backend, while reads and deletes select the backend that was
persisted on the file or ingestion-job row.
"""

from collections.abc import AsyncIterator
from typing import Protocol

from app.shared.byte_stream import ByteStream, SavedObject


class FileStorageProtocol(Protocol):
    """Persist and retrieve opaque file bytes on a selectable backend.

    Uploads and downloads use ``save_stream``/``open_stream`` so an original is
    never held in memory as a whole; ``save``/``read`` remain for callers that
    must parse the complete buffer anyway.
    """

    @property
    def default_backend(self) -> str:
        """Backend name to persist with a new write."""
        ...

    def backend_name(self, storage_backend: str | None = None) -> str:
        """Resolve a stored backend name, falling back to the default."""
        ...

    async def save(
        self,
        key: str,
        data: bytes,
        *,
        backend: str | None = None,
    ) -> str: ...

    async def save_stream(
        self,
        key: str,
        chunks: AsyncIterator[bytes],
        *,
        backend: str | None = None,
    ) -> SavedObject: ...

    async def read(self, key: str, *, backend: str | None = None) -> bytes: ...

    async def size(self, key: str, *, backend: str | None = None) -> int: ...

    async def open_stream(
        self,
        key: str,
        *,
        backend: str | None = None,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream: ...

    async def delete(self, key: str, *, backend: str | None = None) -> None: ...
