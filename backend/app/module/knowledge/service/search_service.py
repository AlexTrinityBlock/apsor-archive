"""Vector-first retrieval: dot-product recall, in-memory BM25 rerank, RRF.

Every kind of source is its own pool, for diversity: files, memories, and
summaries each recall their own ``candidate_limit`` chunks by dot product, and
the conversation history recalls as many windows, so one kind can never crowd
another out. The pool size is also the upper bound of every result count.
Within each pool BM25 is computed in memory over only that pool's candidates,
with statistics taken from them (``domain/candidate_bm25_domain.py``),
reciprocal rank fusion combines the
vector order with the lexical order, and the top N of the pool are kept. There
is no similarity threshold anywhere. No inverted index is stored. Without a
query vector (no embedder, a spent allowance, or a provider failure) there are
no candidates and the search returns nothing.

Files shared with the caller (read-only, by another account) join the file
pool when the service is built with a ``shared`` source: their exact top
``candidate_limit`` chunks are recalled in a separate statement under the
recipient share scope, merged with the caller's own top ``candidate_limit``
file chunks, and the pool keeps the top ``candidate_limit`` of the union by
dot product, which is exactly the top of one scan over every visible file
chunk. BM25, RRF, and the per-kind result count then treat both alike.
"""

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Any, cast

from pydantic import ValidationError

from app.module.knowledge.domain.candidate_bm25_domain import rerank_candidates
from app.module.knowledge.domain.contextual_retrieval_domain import compose_contextual_text
from app.module.knowledge.domain.vector_search_domain import EXACT_SEARCH, VectorSearchSettings
from app.module.knowledge.exception.domain_error import EmbeddingProviderError, InvalidQueryError
from app.module.knowledge.model.chunk_model import (
    SOURCE_FILE,
    SOURCE_HISTORY,
    SOURCE_MEMORY,
    SOURCE_SUMMARY,
    ChunkModel,
)
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chunk_lane_protocol import ChunkLanesProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import (
    ChunkRepositoryProtocol,
    VectorCandidate,
)
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.embedding_quota_protocol import (
    EmbeddingQuotaProtocol,
)
from app.module.knowledge.protocol.file_repository_protocol import FileRepositoryProtocol
from app.module.knowledge.protocol.file_share_repository_protocol import SharedFileChunk
from app.module.knowledge.protocol.memory_repository_protocol import MemoryRepositoryProtocol
from app.module.knowledge.protocol.shared_search_protocol import (
    SharedFileSearchProtocol,
    SharedHit,
    SharedRecall,
)
from app.module.knowledge.protocol.summary_repository_protocol import SummaryRepositoryProtocol
from app.module.knowledge.protocol.vector_index_protocol import VectorSearchConfigProtocol
from app.module.knowledge.schema.search_schema import (
    FileSearchResultSchema,
    HistorySearchResultSchema,
    MatchSource,
    MemorySearchResultSchema,
    SearchResponseSchema,
    SearchStatsSchema,
    SummarySearchResultSchema,
)
from app.module.knowledge.service.cache_keys import user_cache_key, user_version_scope
from app.shared.cpu_runner import CpuRunner, run_inline
from app.shared.phase_timer import PhaseTimer
from app.shared.retrieval import (
    HISTORY_RESULT_LIMIT,
    HISTORY_RRF_K,
)
from app.shared.text.ngram import unique_query_terms

logger = logging.getLogger(__name__)

RRF_K = 60.0
SOURCE_ORDER = (SOURCE_FILE, SOURCE_MEMORY, SOURCE_SUMMARY)
KNOWLEDGE_SOURCE_KINDS = (SOURCE_FILE, SOURCE_MEMORY, SOURCE_SUMMARY)
# One recall pool per archive kind (diversity: no kind crowds out another).
POOL_KINDS = KNOWLEDGE_SOURCE_KINDS
HISTORY_SOURCE_KINDS = (SOURCE_HISTORY,)
# Bumped when shared files joined the file pool (search_v7): the key also
# carries the shared-file fingerprint, and no earlier response is reused.
SEARCH_CACHE_NAMESPACE = "search_v7"
# Each archive pool and the history recall get their own session.
SEARCH_LANES = len(POOL_KINDS) + 1


