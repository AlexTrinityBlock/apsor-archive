"""Persistence contracts for the agent memory pool and the global story memories."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.module.knowledge.model.memory_model import MemoryModel


@dataclass(frozen=True)
class PoolHit:
    """One memory of the agent pool with its lane score."""

    memory_id: int
    score: float


class AgentMemorySearchRepositoryProtocol(Protocol):
    """Lexical and vector lanes over one account's agent memory pool."""

    async def text_hits(self, grams: list[str], *, limit: int) -> list[PoolHit]: ...

    async def vector_hits(
        self,
        embedding: list[float],
        *,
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


__all__ = [
    "AgentMemorySearchRepositoryProtocol",
    "PoolHit",
    "StoryMemoryRepositoryProtocol",
]
