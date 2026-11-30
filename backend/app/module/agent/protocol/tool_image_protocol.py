"""Consumer-owned ports for the image bytes that ``read_file`` shows the model."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from app.module.agent.domain.agent_domain import TranscriptEntry


@dataclass(frozen=True)
class StoredThumbnail:
    """A file's ready stored thumbnail and the hash of its bytes."""

    data: bytes
    sha256: str


class ToolImageReaderProtocol(Protocol):
    """Read one account's own archive image bytes inside its RLS session.

    Implementations resolve the file through the owner-scoped file repository,
    so another account's file, a shared-with-me file, or an unknown id raises
    the knowledge slice's not-found error exactly like ``read_file``.
    """

    async def read_original(self, file_id: int, *, max_bytes: int) -> bytes: ...

    async def read_thumbnail(self, file_id: int) -> StoredThumbnail | None: ...


class ToolImageReaderScopeProtocol(Protocol):
    """Open a short owner-scoped session and its image reader."""

    def __call__(self) -> AbstractAsyncContextManager[ToolImageReaderProtocol]: ...


class ToolImageServiceProtocol(Protocol):
    """Materialize the images that earlier image ``read_file`` results showed."""

    async def enrich_transcript(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        vision_enabled: bool,
    ) -> list[TranscriptEntry]: ...


__all__ = [
    "StoredThumbnail",
    "ToolImageReaderProtocol",
    "ToolImageReaderScopeProtocol",
    "ToolImageServiceProtocol",
]