async def _gather_or_fail(*awaitables: Awaitable[Any]) -> list[Any]:
    """Run awaitables concurrently and return results in order.

    The first failure cancels the rest and is re-raised as itself, so callers
    see the same exception types a serial search raises, never an
    ``ExceptionGroup``.
    """
    tasks = [asyncio.ensure_future(awaitable) for awaitable in awaitables]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


# A recalled chunk: the caller's own row, or a shared file's text-only record.
RecalledChunk = ChunkModel | SharedFileChunk


class _Ranked:
    """One lane after the in-memory rerank: chunks, fused and lane scores."""

    def __init__(
        self,
        chunks: dict[int, RecalledChunk],
        fused: dict[int, float],
        vector_scores: dict[int, float],
        text_scores: dict[int, float],
        terms: list[str],
    ) -> None:
        self.chunks = chunks
        self.fused = fused
        self.vector_scores = vector_scores
        self.text_scores = text_scores
        self.terms = terms

    def ordered_ids(self) -> list[int]:
        return sorted(self.fused, key=lambda chunk_id: (-self.fused[chunk_id], chunk_id))


def _empty_ranked(terms: list[str]) -> _Ranked:
    return _Ranked({}, {}, {}, {}, terms)


def _merge_pools(pools: Sequence[_Ranked], terms: list[str]) -> _Ranked:
    """Union disjoint per-kind pools; each kind keeps its own RRF order."""
    merged = _empty_ranked(terms)
    used_terms: list[str] = []
    for pool in pools:
        merged.chunks.update(pool.chunks)
        merged.fused.update(pool.fused)
        merged.vector_scores.update(pool.vector_scores)
        merged.text_scores.update(pool.text_scores)
        used_terms.extend(term for term in pool.terms if term not in used_terms)
    merged.terms = used_terms or terms
    return merged


