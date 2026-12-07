"""The one re-embed batch path: root's "Re-embed library" and the automatic re-embed.

A re-embed walks one owner's chunks by id in batches. Each batch is read in
the owner's ``user_session`` (story chunks: a root system session), embedded
with no database session open, and written back in a second short session.
A write applies only while the row is unchanged since it was read, so a
concurrent context rewrite is never overwritten with an older vector.

- ``stale_only=False`` re-embeds every chunk (root's explicit reindex).
- ``stale_only=True`` re-embeds only rows whose vector is outside the active
  embedding space: another model or another dimension (the worker's automatic
  re-embed after a model change). The data is the to-do list: a crash or
  restart simply finds the remaining stale rows again.

One bad text never stalls the run. A text the provider rejects as input
(HTTP 400/413/422), or answers with a malformed vector, is retried alone; a
row that still fails loses its now useless vector and becomes *pending*
(``embedding IS NULL``, one more ``embedding_failures``), so it leaves the
stale set and the embedding backfill's retry limit applies to it. Any other
provider failure, and vectors of another dimension than the embedder reports
(a misconfigured model), stop the owner and are returned to the caller, which
pauses and tries again later.

The maintenance session is used only to enumerate owner ids and aggregate
counts, never to read chunk content. Re-embedding is an operator migration, so
it is not charged to any account's embedding allowance.
"""

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import ROLE_USER, Database
from app.module.knowledge.domain.contextual_retrieval_domain import compose_contextual_text
from app.module.knowledge.domain.embedding_backfill_domain import is_per_chunk_failure
from app.module.knowledge.domain.vector_search_domain import EmbeddingSpace
from app.module.knowledge.exception.domain_error import EmbeddingProviderError
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.vector_index_protocol import (
    ChunkMaintenanceProtocol,
    StaleEmbeddingCounts,
)
from app.module.knowledge.service.cache_keys import user_version_scope

logger = logging.getLogger(__name__)

REINDEX_BATCH_SIZE = 64


class _MalformedVectorsError(EmbeddingProviderError):
    """The provider answered, but not with one usable vector per text."""


type ChunkRepositoryFactory = Callable[[AsyncSession, int | None], ChunkRepositoryProtocol]
type ChunkMaintenanceFactory = Callable[[AsyncSession], ChunkMaintenanceProtocol]


@dataclass
class OwnerReindexResult:
    """What one owner's pass did."""

    updated: int = 0
    pending: int = 0
    finished: bool = False
    error: EmbeddingProviderError | None = None


@dataclass(frozen=True)
class _ReadChunk:
    id: int
    text: str
    updated_at: datetime


