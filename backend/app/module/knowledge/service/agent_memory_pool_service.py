"""The agent's own memory pool: its memories and the story memories it reads.

The agent of one account looks itself up here (``scope="self"`` of the archive
tools, and the librarian's involuntary recall). The pool is the account's own
``subject = 'agent'`` memories plus the global ``subject = 'story'`` memories
of the account's ``story_locale``; the person's archive is never part of it.

Every pool memory is indexed as the archive's 256/32-character windows.
Ranking is vector-first: cosine recall picks ``POOL_RECALL_LIMIT`` windows with
the pool predicate applied in SQL before the limit
(:mod:`app.module.knowledge.repository.agent_memory_search_repository`), BM25 is
computed in memory over those candidate windows, and reciprocal rank fusion
combines the two orders. ``search_windows`` returns the ranked windows
themselves (a self search hit is a window, like an archive hit);
``search`` returns the memories in the order of their best window, for the
librarian's involuntary recall, which surfaces whole memories.
Writes go through the same :class:`MemoryService` the person's memories use,
bound to the ``agent`` subject; story memories are read-only there.
"""

import logging
from dataclasses import dataclass

from app.module.knowledge.domain.candidate_bm25_domain import rerank_candidates
from app.module.knowledge.exception.domain_error import EmbeddingProviderError
from app.module.knowledge.protocol.agent_memory_protocol import (
    AgentMemorySearchRepositoryProtocol,
    PoolHit,
)
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.embedding_quota_protocol import EmbeddingQuotaProtocol
from app.module.knowledge.schema.memory_schema import MemoryReadSchema, MemorySchema
from app.module.knowledge.service.memory_service import MemoryService
from app.shared.cpu_runner import CpuRunner, run_inline
from app.shared.text.ngram import unique_query_terms

logger = logging.getLogger(__name__)

POOL_RRF_K = 60
POOL_LANE_LIMIT = 50
# Cosine candidate windows reranked by in-memory BM25.
POOL_RECALL_LIMIT = 256
QUERY_MAX_CHARS = 2_000


@dataclass(frozen=True)
class ScoredMemory:
    """One memory of the pool and its fused relevance."""

    memory: MemorySchema
    score: float


@dataclass(frozen=True)
class ScoredWindow:
    """One window of a pool memory: its number, text, and fused relevance."""

    memory: MemorySchema
    chunk: int
    content: str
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
        cpu_runner: CpuRunner = run_inline,
    ) -> None:
        self.user_id = user_id
        self.memories = memories
        self.search_repository = search
        self.embedder = embedder
        self.quota = quota
        # The process's bounded CPU pool: the BM25 rerank of the recalled
        # windows runs there, off the event loop.
        self.cpu_runner = cpu_runner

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

    async def _ranked_windows(
        self,
        cleaned: str,
        *,
        limit: int,
    ) -> list[tuple[PoolHit, float]]:
        """The recalled windows in fused (vector + BM25) order, best first."""
        embedding = await self._embed(cleaned)
        if embedding is None:
            return []
        hits = await self.search_repository.vector_hits(
            embedding,
            model=self.embedder.model_name,
            limit=max(POOL_RECALL_LIMIT, limit),
            min_similarity=-1.0,
        )
        # Each window is keyed by its place in the vector order.
        order = list(range(len(hits)))
        _scores, _terms, fused = await self.cpu_runner(
            rerank_candidates,
            order,
            {position: hits[position].text for position in order},
            unique_query_terms(cleaned),
            k=POOL_RRF_K,
        )
        ranked = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
        return [(hits[position], score) for position, score in ranked]

    async def search_windows(self, query: str, *, limit: int) -> list[ScoredWindow]:
        """Return the best ``limit`` windows of the pool for ``query``.

        No similarity threshold and no per-memory collapse: the RRF order
        decides, the top ``limit`` windows are kept, and several windows of
        one memory may appear. Without a query vector nothing is found.
        """
        cleaned = " ".join(query.split())[:QUERY_MAX_CHARS]
        if not cleaned or limit <= 0:
            return []
        chosen = (await self._ranked_windows(cleaned, limit=limit))[:limit]
        found = {
            memory.memory_id: memory
            for memory in await self.memories.list_by_ids(
                list(dict.fromkeys(hit.memory_id for hit, _score in chosen))
            )
        }
        return [
            ScoredWindow(
                memory=found[hit.memory_id],
                chunk=hit.chunk,
                content=hit.text,
                score=round(score, 6),
            )
            for hit, score in chosen
            if hit.memory_id in found and found[hit.memory_id].status == "active"
        ]

    async def search(
        self,
        query: str,
        *,
        limit: int,
        exclude: frozenset[int] = frozenset(),
    ) -> list[ScoredMemory]:
        """Return whole pool memories in the order of their best window.

        The librarian's involuntary recall surfaces memories, not windows. No
        similarity threshold: the RRF order decides and the top ``limit``
        memories are kept. Without a query vector nothing is found.
        """
        cleaned = " ".join(query.split())[:QUERY_MAX_CHARS]
        if not cleaned or limit <= 0:
            return []
        best: dict[int, float] = {}
        for hit, score in await self._ranked_windows(cleaned, limit=limit + len(exclude)):
            best.setdefault(hit.memory_id, score)
        return await self._hydrate(list(best.items()), limit, exclude)

    async def similar(
        self,
        text: str,
        *,
        limit: int,
        min_similarity: float,
        exclude: frozenset[int] = frozenset(),
    ) -> list[ScoredMemory]:
        """Return pool memories semantically close to ``text`` (vector lane only).

        A memory scores as its closest window.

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
            model=self.embedder.model_name,
            limit=limit + len(exclude),
            min_similarity=min_similarity,
        )
        best: dict[int, float] = {}
        for hit in hits:
            best.setdefault(hit.memory_id, hit.score)
        return await self._hydrate(list(best.items()), limit, exclude)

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

    async def read(
        self,
        memory_id: int,
        *,
        before: int,
        after: int,
        trace_history: bool,
    ) -> MemoryReadSchema:
        """Read one pool memory with its neighbours and, optionally, its chain."""
        return await self.memories.read_memory(
            memory_id,
            before=before,
            after=after,
            trace_history=trace_history,
        )


__all__ = ["AgentMemoryPoolService", "ScoredMemory", "ScoredWindow"]
