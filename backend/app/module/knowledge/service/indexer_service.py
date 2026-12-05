"""Shared chunk indexing for files, memories, summaries, and history."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from app.module.knowledge.domain.chunking_domain import ChunkDraft
from app.module.knowledge.domain.contextual_retrieval_domain import (
    compose_contextual_text,
)
from app.module.knowledge.exception.domain_error import (
    EmbeddingConfigurationChangedError,
    EmbeddingProviderError,
)
from app.module.knowledge.model.chunk_model import SOURCE_FILE, ChunkModel
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.embedding_quota_protocol import (
    EmbeddingQuotaProtocol,
)
from app.shared.text.ngram import count_terms, term_frequencies

logger = logging.getLogger(__name__)

EmbeddingProgress = Callable[[int, int], Awaitable[None]]
IndexCheckpoint = Callable[[], Awaitable[None]]
EmbeddingRefresh = Callable[[], Awaitable[EmbedderProtocol]]

# Only an authentication failure can be fixed by reloading the provider
# configuration; every other status keeps the ordinary bounded retry.
_AUTH_STATUS_CODES = frozenset({401, 403})


class _ContextualDraft(ChunkDraft):
    """A file chunk draft plus its contextual-retrieval context.

    ``content`` and ``char_count`` describe the stored chunk text;
    ``token_count`` is the BM25 length of the contextual representation.
    """

    context: str


def _contextual_draft(draft: ChunkDraft, context: str | None) -> ChunkDraft:
    if context is None or not context.strip():
        return draft
    cleaned = context.strip()
    return _ContextualDraft(
        index=draft.index,
        content=draft.content,
        char_count=draft.char_count,
        token_count=count_terms(compose_contextual_text(cleaned, draft.content)),
        page_start=draft.page_start,
        page_end=draft.page_end,
        char_start=draft.char_start,
        char_end=draft.char_end,
        context=cleaned,
    )


def _draft_context(draft: ChunkDraft) -> str | None:
    return draft.context if isinstance(draft, _ContextualDraft) else None


def _index_text(draft: ChunkDraft) -> str:
    """The embedding and n-gram input: context plus content, or content."""
    return compose_contextual_text(_draft_context(draft), draft.content)


def sum_embedding_characters(drafts: Sequence[ChunkDraft]) -> int:
    """Return the exact input characters one embedding batch will send.

    Embedding usage is measured in characters, so the chunker's token estimate
    is deliberately ignored here. A contextualized draft sends its context too.
    """
    return sum(
        len(_index_text(draft)) if isinstance(draft, _ContextualDraft) else max(0, draft.char_count)
        for draft in drafts
    )


class IndexerService:
    """Persist chunks, n-grams, and optional vectors for one owner.

    Every row carries the owner id. Embedding calls run in bounded batches. A
    shared semaphore caps concurrent
    provider calls when several jobs use the same worker. Provider calls run
    concurrently up to that limit, while chunk persistence, checkpoints, and
    progress updates stay serialized on the caller's event loop because the
    SQLAlchemy session is not concurrency-safe. Transient provider failures get a
    small bounded retry with exponential backoff.

    An embedding failure never loses the text: when the provider is out of
    credits, rejects the key, is unreachable, or the account allowance is spent,
    the chunk is stored with its text and n-grams and a NULL ``embedding``. Such
    a row is *pending*; keyword search finds it at once and the worker's
    ``EmbeddingBackfill`` loop fills the vector in automatically once the
    provider and the allowance allow it. An authentication failure (401/403) may
    reload the provider once and retry, but only when the refreshed embedder
    keeps the job's original model and dimension. ``fail_on_embedding_error``
    (the durable ingestion worker) now only fails the job when such a refresh
    would switch model or dimension mid-job.
    """

    def __init__(
        self,
        chunk_repository: ChunkRepositoryProtocol,
        embedder: EmbedderProtocol,
        *,
        user_id: int | None,
        embedding_batch_size: int = 16,
        embedding_concurrency: int = 6,
        embedding_semaphore: asyncio.Semaphore | None = None,
        embedding_max_attempts: int = 3,
        embedding_retry_seconds: float = 0.25,
        fail_on_embedding_error: bool = False,
        embedding_refresh: EmbeddingRefresh | None = None,
        quota: EmbeddingQuotaProtocol | None = None,
    ) -> None:
        self.chunk_repository = chunk_repository
        self.embedder = embedder
        self.user_id = user_id
        self.embedding_batch_size = max(1, embedding_batch_size)
        self.embedding_concurrency = max(1, embedding_concurrency)
        self._embedding_slots = embedding_semaphore or asyncio.Semaphore(self.embedding_concurrency)
        self.embedding_max_attempts = max(1, embedding_max_attempts)
        self.embedding_retry_seconds = max(0.0, embedding_retry_seconds)
        self.fail_on_embedding_error = fail_on_embedding_error
        self.embedding_refresh = embedding_refresh
        self.quota = quota
        self._embedding_refresh_lock = asyncio.Lock()
        # Concurrent embedding batches within one job share this flag: the
        # first 401/403 reloads the provider once, and every later batch reuses
        # the same result instead of reloading again.
        self._embedding_refresh_attempted = False

    def _embedding_failure(self, exc: EmbeddingProviderError) -> None:
        if self.fail_on_embedding_error and isinstance(exc, EmbeddingConfigurationChangedError):
            raise exc
        logger.warning(
            "Embedding provider failed; indexing text now and leaving vectors "
            "pending for the backfill user_id=%s status=%s",
            self.user_id,
            exc.status_code,
        )

    async def _embeddings_allowed(self, drafts: Sequence[ChunkDraft]) -> bool:
        """Ask the account allowance before any provider call is scheduled.

        A spent allowance never fails ingestion: the chunks are stored with
        their text and n-grams (keyword search works) and left pending, and the
        backfill embeds them once root raises the grant or the period resets.
        """
        if self.quota is None:
            return True
        characters = sum_embedding_characters(drafts)
        if await self.quota.embedding_allowed(characters):
            return True
        logger.warning(
            "Embedding usage allowance exhausted; indexing text now and leaving "
            "vectors pending user_id=%s characters=%d",
            self.user_id,
            characters,
        )
        return False

    async def _no_embeddings(self, count: int) -> list[list[float] | None]:
        """Stand in for a provider batch when the allowance denies vectors."""
        return [None for _index in range(count)]

    async def _record_embedding_usage(
        self,
        drafts: Sequence[ChunkDraft],
        embeddings: Sequence[list[float] | None],
    ) -> None:
        """Record a successful provider batch against the lifetime counter."""
        if self.quota is None:
            return
        if not any(embedding is not None for embedding in embeddings):
            return
        characters = sum_embedding_characters(drafts)
        if characters <= 0:
            return
        await self.quota.record_embedding(characters)

    async def _refresh_after_auth_error(self, exc: EmbeddingProviderError) -> bool:
        """Reload the provider once and adopt only a same-shape embedder.

        A rotated key or a corrected base URL can make the job's startup
        snapshot fail with 401/403 while the database already holds the fixed
        configuration. Reloading is safe only when the refreshed embedder keeps
        the model and dimension the job started with; mixing two models or
        dimensions inside one file would leave incoherent vectors. In that case
        the job fails instead of swapping, and the next job starts from the new
        snapshot at the worker's batch boundary.
        """
        if self.embedding_refresh is None or self._embedding_refresh_attempted:
            return False
        async with self._embedding_refresh_lock:
            if self._embedding_refresh_attempted:
                return False
            self._embedding_refresh_attempted = True
            try:
                candidate = await self.embedding_refresh()
            except Exception:
                logger.exception(
                    "Could not refresh the embedding provider after an authentication failure"
                )
                return False
        current = self.embedder
        if candidate.model_name != current.model_name or candidate.dimension != current.dimension:
            raise EmbeddingConfigurationChangedError(
                "The embedding provider configuration changed model or dimension "
                f"during ingestion ({current.model_name}/{current.dimension} -> "
                f"{candidate.model_name}/{candidate.dimension}). The job keeps its "
                "original configuration and must be retried; the next job uses the "
                "new configuration.",
                status_code=exc.status_code,
            )
        self.embedder = candidate
        logger.info(
            "Embedding provider refreshed after HTTP %s; continuing model=%s dimension=%d",
            exc.status_code,
            candidate.model_name,
            candidate.dimension,
        )
        return True

    async def _embeddings(self, texts: list[str]) -> list[list[float] | None]:
        if self.embedder.dimension <= 0 or not texts:
            return [None for _text in texts]

        attempt = 1
        while True:
            try:
                async with self._embedding_slots:
                    vectors = await self.embedder.embed(texts)
                if len(vectors) != len(texts):
                    raise EmbeddingProviderError(
                        f"Embedding provider returned {len(vectors)} vectors for {len(texts)} texts"
                    )
            except EmbeddingProviderError as exc:
                if exc.status_code in _AUTH_STATUS_CODES:
                    try:
                        refreshed = await self._refresh_after_auth_error(exc)
                    except EmbeddingProviderError as changed:
                        self._embedding_failure(changed)
                        return [None for _text in texts]
                    if refreshed:
                        # One immediate retry per indexer; the flag inside the
                        # helper keeps a wrong replacement key from looping.
                        continue
                if attempt >= self.embedding_max_attempts:
                    self._embedding_failure(exc)
                    return [None for _text in texts]
                delay = self.embedding_retry_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "Embedding attempt %d/%d failed; retrying in %.2fs: %s",
                    attempt,
                    self.embedding_max_attempts,
                    delay,
                    exc,
                )
                if delay > 0:
                    await asyncio.sleep(delay)
                attempt += 1
                continue
            return [vector if vector else None for vector in vectors]

    async def index_chunks(
        self,
        *,
        source_kind: str,
        source_id: int,
        drafts: list[ChunkDraft],
        is_current: bool = True,
        progress: EmbeddingProgress | None = None,
        checkpoint: IndexCheckpoint | None = None,
        contexts: Sequence[str | None] | None = None,
        rebuild_job_id: int | None = None,
    ) -> int:
        """Index every draft in bounded batches and return the chunk count.

        ``is_current`` is false while a durable job stages a new file version;
        the publish step flips all staged chunks visible at once. ``progress``
        receives ``(processed, total)`` after each batch so the worker can keep
        the job row's counter and progress bar moving without per-chunk writes.
        ``checkpoint`` commits the worker's transaction after each batch, which
        keeps a long embedding pass from holding one database transaction open.

        ``contexts`` (file chunks only, aligned with ``drafts``) adds the
        contextual-retrieval context: the stored ``content`` stays the draft
        text, while the embedding, n-grams, and BM25 length use
        ``context + "\\n\\n" + content``. A ``None`` entry indexes the plain
        text exactly as before.

        ``rebuild_job_id`` stages the rows for a file-index rebuild: they stay
        non-current and invisible to every search until the job swaps them in.
        """
        total = len(drafts)
        if total == 0:
            return 0
        if rebuild_job_id is not None and (is_current or source_kind != SOURCE_FILE):
            raise ValueError("a rebuild stages non-current file chunks only")
        if contexts is not None:
            if source_kind != SOURCE_FILE:
                raise ValueError("contextual retrieval applies to file chunks only")
            if len(contexts) != total:
                raise ValueError("contexts must align with drafts")
            drafts = [
                _contextual_draft(draft, context)
                for draft, context in zip(drafts, contexts, strict=True)
            ]

        embeddings_allowed = await self._embeddings_allowed(drafts)
        batches = [
            drafts[start : start + self.embedding_batch_size]
            for start in range(0, total, self.embedding_batch_size)
        ]
        tasks = {
            asyncio.create_task(
                self._embeddings([_index_text(draft) for draft in batch])
                if embeddings_allowed
                else self._no_embeddings(len(batch))
            ): batch
            for batch in batches
        }
        pending = set(tasks)
        processed = 0
        try:
            while pending:
                done, pending = await asyncio.wait(
                    pending,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    batch = tasks[task]
                    embeddings = task.result()
                    await self._record_embedding_usage(batch, embeddings)
                    for draft, embedding in zip(batch, embeddings, strict=True):
                        chunk = ChunkModel(
                            user_id=self.user_id,
                            source_kind=source_kind,
                            source_id=source_id,
                            chunk_index=draft.index,
                            content=draft.content,
                            context=_draft_context(draft),
                            char_count=draft.char_count,
                            token_count=draft.token_count,
                            page_start=draft.page_start,
                            page_end=draft.page_end,
                            char_start=draft.char_start,
                            char_end=draft.char_end,
                            embedding=embedding,
                            embedding_model=(
                                self.embedder.model_name if embedding is not None else None
                            ),
                            is_current=is_current,
                            rebuild_job_id=rebuild_job_id,
                        )
                        await self.chunk_repository.add(chunk)
                        await self.chunk_repository.add_ngrams(
                            chunk.id,
                            dict(term_frequencies(_index_text(draft))),
                        )
                    processed += len(batch)
                    if checkpoint is not None:
                        await checkpoint()
                    if progress is not None:
                        await progress(processed, total)
        except BaseException:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            raise
        return total

    async def apply_contexts(
        self,
        chunks: Sequence[ChunkModel],
        contexts: Sequence[str | None],
    ) -> int:
        """Add contexts to existing file chunks and re-index them in place.

        Used by the explicit re-contextualize path. Only chunks with a new
        context change: their ``context``, n-grams, BM25 length, and vector
        are rebuilt from ``context + "\\n\\n" + content``; ``content`` and the
        chunk id stay the same. When the embedding provider or the allowance
        fails, the vector becomes pending (NULL) so the embedding backfill
        re-embeds it with the context. Returns the number of chunks updated.
        """
        pairs = [
            (chunk, context)
            for chunk, context in zip(chunks, contexts, strict=True)
            if context is not None and chunk.source_kind == SOURCE_FILE
        ]
        if not pairs:
            return 0
        drafts = [
            _contextual_draft(
                ChunkDraft(
                    index=chunk.chunk_index,
                    content=chunk.content,
                    char_count=chunk.char_count,
                    token_count=chunk.token_count,
                ),
                context,
            )
            for chunk, context in pairs
        ]
        embeddings_allowed = await self._embeddings_allowed(drafts)
        updated = 0
        for start in range(0, len(pairs), self.embedding_batch_size):
            batch_pairs = pairs[start : start + self.embedding_batch_size]
            batch_drafts = drafts[start : start + self.embedding_batch_size]
            embeddings = (
                await self._embeddings([_index_text(draft) for draft in batch_drafts])
                if embeddings_allowed
                else await self._no_embeddings(len(batch_drafts))
            )
            await self._record_embedding_usage(batch_drafts, embeddings)
            for (chunk, _context), draft, embedding in zip(
                batch_pairs, batch_drafts, embeddings, strict=True
            ):
                await self.chunk_repository.replace_contextual_index(
                    chunk.id,
                    context=_draft_context(draft) or "",
                    token_count=draft.token_count,
                    frequencies=dict(term_frequencies(_index_text(draft))),
                    embedding=embedding,
                    embedding_model=(self.embedder.model_name if embedding is not None else None),
                )
                updated += 1
        return updated

    async def index_many_sources(
        self,
        sources: Sequence[tuple[str, int, Sequence[ChunkDraft]]],
        *,
        is_current: bool = True,
        defer_embeddings: bool = False,
    ) -> int:
        """Embed windows from several sources in shared batches.

        Conversation-history backfill produces many short-lived one-window
        entries. Embedding each entry separately would turn a batch of messages
        into one provider call per message. This method flattens the windows
        across sources into the same bounded embedding batches used by file
        ingestion, then persists each row against its own source key. It keeps
        the single chunk/n-gram/embedding path while avoiding the backfill's
        per-message round trip.
        """
        items = [
            (source_kind, source_id, draft)
            for source_kind, source_id, drafts in sources
            for draft in drafts
        ]
        total = len(items)
        if total == 0:
            return 0

        # ``defer_embeddings`` stores text and n-grams only; the embedding
        # backfill fills the vectors later (a bulk seed must not block on the
        # provider).
        embeddings_allowed = not defer_embeddings and await self._embeddings_allowed(
            [draft for _kind, _id, draft in items]
        )
        batches = [
            items[start : start + self.embedding_batch_size]
            for start in range(0, total, self.embedding_batch_size)
        ]
        tasks = {
            asyncio.create_task(
                self._embeddings([draft.content for _kind, _id, draft in batch])
                if embeddings_allowed
                else self._no_embeddings(len(batch))
            ): batch
            for batch in batches
        }
        pending = set(tasks)
        try:
            while pending:
                done, pending = await asyncio.wait(
                    pending,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    batch = tasks[task]
                    embeddings = task.result()
                    await self._record_embedding_usage(
                        [draft for _kind, _id, draft in batch],
                        embeddings,
                    )
                    for (source_kind, source_id, draft), embedding in zip(
                        batch,
                        embeddings,
                        strict=True,
                    ):
                        chunk = ChunkModel(
                            user_id=self.user_id,
                            source_kind=source_kind,
                            source_id=source_id,
                            chunk_index=draft.index,
                            content=draft.content,
                            char_count=draft.char_count,
                            token_count=draft.token_count,
                            embedding=embedding,
                            embedding_model=(
                                self.embedder.model_name if embedding is not None else None
                            ),
                            is_current=is_current,
                        )
                        await self.chunk_repository.add(chunk)
                        await self.chunk_repository.add_ngrams(
                            chunk.id,
                            dict(term_frequencies(draft.content)),
                        )
        except BaseException:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            raise
        return total

    async def index_single(
        self,
        *,
        source_kind: str,
        source_id: int,
        content: str,
    ) -> int:
        """Index a memory or summary as one chunk."""
        draft = ChunkDraft(
            index=1,
            content=content,
            char_count=len(content),
            token_count=sum(term_frequencies(content).values()),
        )
        return await self.index_chunks(
            source_kind=source_kind,
            source_id=source_id,
            drafts=[draft],
        )
