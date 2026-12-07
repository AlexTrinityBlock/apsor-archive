"""Contracts for vector-space maintenance: re-embed counts and the HNSW index."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from app.module.knowledge.domain.vector_search_domain import HnswIndexSpec, VectorSearchSettings


@dataclass(frozen=True)
class StaleEmbeddingCounts:
    """Aggregate re-embed progress across accounts (counts only)."""

    stale_chunks: int
    stale_accounts: int
    current_model_chunks: int


@dataclass(frozen=True)
class HnswIndexState:
    """One managed HNSW index as the catalog reports it."""

    name: str
    valid: bool
    size_bytes: int


class ChunkMaintenanceProtocol(Protocol):
    """Cross-account ids and aggregates in a maintenance session; never content."""

    async def owner_ids(self, *, stale_for_model: str | None = None) -> list[int | None]: ...

    async def stale_counts(self, model: str) -> StaleEmbeddingCounts: ...

    async def space_dimension(self, model: str) -> int | None: ...


class VectorIndexProtocol(Protocol):
    """DDL on the chunk table's HNSW indexes (table owner, outside transactions)."""

    def lock(self) -> AbstractAsyncContextManager[bool]: ...

    async def list_indexes(self) -> Sequence[HnswIndexState]: ...

    async def build(self, spec: HnswIndexSpec) -> None: ...

    async def drop(self, name: str) -> None: ...


class VectorSearchConfigProtocol(Protocol):
    """The global vector search settings row (read-all, root-write)."""

    async def get_settings(self) -> VectorSearchSettings: ...


__all__ = [
    "ChunkMaintenanceProtocol",
    "HnswIndexState",
    "StaleEmbeddingCounts",
    "VectorIndexProtocol",
    "VectorSearchConfigProtocol",
]
