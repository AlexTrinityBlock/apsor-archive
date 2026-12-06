"""The agent's own memory pool: its memories and the story memories it reads.

The agent of one account looks itself up here (``scope="self"`` of the archive
tools, and the librarian's involuntary recall). The pool is the account's own
``subject = 'agent'`` memories plus the global ``subject = 'story'`` memories
of the account's ``story_locale``; the person's archive is never part of it.

Ranking is vector-first: cosine recall picks ``POOL_RECALL_LIMIT`` memories with
the pool predicate applied in SQL before the limit
(:mod:`app.module.knowledge.repository.agent_memory_search_repository`), BM25 is
computed in memory over those candidates, and reciprocal rank fusion combines
the two orders.
Writes go through the same :class:`MemoryService` the person's memories use,
bound to the ``agent`` subject; story memories are read-only there.
"""

import logging
from dataclasses import dataclass

from app.module.knowledge.domain.candidate_bm25_domain import (
    candidate_bm25_with_fallback,
    fuse_vector_and_text,
)
from app.module.knowledge.exception.domain_error import EmbeddingProviderError
from app.module.knowledge.protocol.agent_memory_protocol import (
    AgentMemorySearchRepositoryProtocol,
    PoolHit,
)
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.embedding_quota_protocol import EmbeddingQuotaProtocol
from app.module.knowledge.schema.memory_schema import MemoryReadSchema, MemorySchema
from app.module.knowledge.service.memory_service import MemoryService
from app.shared.text.ngram import unique_query_terms

logger = logging.getLogger(__name__)

POOL_RRF_K = 60
POOL_LANE_LIMIT = 50
# Cosine candidates reranked by in-memory BM25.
POOL_RECALL_LIMIT = 128
# Without a semantic floor every vector is "related"; the archive uses the same
# floor for its own vector lane.
POOL_MIN_SIMILARITY = 0.12
QUERY_MAX_CHARS = 2_000


@dataclass(frozen=True)
class ScoredMemory:
    """One memory of the pool and its fused relevance."""

    memory: MemorySchema
    score: float


class AgentMemoryPoolService:
    """Search, page, read, and write one account's agent memory pool."""

    def __init__(
        self,
        *,
        user_id: int,
        memories: MemoryService,
        search: AgentMemorySearchRepositoryProtocol,
        embedder: EmbedderProtocol,
        quota: EmbeddingQuotaProtocol | None = None,
    ) -> None:
        self.user_id = user_id
        self.memories = memories
        self.search_repository = search
        self.embedder = embedder
        self.quota = quota

    async def _embed(self, text: str) -> list[float] | None:
        if self.embedder.dimension <= 0:
            return None
        characters = max(1, len(text))
        if self.quota is not None and not await self.quota.embedding_allowed(characters):
            return None
        try:
            vectors = await self.embedder.embed([text])
        except EmbeddingProviderError:
            logger.warning("agent memory recall embedding failed; using the text lane only")
            return None
        if not vectors or not vectors[0]:
            return None
        if self.quota is not None:
            await self.quota.record_embedding(characters)
        return vectors[0]

    async def _hydrate(
        self,
        ranked: list[tuple[int, float]],
        limit: int,
        exclude: frozenset[int],
    ) -> list[ScoredMemory]:
        chosen = [(memory_id, score) for memory_id, score in ranked if memory_id not in exclude]
        chosen = chosen[:limit]
        if not chosen:
            return []
        found = {
            memory.memory_id: memory
            for memory in await self.memories.list_by_ids([memory_id for memory_id, _ in chosen])
        }
        return [
            ScoredMemory(memory=found[memory_id], score=round(score, 6))
            for memory_id, score in chosen
            if memory_id in found and found[memory_id].status == "active"
        ]

    async def search(
        self,
        query: str,
        *,
        limit: int,
        exclude: frozenset[int] = frozenset(),
    ) -> list[ScoredMemory]:
        """Return the best matches of the pool for ``query`` (vector-first, BM25 rerank).

        A candidate must have a positive BM25 score or clear
        ``POOL_MIN_SIMILARITY``. Without a query vector nothing is found.
        """
        cleaned = " ".join(query.split())[:QUERY_MAX_CHARS]
        if not cleaned or limit <= 0:
            return []
        embedding = await self._embed(cleaned)
        if embedding is None:
            return []
        hits = await self.search_repository.vector_hits(
            embedding,
            limit=max(POOL_RECALL_LIMIT, limit + len(exclude)),
            min_similarity=-1.0,
        )
        best: dict[int, PoolHit] = {}
        for hit in hits:
            if hit.memory_id not in best:
                best[hit.memory_id] = hit
        order = list(best)
        text_scores, _terms = candidate_bm25_with_fallback(
            {memory_id: best[memory_id].text for memory_id in order},
            unique_query_terms(cleaned),
        )
        fused = fuse_vector_and_text(order, text_scores, k=POOL_RRF_K)
        ranked = sorted(
            (
                (memory_id, score)
                for memory_id, score in fused.items()
                if text_scores.get(memory_id, 0.0) > 0
                or best[memory_id].score >= POOL_MIN_SIMILARITY
            ),
            key=lambda item: (-item[1], item[0]),
        )
        return await self._hydrate(ranked, limit, exclude)

    async def similar(
        self,
        text: str,
        *,
        limit: int,
        min_similarity: float,
        exclude: frozenset[int] = frozenset(),
    ) -> list[ScoredMemory]:
        """Return pool memories semantically close to ``text`` (vector lane only).

        Without a semantic embedder nothing is similar, so nothing surfaces.
        """
        cleaned = " ".join(text.split())[:QUERY_MAX_CHARS]
        if not cleaned or limit <= 0:
            return []
        embedding = await self._embed(cleaned)
        if embedding is None:
            return []
        hits = await self.search_repository.vector_hits(
            embedding,
            limit=limit + len(exclude),
            min_similarity=min_similarity,
        )
        return await self._hydrate([(hit.memory_id, hit.score) for hit in hits], limit, exclude)

    async def page(self, *, page: int, size: int) -> tuple[list[MemorySchema], int]:
        """Return one page of the active pool in timeline order and the total."""
        start = (max(1, page) - 1) * size
        memories = await self.memories.list_memories(
            limit=size,
            offset=start,
            active_only=True,
            oldest_first=True,
        )
        return memories, await self.memories.count_active()

    async def read(self, memory_id: int, *, memory_range: int) -> MemoryReadSchema:
        """Read one pool memory with its neighbours and its supersession chain."""
        return await self.memories.read_memory(
            memory_id,
            memory_range=memory_range,
            trace_history=True,
        )


__all__ = ["AgentMemoryPoolService", "ScoredMemory"]