class EmbeddingReindexer:
    """Re-embed chunks owner by owner in short, separately committed batches."""

    def __init__(
        self,
        *,
        database: Database,
        chunk_repository_factory: ChunkRepositoryFactory,
        maintenance_factory: ChunkMaintenanceFactory,
        cache: CacheProtocol | None = None,
        batch_size: int = REINDEX_BATCH_SIZE,
    ) -> None:
        self.database = database
        self.chunk_repository_factory = chunk_repository_factory
        self.maintenance_factory = maintenance_factory
        self.cache = cache
        self.batch_size = max(1, batch_size)

    async def owner_ids(self, *, stale_for: EmbeddingSpace | None = None) -> list[int | None]:
        """Owners with chunks (or with stale vectors); ids only, never content.

        ``None`` stands for the ownerless story-memory chunks.
        """
        async with self.database.maintenance_session() as session:
            return await self.maintenance_factory(session).owner_ids(stale_for=stale_for)

    async def stale_counts(self, space: EmbeddingSpace) -> StaleEmbeddingCounts:
        """How many vectors are still outside ``space``, and how many are in it."""
        async with self.database.maintenance_session() as session:
            return await self.maintenance_factory(session).stale_counts(space)

    async def reindex_owner(
        self,
        owner_id: int | None,
        embedder: EmbedderProtocol,
        *,
        stale_only: bool,
        max_batches: int | None = None,
    ) -> OwnerReindexResult:
        """Re-embed one owner's chunks; stop after ``max_batches`` if given."""
        result = OwnerReindexResult()
        space = EmbeddingSpace(model=embedder.model_name, dimension=embedder.dimension)
        stale_for = space if stale_only else None
        after_id = 0
        batches = 0
        while max_batches is None or batches < max_batches:
            chunks = await self._read_batch(owner_id, after_id, stale_for)
            if not chunks:
                result.finished = True
                break
            batches += 1
            after_id = chunks[-1].id
            vectors: list[list[float] | None]
            try:
                vectors = list(await self._embed(embedder, [chunk.text for chunk in chunks]))
            except EmbeddingProviderError as exc:
                if not _blames_the_text(exc):
                    result.error = exc
                    break
                single = await self._embed_one_by_one(embedder, chunks)
                if isinstance(single, EmbeddingProviderError):
                    result.error = single
                    break
                vectors = single
            updated, pending = await self._write_batch(owner_id, space, chunks, vectors)
            result.updated += updated
            result.pending += pending
        if result.updated or result.pending:
            await self._bump_owner_index(owner_id)
        if result.error is not None:
            logger.warning(
                "embedding re-embed stopped for owner %s after %d chunk(s) (%s)",
                owner_id if owner_id is not None else "story",
                result.updated,
                type(result.error).__name__,
            )
        return result

    def _owner_session(self, owner_id: int | None) -> AbstractAsyncContextManager[AsyncSession]:
        if owner_id is None:
            return self.database.system_session()
        return self.database.user_session(owner_id, ROLE_USER)

    async def _read_batch(
        self,
        owner_id: int | None,
        after_id: int,
        stale_for: EmbeddingSpace | None,
    ) -> list[_ReadChunk]:
        async with self._owner_session(owner_id) as session:
            repository = self.chunk_repository_factory(session, owner_id)
            rows = await repository.list_chunks_after(
                after_id=after_id,
                limit=self.batch_size,
                stale_for=stale_for,
            )
            return [
                _ReadChunk(
                    id=row.id,
                    text=compose_contextual_text(row.context, row.content),
                    updated_at=row.updated_at,
                )
                for row in rows
            ]

    @staticmethod
    async def _embed(embedder: EmbedderProtocol, texts: list[str]) -> list[list[float]]:
        vectors = await embedder.embed(texts)
        if len(vectors) != len(texts) or any(not vector for vector in vectors):
            raise _MalformedVectorsError(
                f"The provider returned {len(vectors)} vectors for {len(texts)} texts."
            )
        if any(len(vector) != embedder.dimension for vector in vectors):
            # A configuration problem, not a text problem: every text would fail.
            raise EmbeddingProviderError(
                f"The provider returned vectors of another dimension than {embedder.dimension}."
            )
        return vectors

    async def _embed_one_by_one(
        self,
        embedder: EmbedderProtocol,
        chunks: list[_ReadChunk],
    ) -> list[list[float] | None] | EmbeddingProviderError:
        """Embed each text alone; ``None`` marks a text the provider rejects."""
        vectors: list[list[float] | None] = []
        for chunk in chunks:
            try:
                vectors.append((await self._embed(embedder, [chunk.text]))[0])
            except EmbeddingProviderError as exc:
                if not _blames_the_text(exc):
                    return exc
                vectors.append(None)
        return vectors

    async def _write_batch(
        self,
        owner_id: int | None,
        space: EmbeddingSpace,
        chunks: list[_ReadChunk],
        vectors: list[list[float] | None],
    ) -> tuple[int, int]:
        """Write each vector, or park a rejected row as pending; both only if unchanged."""
        updated = pending = 0
        async with self._owner_session(owner_id) as session:
            repository = self.chunk_repository_factory(session, owner_id)
            for chunk, vector in zip(chunks, vectors, strict=True):
                if vector is None:
                    pending += await repository.mark_embedding_pending(
                        chunk.id, space=space, expected_updated_at=chunk.updated_at
                    )
                elif await repository.update_embedding(
                    chunk.id,
                    vector,
                    space.model,
                    expected_updated_at=chunk.updated_at,
                ):
                    updated += 1
        return updated, pending

    async def _bump_owner_index(self, owner_id: int | None) -> None:
        if self.cache is None or owner_id is None:
            return
        try:
            await self.cache.bump_version(user_version_scope(owner_id))
        except Exception:  # pragma: no cover - the cache is disposable.
            logger.debug("could not bump the search cache version after a re-embed")


def _blames_the_text(error: EmbeddingProviderError) -> bool:
    """Whether retrying the texts one by one can isolate the failure."""
    return isinstance(error, _MalformedVectorsError) or is_per_chunk_failure(error.status_code)


__all__ = [
    "REINDEX_BATCH_SIZE",
    "EmbeddingReindexer",
    "OwnerReindexResult",
]