class SearchService:
    """Retrieve one owner's chunks vector-first, rerank in memory, hydrate sources."""

    def __init__(
        self,
        *,
        user_id: int,
        chunk_repository: ChunkRepositoryProtocol,
        file_repository: FileRepositoryProtocol,
        memory_repository: MemoryRepositoryProtocol,
        summary_repository: SummaryRepositoryProtocol,
        embedder: EmbedderProtocol,
        cache: CacheProtocol,
        cache_ttl_seconds: int,
        candidate_limit: int,
        vector_search: VectorSearchConfigProtocol | None = None,
        quota: EmbeddingQuotaProtocol | None = None,
        lanes: ChunkLanesProtocol | None = None,
        shared: SharedFileSearchProtocol | None = None,
        cpu_runner: CpuRunner = run_inline,
    ) -> None:
        self.user_id = user_id
        self.chunk_repository = chunk_repository
        self.file_repository = file_repository
        self.memory_repository = memory_repository
        self.summary_repository = summary_repository
        self.embedder = embedder
        self.cache = cache
        self.cache_ttl_seconds = cache_ttl_seconds
        self.candidate_limit = candidate_limit
        self.vector_search = vector_search
        self.quota = quota
        self.lanes = lanes
        # Files other accounts shared with this one; ``None`` searches only
        # the caller's own archive (every caller but Search and the agent).
        self.shared = shared
        # The process's bounded CPU pool (``state.cpu_runner``): the in-memory
        # BM25 rerank of each pool runs there, off the event loop.
        self.cpu_runner = cpu_runner

    async def _vector_search_settings(self) -> VectorSearchSettings:
        """The global exact/HNSW choice, read once per search."""
        if self.vector_search is None:
            return EXACT_SEARCH
        return await self.vector_search.get_settings()

    async def _query_embedding(self, query: str) -> list[float] | None:
        """Embed one query once for both the archive and history lanes.

        Only a provider call that returns a usable vector records usage. A
        denied allowance or a provider failure yields ``None``: no candidates.
        """
        if self.embedder.dimension <= 0:
            return None
        characters = max(1, len(query))
        if self.quota is not None and not await self.quota.embedding_allowed(characters):
            logger.warning(
                "Search skipped: embedding usage allowance exhausted user_id=%s characters=%d",
                self.user_id,
                characters,
            )
            return None
        try:
            vectors = await self.embedder.embed([query])
        except EmbeddingProviderError as exc:
            logger.warning("Search skipped: query embedding failed: %s", exc)
            return None
        if not vectors or not vectors[0]:
            return None
        if self.quota is not None:
            await self.quota.record_embedding(characters)
        return vectors[0]

    async def _recall_and_rerank(
        self,
        repository: ChunkRepositoryProtocol,
        embedding: list[float] | None,
        terms: list[str],
        *,
        limit: int,
        include_history: bool,
        source_kinds: Sequence[str],
        rrf_k: float,
        search: VectorSearchSettings,
        timer: PhaseTimer,
    ) -> _Ranked:
        """Cosine recall of ``limit`` chunks, then BM25 over those chunks only.

        There is no similarity threshold anywhere: every recalled candidate is
        ranked by RRF, and the caller keeps the top of that order.
        """
        with timer.phase("recall_history"):
            candidates, chunks = await self._recall(
                repository,
                embedding,
                limit=limit,
                include_history=include_history,
                source_kinds=source_kinds,
                search=search,
            )
        with timer.phase("rerank_history"):
            return await self._rerank(candidates, chunks, terms, rrf_k=rrf_k)

    async def _recall(
        self,
        repository: ChunkRepositoryProtocol,
        embedding: list[float] | None,
        *,
        limit: int,
        include_history: bool,
        source_kinds: Sequence[str],
        search: VectorSearchSettings,
    ) -> tuple[list[VectorCandidate], dict[int, RecalledChunk]]:
        """The top ``limit`` own chunks by dot product (exact or HNSW), hydrated."""
        if embedding is None:
            return [], {}
        candidates: list[VectorCandidate] = await repository.vector_candidates(
            embedding,
            model=self.embedder.model_name,
            limit=limit,
            include_history=include_history,
            source_kinds=source_kinds,
            search=search,
        )
        if not candidates:
            return [], {}
        loaded = await repository.get_by_ids([candidate.chunk_id for candidate in candidates])
        return candidates, {chunk.id: chunk for chunk in loaded}

    async def _rerank(
        self,
        candidates: Sequence[VectorCandidate],
        chunks: dict[int, RecalledChunk],
        terms: list[str],
        *,
        rrf_k: float,
    ) -> _Ranked:
        """BM25 over the recalled chunks only, fused with the vector order by RRF.

        The texts are read from the rows here, on the event loop; the scoring
        gets only plain strings and runs on the CPU pool.
        """
        if not candidates:
            return _empty_ranked(terms)
        vector_order = [
            candidate.chunk_id
            for candidate in sorted(candidates, key=lambda item: (-item.score, item.chunk_id))
            if candidate.chunk_id in chunks
        ]
        texts = {
            chunk_id: compose_contextual_text(chunks[chunk_id].context, chunks[chunk_id].content)
            for chunk_id in vector_order
        }
        text_scores, used_terms, fused = await self.cpu_runner(
            rerank_candidates, vector_order, texts, terms, k=rrf_k
        )
        vector_scores = {
            candidate.chunk_id: candidate.score
            for candidate in candidates
            if candidate.chunk_id in chunks
        }
        return _Ranked(chunks, fused, vector_scores, text_scores, used_terms)

    async def _history_hits(
        self,
        repository: ChunkRepositoryProtocol,
        embedding: list[float] | None,
        terms: list[str],
        search: VectorSearchSettings,
        timer: PhaseTimer,
    ) -> tuple[list[HistorySearchResultSchema], int]:
        """Recall the pool of history windows, BM25-score them in memory, rank them.

        No similarity threshold: the RRF order decides. Deleted conversations
        are excluded because their chunks are marked non-current.
        """
        ranked = await self._recall_and_rerank(
            repository,
            embedding,
            terms,
            limit=self.candidate_limit,
            include_history=False,
            source_kinds=HISTORY_SOURCE_KINDS,
            rrf_k=HISTORY_RRF_K,
            search=search,
            timer=timer,
        )
        results: list[HistorySearchResultSchema] = []
        for chunk_id in ranked.ordered_ids():
            chunk = ranked.chunks[chunk_id]
            if chunk.source_kind != SOURCE_HISTORY:
                continue
            text_score = ranked.text_scores.get(chunk_id, 0.0)
            vector_score = ranked.vector_scores[chunk_id]
            has_text_match = text_score > 0
            matched: list[MatchSource] = ["text", "vector"] if has_text_match else ["vector"]
            results.append(
                HistorySearchResultSchema(
                    entry_id=chunk.source_id,
                    chunk_id=chunk.id,
                    chunk=chunk.chunk_index,
                    content=chunk.content,
                    score=round(ranked.fused[chunk_id], 6),
                    matched_by=matched,
                    vector_score=round(vector_score, 6),
                    text_score=round(text_score, 6),
                )
            )
        return results, len(ranked.chunks)

    def _lanes(self) -> AbstractAsyncContextManager[list[ChunkRepositoryProtocol] | None]:
        """Return the lane scope, or a scope that yields ``None`` (serial)."""
        if self.lanes is None:
            return nullcontext(None)
        return self.lanes.lanes(SEARCH_LANES)

    async def _retrieve(
        self,
        lanes: list[ChunkRepositoryProtocol] | None,
        query: str,
        terms: list[str],
        *,
        include_history: bool,
        include_shared: bool,
        search: VectorSearchSettings,
        timer: PhaseTimer,
    ) -> tuple[_Ranked, list[HistorySearchResultSchema], int, int]:
        """Embed once, then run one pool per archive kind and the history pool.

        With lanes the four recalls run concurrently, each on its own session;
        without lanes they run in order on the request session, so no session
        ever runs two statements at once. The shared-file recall always runs
        on the request session (with lanes, right after its chunk count), and
        its candidates join the file pool before that pool is reranked.
        """
        with timer.phase("embed"):
            embedding = await self._query_embedding(query)

        async def recall(
            repository: ChunkRepositoryProtocol, kind: str
        ) -> tuple[list[VectorCandidate], dict[int, RecalledChunk]]:
            with timer.phase(f"recall_{kind}"):
                return await self._recall(
                    repository,
                    embedding,
                    limit=self.candidate_limit,
                    include_history=include_history,
                    source_kinds=(kind,),
                    search=search,
                )

        async def count_then_shared() -> tuple[int, SharedRecall]:
            # One session, one statement at a time: the count, then the recall.
            with timer.phase("count"):
                scanned = await self.chunk_repository.count_current()
            if self.shared is None or embedding is None or not include_shared:
                return scanned, SharedRecall([], {})
            with timer.phase("recall_shared"):
                return scanned, await self.shared.recall(
                    embedding, model=self.embedder.model_name, limit=self.candidate_limit
                )

        recalled: list[tuple[list[VectorCandidate], dict[int, RecalledChunk]]]
        if lanes is None:
            recalled = [await recall(self.chunk_repository, kind) for kind in POOL_KINDS]
            history, history_candidates = await self._history_hits(
                self.chunk_repository, embedding, terms, search, timer
            )
            scanned, shared = await count_then_shared()
        else:
            *pool_lanes, history_lane = lanes
            results = await _gather_or_fail(
                *(recall(lane, kind) for lane, kind in zip(pool_lanes, POOL_KINDS, strict=True)),
                self._history_hits(history_lane, embedding, terms, search, timer),
                count_then_shared(),
            )
            recalled = cast(
                list[tuple[list[VectorCandidate], dict[int, RecalledChunk]]],
                results[: len(POOL_KINDS)],
            )
            history, history_candidates = results[len(POOL_KINDS)]
            scanned, shared = results[-1]
        pools: list[_Ranked] = []
        with timer.phase("rerank"):
            for kind, (candidates, chunks) in zip(POOL_KINDS, recalled, strict=True):
                if kind == SOURCE_FILE and shared.candidates:
                    candidates, chunks = self._with_shared(candidates, chunks, shared)
                pools.append(await self._rerank(candidates, chunks, terms, rrf_k=RRF_K))
        return _merge_pools(pools, terms), history, history_candidates, scanned

    def _with_shared(
        self,
        candidates: list[VectorCandidate],
        chunks: dict[int, RecalledChunk],
        shared: SharedRecall,
    ) -> tuple[list[VectorCandidate], dict[int, RecalledChunk]]:
        """One file pool: the top ``candidate_limit`` of own and shared candidates.

        Both lists are top-``candidate_limit`` recalls by the same dot product
        in the same embedding space, so with exact search the top of their
        union equals one scan over every file chunk the caller may see (in
        HNSW mode the own part is approximate; the shared part is always
        exact). Chunk ids are global, so nothing collides.
        """
        merged = sorted(
            [*candidates, *shared.candidates],
            key=lambda item: (-item.score, item.chunk_id),
        )[: self.candidate_limit]
        pool_chunks: dict[int, RecalledChunk] = {}
        for candidate in merged:
            chunk = chunks.get(candidate.chunk_id) or shared.chunks.get(candidate.chunk_id)
            if chunk is not None:
                pool_chunks[candidate.chunk_id] = chunk
        return merged, pool_chunks

    async def search(
        self,
        query: str,
        *,
        result_number: int,
        include_history: bool,
        file_result_number: int | None = None,
        summary_result_number: int | None = None,
        history_result_number: int | None = None,
    ) -> SearchResponseSchema:
        """Search the archive and keep the top of the RRF order per kind.

        ``result_number`` caps memories; ``file_result_number`` and
        ``summary_result_number``, when given, replace it for files and
        summaries. History keeps ``history_result_number`` windows, or
        ``HISTORY_RESULT_LIMIT`` when omitted. No similarity threshold applies.
        """
        # Every count is capped by the candidate pool: a kind cannot return
        # more than it recalled, and a smaller pool lowers every bound with it.
        pool = self.candidate_limit
        memory_limit = min(result_number, pool)
        file_limit = min(
            file_result_number if file_result_number is not None else result_number, pool
        )
        summary_limit = min(
            summary_result_number if summary_result_number is not None else result_number, pool
        )
        history_limit = min(
            history_result_number if history_result_number is not None else HISTORY_RESULT_LIMIT,
            pool,
        )
        cleaned = " ".join(query.split())
        if not cleaned or len(cleaned) > 200:
            raise InvalidQueryError("query must contain between 1 and 200 characters.")
        terms = unique_query_terms(cleaned)
        if not terms:
            raise InvalidQueryError("query contains no searchable terms.")

        timer = PhaseTimer()
        with timer.phase("cache_key"):
            key, search, include_shared = await self._cache_key(
                cleaned,
                memory_limit=memory_limit,
                include_history=include_history,
                file_limit=file_limit,
                summary_limit=summary_limit,
                history_limit=history_limit,
            )
        with timer.phase("cache_get"):
            cached = await self.cache.get_json(key)
        if isinstance(cached, dict):
            try:
                response = SearchResponseSchema.model_validate(cached)
            except ValidationError:
                # After a deployment an old cache entry may lack new fields (for
                # example a summary's memory_count). Such a payload counts as a
                # cache miss so the user never sees a 500 before the TTL expires.
                logger.info("Discarding an incompatible cached search response.")
            else:
                self._log_phases(timer, cleaned, cached=True, chunks=0)
                return response

        started = time.perf_counter()
        async with self._lanes() as lanes:
            (
                archive,
                history_results,
                history_vector_candidates,
                chunks_scanned,
            ) = await self._retrieve(
                lanes,
                cleaned,
                terms,
                include_history=include_history,
                include_shared=include_shared,
                search=search,
                timer=timer,
            )

        with timer.phase("hydrate"):
            response = await self._hydrate(
                cleaned,
                archive,
                history_results,
                result_number=result_number,
                include_history=include_history,
                limits=(file_limit, memory_limit, summary_limit, history_limit),
                history_vector_candidates=history_vector_candidates,
                chunks_scanned=chunks_scanned,
                started=started,
            )
        with timer.phase("cache_set"):
            await self.cache.set_json(
                key,
                cast(dict[str, object], response.model_dump(mode="json")),
                self.cache_ttl_seconds,
            )
        self._log_phases(timer, cleaned, cached=False, chunks=len(archive.chunks))
        return response

    def _log_phases(self, timer: PhaseTimer, query: str, *, cached: bool, chunks: int) -> None:
        """One INFO line per search: where its time went, never the query text."""
        logger.info(
            "search phases user_id=%s query_chars=%d cached=%s chunks=%d total_ms=%d %s",
            self.user_id,
            len(query),
            cached,
            chunks,
            timer.total_ms(),
            timer.render(),
        )

    async def _cache_key(
        self,
        cleaned: str,
        *,
        memory_limit: int,
        include_history: bool,
        file_limit: int,
        summary_limit: int,
        history_limit: int,
    ) -> tuple[str, VectorSearchSettings, bool]:
        """The response cache key, the vector settings, and whether shared files join."""
        search = await self._vector_search_settings()
        version = await self.cache.get_version(user_version_scope(self.user_id))
        # The shared part of the key: visible share ids, each sharing owner's
        # index version and name. A revoked share or any owner change is a new
        # key, so no cached shared hit outlives its share. The key stays in
        # the caller's own namespace, so it is never served to another account.
        # A search that keeps no file results (history-only callers) never
        # reads shared files at all.
        include_shared = self.shared is not None and file_limit > 0
        shared_fingerprint = (
            await self.shared.cache_fingerprint()
            if self.shared is not None and include_shared
            else "-"
        )
        key = user_cache_key(
            self.user_id,
            version,
            SEARCH_CACHE_NAMESPACE,
            cleaned,
            str(memory_limit),
            str(include_history),
            f"files={file_limit}",
            f"summaries={summary_limit}",
            f"history={history_limit}",
            f"shared={shared_fingerprint}",
            f"vector={search.cache_token()}",
        )
        return key, search, include_shared

    async def _hydrate(
        self,
        cleaned: str,
        archive: _Ranked,
        history_results: list[HistorySearchResultSchema],
        *,
        result_number: int,
        include_history: bool,
        limits: tuple[int, int, int, int],
        history_vector_candidates: int,
        chunks_scanned: int,
        started: float,
    ) -> SearchResponseSchema:
        """Keep the top of each kind, load their sources, and build the response."""
        file_limit, memory_limit, summary_limit, history_limit = limits
        grouped: dict[str, list[tuple[RecalledChunk, float, set[str]]]] = defaultdict(list)
        for chunk_id in archive.ordered_ids():
            chunk = archive.chunks[chunk_id]
            matched = {"vector"}
            if archive.text_scores.get(chunk_id, 0.0) > 0:
                matched.add("text")
            grouped[chunk.source_kind].append((chunk, archive.fused[chunk_id], matched))

        history_results = history_results[:history_limit]
        file_chunks = grouped[SOURCE_FILE][:file_limit]
        memory_chunks = grouped[SOURCE_MEMORY][:memory_limit]
        summary_chunks = grouped[SOURCE_SUMMARY][:summary_limit]
        text_matches = sum(1 for score in archive.text_scores.values() if score > 0)

        own_file_ids = [
            chunk.source_id
            for chunk, _score, _matched in file_chunks
            if isinstance(chunk, ChunkModel)
        ]
        shared_file_chunks = [
            chunk for chunk, _score, _matched in file_chunks if isinstance(chunk, SharedFileChunk)
        ]
        files = {file.id: file for file in await self.file_repository.list_by_ids(own_file_ids)}
        shared_hits: dict[int, SharedHit] = (
            await self.shared.hits(shared_file_chunks)
            if self.shared is not None and shared_file_chunks
            else {}
        )
        memories = {
            memory.id: memory
            for memory in await self.memory_repository.list_by_ids(
                [chunk.source_id for chunk, _score, _matched in memory_chunks]
            )
        }
        summaries = {
            summary.id: summary
            for summary in await self.summary_repository.list_by_ids(
                [chunk.source_id for chunk, _score, _matched in summary_chunks]
            )
        }

        file_results: list[FileSearchResultSchema] = []
        for chunk, score, matched in file_chunks:
            if isinstance(chunk, SharedFileChunk):
                hit = shared_hits.get(chunk.id)
                if hit is None:
                    continue
                file_results.append(
                    FileSearchResultSchema(
                        file_id=hit.file.id,
                        raw_file_path=hit.display_path,
                        file_name=hit.file.file_name,
                        update_time=hit.file.updated_at,
                        chunk=chunk.chunk_index,
                        chunk_id=chunk.id,
                        content=chunk.content,
                        is_current=True,
                        score=round(score, 6),
                        matched_by=self._matched(matched),
                        page_start=chunk.page_start,
                        page_end=chunk.page_end,
                        shared=hit.origin,
                    )
                )
                continue
            file = files.get(chunk.source_id)
            if file is None:
                continue
            file_results.append(
                FileSearchResultSchema(
                    file_id=file.id,
                    raw_file_path=file.raw_file_path,
                    file_name=file.file_name,
                    update_time=file.updated_at,
                    chunk=chunk.chunk_index,
                    chunk_id=chunk.id,
                    content=chunk.content,
                    is_current=file.is_current,
                    score=round(score, 6),
                    matched_by=self._matched(matched),
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                )
            )

        memory_results: list[MemorySearchResultSchema] = []
        for chunk, score, matched in memory_chunks:
            memory = memories.get(chunk.source_id)
            if memory is None:
                continue
            memory_results.append(
                MemorySearchResultSchema(
                    memory_id=memory.id,
                    title=memory.title,
                    update_time=memory.memory_time,
                    chunk=chunk.chunk_index,
                    chunk_id=chunk.id,
                    content=chunk.content,
                    memory_chars=len(memory.content),
                    status=memory.status,
                    score=round(score, 6),
                    matched_by=self._matched(matched),
                )
            )

        summary_results: list[SummarySearchResultSchema] = []
        for chunk, score, matched in summary_chunks:
            summary = summaries.get(chunk.source_id)
            if summary is None:
                continue
            summary_results.append(
                SummarySearchResultSchema(
                    memory_summary_id=summary.id,
                    update_time=summary.period_end,
                    chunk=chunk.chunk_index,
                    chunk_id=chunk.id,
                    content=chunk.content,
                    summary_chars=len(summary.content),
                    period_start=summary.period_start,
                    period_end=summary.period_end,
                    themes=list(summary.themes),
                    memory_count=summary.memory_count,
                    source_memory_ids=list(summary.source_memory_ids),
                    score=round(score, 6),
                    matched_by=self._matched(matched),
                )
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        response = SearchResponseSchema(
            query=cleaned,
            result_number=result_number,
            include_history=include_history,
            elapsed_ms=elapsed_ms,
            stats=SearchStatsSchema(
                text_candidates=text_matches,
                vector_candidates=len(archive.chunks),
                merged=len(archive.chunks),
                deduplicated=text_matches,
                chunks_scanned=chunks_scanned,
                terms=archive.terms,
                history_vector_candidates=history_vector_candidates,
                history_selected=len(history_results),
            ),
            file_results=file_results,
            memory_results=memory_results,
            summary_results=summary_results,
            history_results=history_results,
        )
        return response

    @staticmethod
    def _matched(matched: set[str]) -> list[MatchSource]:
        if matched == {"text", "vector"}:
            return ["text", "vector"]
        if "text" in matched:
            return ["text"]
        if "vector" in matched:
            return ["vector"]
        return []
