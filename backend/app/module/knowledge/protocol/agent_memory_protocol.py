"""Persistence contracts for the agent memory pool and the global story memories."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.module.knowledge.model.memory_model import MemoryModel


@dataclass(frozen=True)
class PoolHit:
    """One window of an agent-pool memory with its cosine score and text."""

    memory_id: int
    score: float
    text: str = ""
    chunk: int = 1


class AgentMemorySearchRepositoryProtocol(Protocol):
    """Cosine recall over one account's agent memory pool."""

    async def vector_hits(
        self,
        embedding: list[float],
        *,
        model: str,
        limit: int,
        min_similarity: float,
    ) -> list[PoolHit]: ...


class StoryMemoryRepositoryProtocol(Protocol):
    """Root's reads and writes of the global story memories."""

    async def list(
        self,
        *,
        locale: str,
        title_prefix: str | None = None,
        include_retired: bool = False,
    ) -> list[MemoryModel]: ...

    async def get(self, memory_id: int) -> MemoryModel | None: ...

    async def count(self, locale: str | None = None) -> int: ...

    async def find_title(self, locale: str, title: str) -> MemoryModel | None: ...

    async def lock_seed(self) -> None: ...

    async def last_time(self, locale: str) -> datetime | None: ...

    async def add(self, memory: MemoryModel, *, locale: str) -> MemoryModel: ...

    async def save(self, memory: MemoryModel) -> MemoryModel: ...


class LifeStoryMemoryRepositoryProtocol(Protocol):
    """One owner's life story rows, written by the companion pipeline."""

    async def add(self, memory: MemoryModel, *, locale: str) -> MemoryModel: ...

    async def list_all(self) -> list[MemoryModel]: ...

    async def delete(self, memory: MemoryModel) -> None: ...


__all__ = [
    "AgentMemorySearchRepositoryProtocol",
    "LifeStoryMemoryRepositoryProtocol",
    "PoolHit",
    "StoryMemoryRepositoryProtocol",
]
