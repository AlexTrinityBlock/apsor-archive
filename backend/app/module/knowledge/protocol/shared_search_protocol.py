"""Contract for the shared-file pool of a search (files shared with the caller)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.protocol.chunk_repository_protocol import VectorCandidate
from app.module.knowledge.protocol.file_share_repository_protocol import SharedFileChunk
from app.module.knowledge.schema.share_schema import SharedSearchOriginSchema


@dataclass(frozen=True)
class SharedHit:
    """A shared chunk's file and the share it is shown under."""

    file: FileModel
    display_path: str
    origin: SharedSearchOriginSchema


@dataclass(frozen=True)
class SharedRecall:
    """The shared candidates and their hydrated chunks (text and position only)."""

    candidates: list[VectorCandidate]
    chunks: dict[int, SharedFileChunk]


class SharedFileSearchProtocol(Protocol):
    """Recall and hydrate the current chunks of files shared with one account."""

    async def cache_fingerprint(self) -> str: ...

    async def recall(
        self,
        embedding: Sequence[float],
        *,
        model: str,
        limit: int,
    ) -> SharedRecall: ...

    async def hits(self, chunks: Sequence[SharedFileChunk]) -> dict[int, SharedHit]: ...
