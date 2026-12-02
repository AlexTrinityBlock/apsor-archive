"""The agent's own memory pool: its memories and the story memories it reads.

The agent of one account looks itself up here (``scope="self"`` of the archive
tools, and the librarian's involuntary recall). The pool is the account's own
``subject = 'agent'`` memories plus the global ``subject = 'story'`` memories
of the account's ``story_locale``; the person's archive is never part of it.

Ranking fuses a lexical lane and a vector lane by reciprocal rank; both lanes
apply the pool predicate in SQL before their limit
(:mod:`app.module.knowledge.repository.agent_memory_search_repository`).
Writes go through the same :class:`MemoryService` the person's memories use,
bound to the ``agent`` subject; story memories are read-only there.
"""

import logging
from dataclasses import dataclass

from app.module.knowledge.exception.domain_error import EmbeddingProviderError
from app.module.knowledge.protocol.agent_memory_protocol import (
    AgentMemorySearchRepositoryProtocol,
    PoolHit,
)
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.embedding_quota_protocol import EmbeddingQuotaProtocol
from app.module.knowledge.schema.memory_schema import MemoryReadSchema, MemorySchema
from app.module.knowledge.service.memory_service import MemoryService
from app.shared.text.ngram import fallback_unigrams, unique_query_terms

logger = logging.getLogger(__name__)

POOL_RRF_K = 60
POOL_LANE_LIMIT = 50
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
        """Return the best matches of the pool for ``query`` (lexical + vector)."""
        cleaned = " ".join(query.split())[:QUERY_MAX_CHARS]
        if not cleaned or limit <= 0:
            return []
        lane_limit = max(POOL_LANE_LIMIT, limit + len(exclude))
        terms = unique_query_terms(cleaned)
        text_hits = await self.search_repository.text_hits(terms, limit=lane_limit)
        if not text_hits:
            unigrams = fallback_unigrams(terms)
            if unigrams and unigrams != terms:
                text_hits = await self.search_repository.text_hits(unigrams, limit=lane_limit)
        vector_hits: list[PoolHit] = []
        embedding = await self._embed(cleaned)
        if embedding is not None:
            vector_hits = await self.search_repository.vector_hits(
                embedding,
                limit=lane_limit,
                min_similarity=POOL_MIN_SIMILARITY,
            )
        fused: dict[int, float] = {}
        for lane in (text_hits, vector_hits):
            for rank, hit in enumerate(lane, start=1):
                fused[hit.memory_id] = fused.get(hit.memory_id, 0.0) + 1.0 / (POOL_RRF_K + rank)
        ranked = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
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
