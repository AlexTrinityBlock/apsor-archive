"""Composition root for the knowledge slice.

Every private-archive service is built for one acting account. The FastAPI
``get_*_service`` dependencies resolve that account with
``require_authenticated`` and pass its ``user_id`` down. Worker and agent
callers use the explicit ``build_*`` functions with the owner they already
resolved.

Global configuration services (providers, ingestion runtime) are root-only and
read the singleton config rows through the root request context or a
``system_session``.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from typing import Any, cast

from fastapi import Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import State

from app.dependency.auth import (
    require_authenticated,
    require_root,
    require_stateless_authenticated,
)
from app.infrastructure.ai.anthropic_vision import AnthropicVisionExtractor
from app.infrastructure.ai.fallbacks import FallbackVisionExtractor
from app.infrastructure.ai.gemini_vision import GeminiVisionExtractor
from app.infrastructure.ai.probe import ProviderProbe
from app.infrastructure.ai.provider_factory import ProviderClientTester, ProviderFactory
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.ai.user_models import (
    ChatAssignment,
    backup_values,
    build_user_text_generator,
    endpoint_label,
    load_assignment,
    slot_values,
    usable_endpoint,
)
from app.infrastructure.ai.vision_extractor import (
    DeepSeekVisionExtractor,
    NullVisionExtractor,
)
from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import (
    Database,
    get_db_session,
    system_session,
)
from app.infrastructure.net.url_fetcher import GuardedUrlFetcher
from app.infrastructure.queue.rabbitmq import RabbitMQJobConsumer, RabbitMQJobNotifier
from app.module.auth.dependencies import build_auth_service
from app.module.auth.repository.auth_repository import UserRepository
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.quota_service import AccountQuotaService
from app.module.knowledge.domain.file_index_domain import SearchLimits
from app.module.knowledge.domain.ingest_config_domain import (
    IngestRuntimeConfig,
    normalize_vision_description_language,
)
from app.module.knowledge.domain.ingest_progress_domain import ProgressTracker
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.domain.share_domain import AccountRef
from app.module.knowledge.domain.vector_search_domain import VectorSearchSettings
from app.module.knowledge.domain.vision_prompt_domain import (
    DEFAULT_VISION_DOCUMENT_PROMPT,
    DEFAULT_VISION_IMAGE_PROMPT,
)
from app.module.knowledge.exception.domain_error import AiNotConfiguredError
from app.module.knowledge.model.file_index_model import REQUESTED_BY_SYSTEM
from app.module.knowledge.model.memory_model import MEMORY_SUBJECT_AGENT, MEMORY_SUBJECT_USER
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.embedding_quota_protocol import EmbeddingQuotaProtocol
from app.module.knowledge.protocol.file_storage_protocol import FileStorageProtocol
from app.module.knowledge.protocol.job_notifier_protocol import (
    JobNotifierProtocol,
    NullJobNotifier,
)
from app.module.knowledge.protocol.progress_bus_protocol import (
    NullProgressBus,
    ProgressBusProtocol,
    UrlDownloadProgressBusProtocol,
)
from app.module.knowledge.protocol.provider_tester_protocol import ProviderTesterProtocol
from app.module.knowledge.protocol.secret_cipher_protocol import SecretCipherProtocol
from app.module.knowledge.protocol.text_generator_protocol import (
    AiCompletion,
    BriefTextGeneratorProtocol,
    TextGeneratorProtocol,
)
from app.module.knowledge.protocol.url_fetcher_protocol import UrlFetcherProtocol
from app.module.knowledge.protocol.vision_extractor_protocol import VisionExtractorProtocol
from app.module.knowledge.repository.agent_memory_search_repository import (
    AgentMemorySearchRepository,
)
from app.module.knowledge.repository.chunk_lane_repository import ChunkRepositoryLanes
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from app.module.knowledge.repository.file_index_repository import (
    FileIndexConfigRepository,
    FileIndexJobQueue,
    FileIndexRepository,
    load_search_limits,
)
from app.module.knowledge.repository.file_repository import FileRepository
from app.module.knowledge.repository.file_share_repository import (
    FileShareRepository,
    SharedItemRepository,
)
from app.module.knowledge.repository.file_thumbnail_repository import (
    FileThumbnailRepository,
)
from app.module.knowledge.repository.folder_repository import FolderRepository
from app.module.knowledge.repository.ingest_config_repository import (
    IngestConfigRepository,
)
from app.module.knowledge.repository.ingest_job_repository import IngestJobRepository
from app.module.knowledge.repository.memory_repository import (
    LifeStoryMemoryRepository,
    MemoryRepository,
    StoryMemoryRepository,
)
from app.module.knowledge.repository.model_assignment_repository import (
    ModelAssignmentRepository,
)
from app.module.knowledge.repository.provider_config_repository import (
    ProviderConfigRepository,
)
from app.module.knowledge.repository.stats_repository import StatsRepository
from app.module.knowledge.repository.storage_cleanup_repository import (
    StorageCleanupRepository,
    StorageCleanupRunRepository,
)
from app.module.knowledge.repository.summary_repository import SummaryRepository
from app.module.knowledge.repository.trash_repository import TrashRepository
from app.module.knowledge.repository.url_download_repository import (
    UrlDownloadQueueRepository,
    UrlDownloadRepository,
)
from app.module.knowledge.repository.vector_index_repository import (
    ChunkMaintenanceRepository,
    VectorIndexRepository,
    VectorSearchConfigRepository,
)
from app.module.knowledge.schema.memory_schema import MemoryPool, SummarySchema
from app.module.knowledge.service.agent_memory_pool_service import AgentMemoryPoolService
from app.module.knowledge.service.ai_service import AiService
from app.module.knowledge.service.chat_upload_service import ChatUploadService
from app.module.knowledge.service.chunk_contextualizer import ChunkContextualizer
from app.module.knowledge.service.chunk_range_backfill import ChunkRangeBackfill
from app.module.knowledge.service.embedding_backfill import EmbeddingBackfill
from app.module.knowledge.service.embedding_backfill_status import (
    EmbeddingBackfillStatusService,
)
from app.module.knowledge.service.embedding_reindexer import EmbeddingReindexer
from app.module.knowledge.service.embedding_seed_service import EmbeddingSeedService
from app.module.knowledge.service.file_index_rebuild_worker import (
    FileIndexRebuildWorker,
    RebuildTools,
)
from app.module.knowledge.service.file_index_service import (
    FileIndexAdminService,
    FileIndexRebuildService,
    FileIndexSettingsService,
    queue_outdated_rebuilds,
)
from app.module.knowledge.service.file_move_service import FileMoveService
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.file_share_service import (
    FileShareService,
    SharedWithMeService,
)
from app.module.knowledge.service.history_chunk_store import HistoryChunkStore
from app.module.knowledge.service.indexer_service import IndexerService
from app.module.knowledge.service.ingest_job_service import IngestJobService, IngestWorker
from app.module.knowledge.service.ingest_progress_service import IngestProgressService
from app.module.knowledge.service.ingest_settings_service import IngestSettingsService
from app.module.knowledge.service.life_story_memory_service import LifeStoryMemoryService
from app.module.knowledge.service.memory_service import MemoryService
from app.module.knowledge.service.metered_text_generator import MeteredTextGenerator
from app.module.knowledge.service.model_assignment_service import (
    ModelAssignmentService,
)
from app.module.knowledge.service.page_reindex_service import (
    PageReindexer,
    PageReindexService,
)
from app.module.knowledge.service.provider_config_service import ProviderConfigService
from app.module.knowledge.service.provider_error_notice_service import (
    ProviderErrorNoticeService,
)
from app.module.knowledge.service.recontextualize_service import (
    FileContextService,
    Recontextualizer,
)
from app.module.knowledge.service.related_memory_service import RelatedMemoryService
from app.module.knowledge.service.search_service import SearchService
from app.module.knowledge.service.shared_search_service import SharedFileSearch
from app.module.knowledge.service.stats_service import StatsService
from app.module.knowledge.service.storage_cleanup_service import (
    OwnerScope,
    StorageCleanupAdminService,
    StorageCleanupNoticeService,
    StorageCleanupWorker,
)
from app.module.knowledge.service.story_memory_service import StoryMemoryService
from app.module.knowledge.service.summary_service import SummaryService
from app.module.knowledge.service.text_edit_service import TextEditService, TextEditTools
from app.module.knowledge.service.thumbnail_backfill import FileThumbnailBackfill
from app.module.knowledge.service.timeline_service import TimelineService
from app.module.knowledge.service.trash_service import TrashPurgeService, TrashService
from app.module.knowledge.service.url_download_service import (
    UrlDownloadProgressService,
    UrlDownloadService,
    UrlDownloadWorker,
)
from app.module.knowledge.service.vector_maintenance_worker import VectorMaintenanceWorker
from app.module.knowledge.service.vector_search_service import VectorSearchSettingsService
from app.module.knowledge.service.window_reindex_worker import (
    WindowReindexTools,
    WindowReindexWorker,
)
from app.shared.cpu_runner import CpuRunner, executor_cpu_runner, state_cpu_runner


def get_cache(request: Request) -> CacheProtocol:
    return cast(CacheProtocol, request.app.state.cache)


def get_ai_runtime(request: Request) -> AiRuntime:
    return cast(AiRuntime, request.app.state.ai_runtime)


def get_secret_cipher(request: Request) -> SecretCipherProtocol:
    return cast(SecretCipherProtocol, request.app.state.secret_cipher)


def get_app_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_embedder(request: Request) -> EmbedderProtocol:
    return get_ai_runtime(request).embedder


def get_text_generator(request: Request) -> TextGeneratorProtocol:
    return get_ai_runtime(request).text_generator


def get_storage(request: Request) -> FileStorageProtocol:
    return cast(FileStorageProtocol, request.app.state.storage)


def _vision_extractor_for_state(
    state: State,
    assignment: ChatAssignment,
) -> VisionExtractorProtocol:
    """Select vision extraction from the account's auxiliary endpoint(s).

    Selection follows the resolved auxiliary row, exactly like background text
    generation: the assigned row id is looked up in the runtime chain, and only
    that row's provider family decides between the Anthropic and DeepSeek
    extractors. When the auxiliary slot also has a usable explicit backup, the
    extractor is a :class:`FallbackVisionExtractor` that switches to it on any
    primary failure. There is no scan for "some usable provider" and no
    fallback to ``runtime.chat_config``: an account with no usable auxiliary
    endpoint gets :class:`NullVisionExtractor` and the existing
    ``ai_not_configured`` behaviour. The ``app.state.vision_extractor`` test
    seam still wins before any of this.
    """
    override = getattr(state, "vision_extractor", None)
    if override is not None:
        return cast(VisionExtractorProtocol, override)
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    entries: list[tuple[str, VisionExtractorProtocol]] = []
    # Endpoint defaults (model and effort) apply exactly as for text calls.
    primary_config = usable_endpoint(runtime, slot_values(assignment, "auxiliary"))
    if primary_config is not None:
        primary = _vision_extractor_for_config(settings, primary_config)
        if primary is not None:
            entries.append((endpoint_label("auxiliary", "primary", primary_config), primary))
    backup_config = usable_endpoint(runtime, backup_values(assignment, "auxiliary"))
    if backup_config is not None:
        backup = _vision_extractor_for_config(settings, backup_config)
        if backup is not None:
            entries.append((endpoint_label("auxiliary", "backup", backup_config), backup))
    if not entries:
        return NullVisionExtractor()
    if len(entries) == 1:
        return entries[0][1]
    return FallbackVisionExtractor(
        entries,
        reporter=getattr(runtime, "reporter", None),
        log_context={"user_id": assignment.user_id, "slot": "auxiliary"},
    )


def _vision_extractor_for_config(
    settings: Settings,
    config: ProviderConfig,
) -> VisionExtractorProtocol | None:
    """Build the provider-family extractor for one resolved endpoint."""
    if not config.model or not config.api_key:
        return None
    if config.provider == "anthropic":
        return AnthropicVisionExtractor(
            api_key=config.api_key,
            base_url=config.base_url or settings.anthropic_base_url,
            model=config.model,
            timeout_seconds=settings.anthropic_timeout_seconds,
            reasoning_effort=config.reasoning_effort,
        )
    if config.provider == "gemini":
        return GeminiVisionExtractor(
            api_key=config.api_key,
            base_url=config.base_url or settings.gemini_base_url,
            model=config.model,
            timeout_seconds=settings.gemini_timeout_seconds,
            reasoning_effort=config.reasoning_effort,
        )
    if config.provider == "openai":
        return DeepSeekVisionExtractor(
            api_key=config.api_key,
            base_url=config.base_url or settings.openai_base_url,
            model=config.model,
            timeout_seconds=settings.openai_timeout_seconds,
            openai_native=True,
            reasoning_effort=config.reasoning_effort,
        )
    if config.provider == "deepseek":
        return DeepSeekVisionExtractor(
            api_key=config.api_key,
            base_url=config.base_url or settings.deepseek_base_url,
            model=config.model,
            timeout_seconds=settings.deepseek_timeout_seconds,
        )
    return None


def _make_cpu_runner(
    pool: ThreadPoolExecutor,
    slots: asyncio.Semaphore,
) -> CpuRunner:
    """Adapt a bounded thread pool to the file service's async CPU hook.

    The pool may be sized above the current setting so it can be reused after a
    database setting change; ``slots`` is the per-worker concurrency gate that
    actually limits extraction work. New jobs get the current gate while jobs
    already in flight finish with the gate they started with.
    """

    run_on_pool = executor_cpu_runner(pool)

    async def run_cpu(
        func: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        async with slots:
            return await run_on_pool(func, *args, **kwargs)

    return run_cpu


def _build_indexer(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    embedding_semaphore: asyncio.Semaphore | None = None,
    fail_on_embedding_error: bool = False,
    embedding_refresh: Callable[[], Awaitable[EmbedderProtocol]] | None = None,
) -> tuple[ChunkRepository, IndexerService]:
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    chunk_repository = ChunkRepository(session, user_id)
    indexer = IndexerService(
        chunk_repository,
        runtime.embedder,
        user_id=user_id,
        embedding_batch_size=settings.ingest_embedding_batch_size,
        embedding_concurrency=settings.ingest_embedding_concurrency,
        embedding_semaphore=embedding_semaphore,
        embedding_max_attempts=settings.ingest_embedding_max_attempts,
        embedding_retry_seconds=settings.ingest_embedding_retry_seconds,
        fail_on_embedding_error=fail_on_embedding_error,
        embedding_refresh=embedding_refresh,
        quota=AccountQuotaService(cast(Database, state.db), user_id),
    )
    return chunk_repository, indexer


async def build_file_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    runtime_config: IngestRuntimeConfig | None = None,
    vision_description_language: str | None = None,
    vision_image_prompt: str | None = None,
    vision_document_prompt: str | None = None,
    cpu_runner: CpuRunner | None = None,
    embedding_semaphore: asyncio.Semaphore | None = None,
    fail_on_embedding_error: bool = False,
    embedding_refresh: Callable[[], Awaitable[EmbedderProtocol]] | None = None,
    progress_tracker: ProgressTracker | None = None,
    context_semaphore: asyncio.Semaphore | None = None,
    search_limits: SearchLimits | None = None,
) -> FileService:
    """Compose a file service for one owner, for requests, workers, and tools.

    Search result counts come from the global ``file_index_config`` row, read
    fresh in the caller's session (the table is read-all) unless
    ``search_limits`` is given.

    ``context_semaphore`` is supplied only by the durable worker (and the
    re-contextualize command). With it, and with
    ``APSOR_CONTEXTUAL_RETRIEVAL_ENABLED``, the service generates a retrieval
    context per file chunk on the account's auxiliary endpoint; request-path
    services never do.

    Titles, tags, document analysis, and extraction use the account's auxiliary
    endpoint, read from ``app_user`` in the caller's session. An unassigned,
    inactive, or keyless slot yields the null generator, so the existing
    ``ai_not_configured`` behaviour is preserved without falling back to another
    provider. Vision follows the same resolved auxiliary row.

    ``embedding_refresh`` is supplied only by the durable worker. It lets the
    indexer recover from one mid-job 401/403 without switching the model or
    dimension underneath a running job. ``progress_tracker`` is also
    worker-only: request-path and agent ingestion stay indeterminate, while a
    durable job shares one tracker between extraction and the progress reporter.

    The upload limit is the ``runtime_config`` snapshot's when one is given
    (the worker's per-job snapshot, or the upload route's), otherwise the
    ``ingest_config`` row read fresh in the caller's session, so a change root
    makes applies to the next service built in either process.
    """
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    assignment = await load_assignment(session, user_id)
    built = build_user_text_generator(runtime, assignment, slot="auxiliary")
    if vision_description_language is not None:
        resolved_vision_language = normalize_vision_description_language(
            vision_description_language
        )
    elif runtime_config is not None:
        resolved_vision_language = runtime_config.vision_description_language
    else:
        resolved_vision_language = normalize_vision_description_language(
            settings.vision_description_language
        )
    resolved_image_prompt = (
        vision_image_prompt
        if vision_image_prompt is not None
        else (
            runtime_config.vision_image_prompt
            if runtime_config is not None
            else DEFAULT_VISION_IMAGE_PROMPT
        )
    )
    resolved_document_prompt = (
        vision_document_prompt
        if vision_document_prompt is not None
        else (
            runtime_config.vision_document_prompt
            if runtime_config is not None
            else DEFAULT_VISION_DOCUMENT_PROMPT
        )
    )
    max_upload_bytes = (
        runtime_config.max_upload_bytes
        if runtime_config is not None
        else await load_upload_limit(session, settings)
    )
    chunk_repository = ChunkRepository(session, user_id)
    quota = AccountQuotaService(cast(Database, state.db), user_id)
    indexer = IndexerService(
        chunk_repository,
        runtime.embedder,
        user_id=user_id,
        embedding_batch_size=settings.ingest_embedding_batch_size,
        embedding_concurrency=(
            runtime_config.embedding_concurrency
            if runtime_config is not None
            else settings.ingest_embedding_concurrency
        ),
        embedding_semaphore=embedding_semaphore,
        embedding_max_attempts=settings.ingest_embedding_max_attempts,
        embedding_retry_seconds=settings.ingest_embedding_retry_seconds,
        fail_on_embedding_error=fail_on_embedding_error,
        embedding_refresh=embedding_refresh,
        quota=quota,
    )
    text_generator = MeteredTextGenerator(built.generator, quota)
    contextualizer = (
        build_chunk_contextualizer(
            settings,
            MeteredTextGenerator(_context_generator(state, built.generator), quota),
            user_id=user_id,
            semaphore=context_semaphore,
        )
        if context_semaphore is not None and settings.contextual_retrieval_enabled
        else None
    )
    return FileService(
        user_id=user_id,
        file_repository=FileRepository(session, user_id),
        folder_repository=FolderRepository(session, user_id),
        chunk_repository=chunk_repository,
        indexer=indexer,
        storage=cast(FileStorageProtocol, state.storage),
        cache=cast(CacheProtocol, state.cache),
        text_generator=text_generator,
        vision_extractor=_vision_extractor_for_state(state, assignment),
        vision_description_language=resolved_vision_language,
        vision_image_prompt=resolved_image_prompt,
        vision_document_prompt=resolved_document_prompt,
        search_limits=(
            search_limits if search_limits is not None else await load_search_limits(session)
        ),
        max_chunks=settings.max_chunks_per_file,
        max_upload_bytes=max_upload_bytes,
        max_text_bytes=settings.max_text_bytes,
        vision_max_pages=settings.vision_max_pages,
        pdf_text_threshold=settings.pdf_text_threshold,
        chat_quota=quota,
        cpu_runner=cpu_runner,
        progress_tracker=progress_tracker,
        thumbnail_repository=FileThumbnailRepository(session, user_id),
        # Tests may inject ``app.state.thumbnail_renderer`` as an offline seam.
        thumbnail_renderer=getattr(state, "thumbnail_renderer", None),
        contextualizer=contextualizer,
        ingest_job_repository=IngestJobRepository(session, user_id),
    )


def build_chunk_contextualizer(
    settings: Settings,
    generator: BriefTextGeneratorProtocol,
    *,
    user_id: int,
    semaphore: asyncio.Semaphore | None,
) -> ChunkContextualizer:
    """Compose the per-owner contextual-retrieval generator.

    ``generator`` is the account's metered auxiliary endpoint, so context
    calls count against the account's chat allowance like summaries and
    titles, and an unassigned slot yields no contexts (never a fallback).
    """
    return ChunkContextualizer(
        generator,
        user_id=user_id,
        semaphore=semaphore,
        concurrency=settings.contextual_retrieval_concurrency,
        max_attempts=settings.contextual_retrieval_max_attempts,
        retry_seconds=settings.contextual_retrieval_retry_seconds,
        max_chunks=settings.contextual_retrieval_max_chunks,
    )


def build_recontextualizer(
    state: State,
    database: Database,
    *,
    user_id: int | None = None,
    limit: int | None = None,
) -> Recontextualizer:
    """Compose the explicit ``apsor-archive recontextualize`` runner.

    Each owner's service is built inside that owner's ``user_session`` with
    the account's own auxiliary endpoint and embedding allowance; the
    contextual-retrieval gate is shared by every owner in the run.
    """
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    slots = asyncio.Semaphore(max(1, settings.contextual_retrieval_concurrency))

    async def service_factory(session: AsyncSession, owner_id: int) -> FileContextService:
        assignment = await load_assignment(session, owner_id)
        built = build_user_text_generator(runtime, assignment, slot="auxiliary")
        quota = AccountQuotaService(database, owner_id)
        chunk_repository, indexer = _build_indexer(state, session, user_id=owner_id)
        return FileContextService(
            user_id=owner_id,
            file_repository=FileRepository(session, owner_id),
            chunk_repository=chunk_repository,
            indexer=indexer,
            contextualizer=build_chunk_contextualizer(
                settings,
                MeteredTextGenerator(_context_generator(state, built.generator), quota),
                user_id=owner_id,
                semaphore=slots,
            ),
            cache=cast(CacheProtocol, state.cache),
        )

    return Recontextualizer(
        database=database,
        service_factory=service_factory,
        user_id=user_id,
        limit=limit,
    )


def build_page_reindexer(
    database: Database,
    *,
    user_id: int | None = None,
    limit: int | None = None,
) -> PageReindexer:
    """Compose the explicit ``apsor-archive reindex-pages`` runner.

    Each owner's service is built inside that owner's ``user_session``; the
    jobs it writes are drained by the worker's ordinary ingest loop (the
    database poll picks them up, so no wake-up publisher is needed here).
    """

    async def service_factory(session: AsyncSession, owner_id: int) -> PageReindexService:
        return PageReindexService(
            user_id=owner_id,
            repository=IngestJobRepository(session, owner_id),
        )

    return PageReindexer(
        database=database,
        service_factory=service_factory,
        user_id=user_id,
        limit=limit,
    )


def _context_generator(state: State, built: TextGeneratorProtocol) -> TextGeneratorProtocol:
    """Return the auxiliary generator, or the offline test seam when set."""
    override = getattr(state, "context_generator", None)
    return cast(TextGeneratorProtocol, override) if override is not None else built


def build_history_chunk_store(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> HistoryChunkStore:
    """Compose the knowledge-side write adapter for conversation history.

    The agent history indexer supplies fixed 256-character drafts and this
    builder reuses the shared ``IndexerService``, so history chunks follow the
    same chunk and embedding path as every other source kind.
    """
    chunk_repository, indexer = _build_indexer(state, session, user_id=user_id)
    return HistoryChunkStore(
        user_id=user_id,
        chunk_repository=chunk_repository,
        indexer=indexer,
    )


async def build_summary_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> SummaryService:
    """Compose an owner-scoped summary service on the auxiliary endpoint."""
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    assignment = await load_assignment(session, user_id)
    built = build_user_text_generator(runtime, assignment, slot="auxiliary")
    _, indexer = _build_indexer(state, session, user_id=user_id)
    quota = AccountQuotaService(cast(Database, state.db), user_id)
    return SummaryService(
        user_id=user_id,
        memory_repository=MemoryRepository(session, user_id),
        summary_repository=SummaryRepository(session, user_id),
        indexer=indexer,
        text_generator=MeteredTextGenerator(built.generator, quota),
        cache=cast(CacheProtocol, state.cache),
        ai_summary_enabled=settings.ai_summary_enabled,
        auto_summary_threshold=settings.auto_summary_threshold,
        min_memories=settings.summary_min_memories,
    )


async def build_memory_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    subject: str = MEMORY_SUBJECT_USER,
    life_story_companion: str | None = None,
) -> MemoryService:
    """Compose an owner-scoped memory service, including its auto-summary hook.

    ``subject`` selects the pool: the person's archive (``user``) or the
    account's agent memories with its story memories (``agent``), plus the
    life stories ``life_story_companion`` wrote when a librarian speaks.
    """
    runtime = cast(AiRuntime, state.ai_runtime)
    chunk_repository, indexer = _build_indexer(state, session, user_id=user_id)
    quota = AccountQuotaService(cast(Database, state.db), user_id)
    if subject == MEMORY_SUBJECT_AGENT:
        # The agent pool is built for every tool call and every message's
        # recall; its title generator is resolved only when a save needs it,
        # and agent memories never feed periodic summaries.
        async def resolve() -> TextGeneratorProtocol:
            assignment = await load_assignment(session, user_id)
            built = build_user_text_generator(runtime, assignment, slot="auxiliary")
            return MeteredTextGenerator(built.generator, quota)

        return MemoryService(
            user_id=user_id,
            memory_repository=MemoryRepository(
                session,
                user_id,
                subject=subject,
                life_story_companion=life_story_companion,
            ),
            chunk_repository=chunk_repository,
            indexer=indexer,
            cache=cast(CacheProtocol, state.cache),
            summary_service=_NoSummaries(),
            text_generator=_DeferredTextGenerator(resolve),
            subject=subject,
        )
    assignment = await load_assignment(session, user_id)
    built = build_user_text_generator(runtime, assignment, slot="auxiliary")
    return MemoryService(
        user_id=user_id,
        memory_repository=MemoryRepository(session, user_id, subject=subject),
        chunk_repository=chunk_repository,
        indexer=indexer,
        cache=cast(CacheProtocol, state.cache),
        summary_service=await build_summary_service(state, session, user_id=user_id),
        text_generator=MeteredTextGenerator(built.generator, quota),
        subject=subject,
    )


class _NoSummaries:
    """Agent memories never trigger the person's periodic summaries."""

    async def maybe_auto_summary(self) -> SummarySchema | None:
        return None


class _DeferredTextGenerator:
    """Resolve the account's auxiliary generator on first use.

    ``configured`` is optimistic; an unconfigured account raises
    ``AiNotConfiguredError`` on use, which the title path turns into the
    derived fallback title.
    """

    def __init__(self, resolve: Callable[[], Awaitable[TextGeneratorProtocol]]) -> None:
        self._resolve = resolve
        self._generator: TextGeneratorProtocol | None = None

    async def _get(self) -> TextGeneratorProtocol:
        if self._generator is None:
            self._generator = await self._resolve()
        if not self._generator.configured:
            raise AiNotConfiguredError()
        return self._generator

    @property
    def configured(self) -> bool:
        return True

    @property
    def model_name(self) -> str:
        return self._generator.model_name if self._generator is not None else ""

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await (await self._get()).complete_text(system_prompt, user_prompt)

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await (await self._get()).complete_json(system_prompt, user_prompt)


async def build_agent_memory_pool_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    life_story_companion: str | None = None,
    quota: EmbeddingQuotaProtocol | None = None,
) -> AgentMemoryPoolService:
    """Compose the agent's own memory pool (its memories and its story memories).

    ``life_story_companion`` is the librarian who speaks: her life stories for
    this account join the pool. ``None`` (the plain assistant, or no
    conversation) leaves every life story out. ``quota`` replaces the
    account's live quota, for a caller that holds ``session`` and must not
    open another connection for it.
    """
    runtime = cast(AiRuntime, state.ai_runtime)
    return AgentMemoryPoolService(
        user_id=user_id,
        memories=await build_memory_service(
            state,
            session,
            user_id=user_id,
            subject=MEMORY_SUBJECT_AGENT,
            life_story_companion=life_story_companion,
        ),
        search=AgentMemorySearchRepository(
            session, user_id, life_story_companion=life_story_companion
        ),
        embedder=runtime.embedder,
        quota=quota or AccountQuotaService(cast(Database, state.db), user_id),
        cpu_runner=state_cpu_runner(state),
    )


def build_story_memory_service(state: State, session: AsyncSession) -> StoryMemoryService:
    """Compose root's editor of the global story memories (no owner, no quota).

    ``session`` must carry ``app.user_role = 'root'`` (a system session or a
    root request): only root may write the story rows and their chunks.
    """
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    chunk_repository = ChunkRepository(session, None)
    indexer = IndexerService(
        chunk_repository,
        runtime.embedder,
        user_id=None,
        embedding_batch_size=settings.ingest_embedding_batch_size,
        embedding_concurrency=settings.ingest_embedding_concurrency,
        embedding_max_attempts=settings.ingest_embedding_max_attempts,
        embedding_retry_seconds=settings.ingest_embedding_retry_seconds,
    )
    return StoryMemoryService(
        repository=StoryMemoryRepository(session),
        chunk_repository=chunk_repository,
        indexer=indexer,
    )


def build_life_story_memory_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> LifeStoryMemoryService:
    """Compose the companion pipeline's writer of one owner's life story memories.

    ``session`` must be the owner's own ``user_session``.
    """
    chunk_repository, indexer = _build_indexer(state, session, user_id=user_id)
    return LifeStoryMemoryService(
        repository=LifeStoryMemoryRepository(session, user_id),
        chunk_repository=chunk_repository,
        indexer=indexer,
    )


# Process-wide budget of extra connections that concurrent search lanes may
# hold at once: two searches of four lanes each (one per archive pool plus
# history). It stays below the engine's default pool overflow (10), and a
# search that cannot reserve its lanes without waiting runs serially on its
# own session, so search bursts never wait on the pool for each other.
SEARCH_LANE_CONNECTIONS = 8


def _search_lane_limiter(state: State) -> asyncio.Semaphore:
    limiter = getattr(state, "search_lane_limiter", None)
    if not isinstance(limiter, asyncio.Semaphore):
        limiter = asyncio.Semaphore(SEARCH_LANE_CONNECTIONS)
        state.search_lane_limiter = limiter
    return limiter


def build_search_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    role: str | None = None,
    include_shared: bool = False,
) -> SearchService:
    """Compose an owner-scoped hybrid search service.

    With ``role``, independent retrieval stages run concurrently on extra
    short-lived ``user_session`` scopes for the same owner and role. Without
    it, every stage runs serially on ``session``. ``include_shared`` adds the
    files other accounts shared with this one to the file pool (the Search
    page, its tool facade, and the agent's ``search_knowledge``); every other
    caller searches only the caller's own archive.
    """
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    lanes = (
        ChunkRepositoryLanes(
            cast(Database, state.db),
            user_id=user_id,
            role=role,
            limiter=_search_lane_limiter(state),
        )
        if role is not None
        else None
    )
    return SearchService(
        user_id=user_id,
        chunk_repository=ChunkRepository(session, user_id),
        file_repository=FileRepository(session, user_id),
        memory_repository=MemoryRepository(session, user_id),
        summary_repository=SummaryRepository(session, user_id),
        embedder=runtime.embedder,
        cache=cast(CacheProtocol, state.cache),
        cache_ttl_seconds=settings.cache_ttl_seconds,
        candidate_limit=settings.search_candidate_limit,
        vector_search=VectorSearchConfigRepository(session),
        quota=AccountQuotaService(cast(Database, state.db), user_id),
        lanes=lanes,
        shared=(
            SharedFileSearch(
                recipient_user_id=user_id,
                shared_repository=SharedItemRepository(session, user_id),
                directory=AuthAccountDirectory(session),
                cache=cast(CacheProtocol, state.cache),
            )
            if include_shared
            else None
        ),
        cpu_runner=state_cpu_runner(state),
    )


def build_related_memory_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> RelatedMemoryService:
    """Compose an owner-scoped related-memory ranker over stored chunks."""
    settings = cast(Settings, state.settings)
    return RelatedMemoryService(
        user_id=user_id,
        memory_repository=MemoryRepository(session, user_id),
        file_repository=FileRepository(session, user_id),
        chunk_repository=ChunkRepository(session, user_id),
        summary_repository=SummaryRepository(session, user_id),
        cache=cast(CacheProtocol, state.cache),
        cache_ttl_seconds=settings.cache_ttl_seconds,
    )


def build_timeline_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> TimelineService:
    """Compose an owner-scoped timeline service."""
    settings = cast(Settings, state.settings)
    return TimelineService(
        user_id=user_id,
        memory_repository=MemoryRepository(session, user_id),
        summary_repository=SummaryRepository(session, user_id),
        file_repository=FileRepository(session, user_id),
        cache=cast(CacheProtocol, state.cache),
        cache_ttl_seconds=settings.cache_ttl_seconds,
        timezone_name=settings.timezone,
        max_day_range=settings.timeline_max_day_range,
    )


def build_stats_service(state: State, session: AsyncSession, *, user_id: int) -> StatsService:
    """Compose an owner-scoped dashboard statistics service."""
    settings = cast(Settings, state.settings)
    return StatsService(
        user_id=user_id,
        stats_repository=StatsRepository(session, user_id),
        cache=cast(CacheProtocol, state.cache),
        cache_ttl_seconds=settings.cache_ttl_seconds,
    )


def build_ai_service(state: State) -> AiService:
    """Compose the read-only global AI status service. It has no private rows."""
    runtime = cast(AiRuntime, state.ai_runtime)
    return AiService(
        text_generator=runtime.text_generator,
        chat_provider=runtime.chat_config.provider,
        chat_model=runtime.chat_config.model,
        embedding_provider=runtime.embedding_config.provider,
        embedding_model=runtime.embedder.model_name,
        vector_enabled=runtime.vector_enabled,
    )


def _rabbitmq_url(settings: Settings) -> str:
    """Return the AMQP URL or fail startup with a secret-free message."""
    secret = settings.rabbitmq_url
    url = secret.get_secret_value().strip() if secret is not None else ""
    if not url:
        raise RuntimeError("APSOR_RABBITMQ_ENABLED is true but APSOR_RABBITMQ_URL is not set.")
    return url


def build_job_notifier(settings: Settings) -> JobNotifierProtocol:
    """Build the process-wide ingestion wake-up publisher.

    Disabled dispatch returns the no-op notifier, so the API keeps working with
    database polling alone. An enabled deployment without a URL fails startup
    instead of silently running without the advertised queue.
    """
    if not settings.rabbitmq_enabled:
        return NullJobNotifier()
    return RabbitMQJobNotifier(
        url=_rabbitmq_url(settings),
        exchange_name=settings.rabbitmq_ingest_exchange,
        queue_name=settings.rabbitmq_ingest_queue,
        retry_queue_name=settings.rabbitmq_ingest_retry_queue,
        retry_ttl_ms=settings.rabbitmq_retry_ttl_ms,
        connect_timeout_seconds=settings.rabbitmq_connect_timeout_seconds,
        publish_timeout_seconds=settings.rabbitmq_publish_timeout_seconds,
    )


def build_job_consumer(
    settings: Settings,
    worker: IngestWorker,
) -> RabbitMQJobConsumer | None:
    """Build the ingestion consumer for a process that owns the worker."""
    if not settings.rabbitmq_enabled:
        return None
    return RabbitMQJobConsumer(
        url=_rabbitmq_url(settings),
        handler=worker.process_notified_job,
        exchange_name=settings.rabbitmq_ingest_exchange,
        queue_name=settings.rabbitmq_ingest_queue,
        retry_queue_name=settings.rabbitmq_ingest_retry_queue,
        retry_ttl_ms=settings.rabbitmq_retry_ttl_ms,
        max_dispatch_retries=settings.rabbitmq_max_dispatch_retries,
        connect_timeout_seconds=settings.rabbitmq_connect_timeout_seconds,
    )


def get_job_notifier(state: State) -> JobNotifierProtocol:
    """Return the lifespan notifier, or the no-op default for tests."""
    notifier = getattr(state, "job_notifier", None)
    if notifier is None:
        return NullJobNotifier()
    return cast(JobNotifierProtocol, notifier)


async def build_ingest_job_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> IngestJobService:
    """Compose the request-scoped ingestion queue service for one owner."""
    settings = cast(Settings, state.settings)
    return IngestJobService(
        user_id=user_id,
        repository=IngestJobRepository(session, user_id),
        file_service=await build_file_service(state, session, user_id=user_id),
        max_attempts=settings.ingest_job_max_attempts,
        notifier=get_job_notifier(state),
    )


async def build_chat_upload_service(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> ChatUploadService:
    """Compose the chat-upload writer for one owner inside ``session``."""
    ingest_jobs = await build_ingest_job_service(state, session, user_id=user_id)
    return ChatUploadService(file_service=ingest_jobs.file_service, ingest_jobs=ingest_jobs)


def build_text_edit_service(
    state: State,
    database: Database,
    *,
    user_id: int,
    role: str,
) -> TextEditService:
    """Compose the agent's ``text_edit`` writer for one owner.

    It opens its own short ``user_session`` transactions (the enqueue must be
    committed before the worker can publish it), and in each builds the same
    file and ingestion-queue services a text upload uses.
    """

    async def tools(session: AsyncSession) -> TextEditTools:
        jobs = await build_ingest_job_service(state, session, user_id=user_id)
        return TextEditTools(files=jobs.file_service, jobs=jobs)

    # Test seam: ``app.state.text_edit_sleep`` replaces the poll sleep, so a
    # test can drain the ingestion worker while the tool waits.
    sleep = getattr(state, "text_edit_sleep", None) or asyncio.sleep
    return TextEditService(
        session_scope=lambda: database.user_session(user_id, role),
        tools=tools,
        sleep=sleep,
    )


async def seed_bundled_embedding(
    session_factory: async_sessionmaker[AsyncSession],
) -> bool:
    """Add the bundled local embedding row when no embedding row is active.

    Runs in its own short root system session (embedding rows are global
    root-write configuration) so the advisory lock is released, and the row
    committed, before the runtime snapshot is read.
    """
    async with system_session(session_factory) as session:
        return await EmbeddingSeedService(ProviderConfigRepository(session)).seed_if_unconfigured()


async def reload_ai_runtime(
    runtime: AiRuntime,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Load the startup provider snapshot through a short system session.

    Entrypoints call this instead of reaching into the provider repository, so
    the process shell never imports a knowledge repository directly.
    """
    async with system_session(session_factory) as session:
        await runtime.reload(ProviderConfigRepository(session))


def build_provider_refresh(
    runtime: AiRuntime,
    session_factory: async_sessionmaker[AsyncSession],
) -> Callable[[], Awaitable[EmbedderProtocol]]:
    """Build the worker's provider-refresh callback.

    The worker calls this at a batch boundary (no in-flight job) and once from
    an indexer after a mid-job 401/403. Each call loads the current database
    snapshot through a short-lived system session and returns the embedder that
    snapshot exposes. ``announce=False`` keeps an unchanged routine reload at
    DEBUG; startup and root writes still log the snapshot at INFO.
    """

    async def refresh() -> EmbedderProtocol:
        async with system_session(session_factory) as session:
            await runtime.reload(
                ProviderConfigRepository(session),
                announce=False,
            )
        return runtime.embedder

    return refresh


def build_thumbnail_backfill(
    state: State,
    database: Database,
    *,
    user_id: int | None = None,
    regenerate: bool = False,
) -> FileThumbnailBackfill:
    """Compose the cross-account thumbnail backfill used by the worker and CLI."""

    async def service_factory(session: AsyncSession, owner_id: int) -> FileService:
        return await build_file_service(state, session, user_id=owner_id)

    return FileThumbnailBackfill(
        database=database,
        service_factory=service_factory,
        user_id=user_id,
        regenerate=regenerate,
    )


def build_chunk_range_backfill(state: State, database: Database) -> ChunkRangeBackfill:
    """Compose the cross-account chunk character-range backfill (worker only)."""

    async def service_factory(session: AsyncSession, owner_id: int) -> FileService:
        return await build_file_service(state, session, user_id=owner_id)

    return ChunkRangeBackfill(database=database, service_factory=service_factory)


def build_ingest_worker(
    state: State,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    runtime_config: IngestRuntimeConfig | None = None,
    config_provider: Callable[[], Awaitable[IngestRuntimeConfig]] | None = None,
    provider_refresh: Callable[[], Awaitable[EmbedderProtocol]] | None = None,
    progress_bus: ProgressBusProtocol | None = None,
) -> IngestWorker:
    """Build the shared worker used by lifespan mode and the CLI entrypoint.

    Extraction/chunking share one ``ThreadPoolExecutor`` sized for the maximum
    supported setting. A per-runtime semaphore enforces the current database
    value, so lowering or raising ``extract_workers`` affects newly claimed jobs
    without replacing the process. The same pattern applies to embedding
    concurrency and the in-flight job cap.

    ``provider_refresh`` reloads the AI provider snapshot when the worker has no
    in-flight job, and is also handed to every file service so the indexer can
    recover once from a mid-job authentication failure.
    """
    initial_config = runtime_config or ingest_runtime_defaults(settings)
    extract_pool = ThreadPoolExecutor(
        max_workers=8,
        thread_name_prefix="ingest-extract",
    )
    extract_slots = asyncio.Semaphore(max(1, initial_config.extract_workers))
    embedding_slots = asyncio.Semaphore(max(1, initial_config.embedding_concurrency))
    # One process-wide gate for contextual-retrieval calls across all jobs.
    context_slots = asyncio.Semaphore(max(1, settings.contextual_retrieval_concurrency))

    async def file_service_factory(
        session: AsyncSession,
        user_id: int,
        config: IngestRuntimeConfig,
        current_extract_slots: asyncio.Semaphore,
        current_embedding_slots: asyncio.Semaphore,
        progress_tracker: ProgressTracker | None = None,
    ) -> FileService:
        return await build_file_service(
            state,
            session,
            user_id=user_id,
            runtime_config=config,
            cpu_runner=_make_cpu_runner(extract_pool, current_extract_slots),
            embedding_semaphore=current_embedding_slots,
            fail_on_embedding_error=True,
            embedding_refresh=provider_refresh,
            progress_tracker=progress_tracker,
            context_semaphore=context_slots,
        )

    return IngestWorker(
        session_factory=session_factory,
        file_service_factory=file_service_factory,
        storage=cast(FileStorageProtocol, state.storage),
        max_attempts=settings.ingest_job_max_attempts,
        runtime_config=initial_config,
        config_provider=config_provider,
        provider_refresh=provider_refresh,
        stale_seconds=settings.ingest_job_stale_seconds,
        extract_pool=extract_pool,
        extract_semaphore=extract_slots,
        embedding_semaphore=embedding_slots,
        progress_bus=progress_bus,
    )


async def get_file_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> FileService:
    return await build_file_service(request.app.state, session, user_id=user.user_id)


async def get_ingest_job_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> IngestJobService:
    return await build_ingest_job_service(
        request.app.state,
        session,
        user_id=user.user_id,
    )


async def get_chat_upload_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> ChatUploadService:
    return await build_chat_upload_service(request.app.state, session, user_id=user.user_id)


def get_progress_bus(state: State) -> ProgressBusProtocol:
    """Return the lifespan progress bus, or a null bus when it is not built."""
    bus = getattr(state, "progress_bus", None)
    if bus is None:
        return NullProgressBus()
    return cast(ProgressBusProtocol, bus)


def build_ingest_progress_service(
    state: State,
    *,
    user_id: int,
    role: str,
) -> IngestProgressService:
    """Compose the SSE service on short-lived owner sessions, never a request one."""
    return IngestProgressService(
        database=cast(Database, state.db),
        progress_bus=get_progress_bus(state),
        user_id=user_id,
        role=role,
    )


def get_ingest_progress_service(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> IngestProgressService:
    """Build the streaming progress service without touching the request session.

    ``require_stateless_authenticated`` resolves the cookie in a short public
    session, so the stream never pins the request transaction open.
    """
    return build_ingest_progress_service(
        request.app.state,
        user_id=user.user_id,
        role=user.role,
    )


async def get_summary_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> SummaryService:
    return await build_summary_service(
        request.app.state,
        session,
        user_id=user.user_id,
    )


async def get_memory_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> MemoryService:
    return await build_memory_service(
        request.app.state,
        session,
        user_id=user.user_id,
    )


async def get_subject_memory_service(
    request: Request,
    subject: MemoryPool = Query(
        default="user",
        description=(
            "Which memories: the person's own (user, the default) or the agent's "
            "(agent: the agent's own memories plus the read-only story memories "
            "of the account's story language)."
        ),
    ),
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> MemoryService:
    return await build_memory_service(
        request.app.state,
        session,
        user_id=user.user_id,
        subject=subject,
    )


def get_search_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> SearchService:
    return build_search_service(
        request.app.state,
        session,
        user_id=user.user_id,
        role=user.role,
        include_shared=True,
    )


def get_related_memory_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> RelatedMemoryService:
    return build_related_memory_service(request.app.state, session, user_id=user.user_id)


def get_ai_service(
    request: Request,
    _user: UserSchema = Depends(require_authenticated),
) -> AiService:
    """The AI status payload is global configuration, not private archive data."""
    return build_ai_service(request.app.state)


def get_timeline_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> TimelineService:
    return build_timeline_service(request.app.state, session, user_id=user.user_id)


def get_stats_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> StatsService:
    return build_stats_service(request.app.state, session, user_id=user.user_id)


def get_provider_config_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_root),
) -> ProviderConfigService:
    """Build the root-only registry service on the root request transaction.

    Global provider configuration is read through this root session. Embedding
    reindex receives the application ``Database`` so it can enumerate chunk
    owners in a maintenance scope and then update each owner only inside that
    owner's ``user_session``.

    Tests set ``app.state.provider_tester`` to a deterministic fake so creating
    or testing a provider never reaches DeepSeek, OpenAI, or Tavily.
    """
    runtime = get_ai_runtime(request)
    tester = getattr(request.app.state, "provider_tester", None)
    if tester is None:
        settings = get_app_settings(request)
        tester = ProviderClientTester(ProviderFactory(settings), settings)
    return ProviderConfigService(
        user_id=user.user_id,
        database=cast(Database, request.app.state.db),
        repository=ProviderConfigRepository(session),
        runtime=runtime,
        cipher=get_secret_cipher(request),
        defaults=runtime.defaults,
        reindexer=build_embedding_reindexer(
            cast(Database, request.app.state.db), get_cache(request)
        ),
        cache=get_cache(request),
        tester=cast(ProviderTesterProtocol, tester),
        probe=get_provider_probe(request),
    )


def get_embedding_backfill_status_service(
    request: Request,
) -> EmbeddingBackfillStatusService:
    """Compose the root status view of the worker's embedding backfill."""
    return EmbeddingBackfillStatusService(
        cast(Database, request.app.state.db),
        cast(CacheProtocol, request.app.state.cache),
    )


def build_embedding_backfill(state: State, database: Database) -> EmbeddingBackfill:
    """Compose the worker-only loop that fills in pending chunk embeddings.

    The loop refreshes the provider snapshot each cycle (so a recharged key or
    a new provider takes effect without a restart), uses the account's own
    embedding allowance, and reaches chunks only through owner-scoped
    repositories inside ``user_session``.
    """
    runtime = cast(AiRuntime, state.ai_runtime)

    def fingerprint() -> object:
        return tuple(runtime.embedding_chain)

    return EmbeddingBackfill(
        database=database,
        embedder_refresh=build_provider_refresh(runtime, database.session_factory),
        chunk_repository_factory=lambda session, user_id: ChunkRepository(session, user_id),
        quota_factory=lambda user_id: AccountQuotaService(database, user_id),
        cache=cast(CacheProtocol, state.cache),
        fingerprint=fingerprint,
    )


def build_embedding_reindexer(
    database: Database,
    cache: CacheProtocol | None,
) -> EmbeddingReindexer:
    """The one re-embed batch path (root's reindex and the automatic re-embed)."""
    return EmbeddingReindexer(
        database=database,
        chunk_repository_factory=lambda session, user_id: ChunkRepository(session, user_id),
        maintenance_factory=ChunkMaintenanceRepository,
        cache=cache,
    )


async def load_vector_search_settings(database: Database) -> VectorSearchSettings:
    """Read the global vector search settings in a short system session."""
    async with database.system_session() as session:
        return await VectorSearchConfigRepository(session).get_settings()


def build_vector_maintenance_worker(state: State, database: Database) -> VectorMaintenanceWorker:
    """Compose the worker-only re-embed and HNSW index loop."""
    runtime = cast(AiRuntime, state.ai_runtime)
    cache = cast(CacheProtocol, state.cache)
    return VectorMaintenanceWorker(
        database=database,
        embedder_refresh=build_provider_refresh(runtime, database.session_factory),
        settings_loader=lambda: load_vector_search_settings(database),
        reindexer=build_embedding_reindexer(database, cache),
        index_repository=VectorIndexRepository(database.direct_engine),
        cache=cache,
    )


def get_vector_search_settings_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> VectorSearchSettingsService:
    """Root's vector search settings (RLS: read-all, root-write) and status."""
    database = cast(Database, request.app.state.db)
    return VectorSearchSettingsService(
        repository=VectorSearchConfigRepository(session),
        embedder=get_ai_runtime(request).embedder,
        maintenance_scope=database.maintenance_session,
        maintenance_factory=ChunkMaintenanceRepository,
        index_repository=VectorIndexRepository(database.direct_engine),
        cache=get_cache(request),
        candidate_limit=get_app_settings(request).search_candidate_limit,
    )


def get_provider_notice_service(request: Request) -> ProviderErrorNoticeService:
    """Return the process-wide notice service, or build one from the factory.

    The lifespan stores the same instance that the AI runtime uses for its
    failure reporter, so the request path and provider calls agree on the
    dedupe clock. Tests may inject a service directly on ``app.state``.
    """
    override = getattr(request.app.state, "provider_notice_service", None)
    if override is not None:
        return cast(ProviderErrorNoticeService, override)
    database = cast(Database, request.app.state.db)
    return ProviderErrorNoticeService(database.session_factory)


def ingest_runtime_defaults(settings: Settings) -> IngestRuntimeConfig:
    """Build the fresh-install defaults from the application environment.

    The chunk shape is not part of this snapshot: every text is cut into the
    archive's fixed windows (``app.shared.text.windows``).
    """
    return IngestRuntimeConfig(
        poll_seconds=settings.ingest_poll_seconds,
        extract_workers=settings.ingest_extract_workers,
        max_inflight_jobs=settings.ingest_max_inflight_jobs,
        embedding_concurrency=settings.ingest_embedding_concurrency,
        vision_description_language=settings.vision_description_language,
        max_upload_bytes=settings.max_upload_bytes,
    )


async def load_upload_limit(session: AsyncSession, settings: Settings) -> int:
    """The effective per-file upload limit, read in the caller's session.

    ``ingest_config`` is read-all, so any account's session may read it. The
    read never creates the row: while none exists the environment value
    (``APSOR_MAX_UPLOAD_BYTES``) applies.
    """
    service = IngestSettingsService(
        IngestConfigRepository(session),
        defaults=ingest_runtime_defaults(settings),
    )
    return (await service.peek_runtime_config()).max_upload_bytes


async def get_upload_limit(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    _user: UserSchema = Depends(require_authenticated),
) -> int:
    """The upload limit for any signed-in account's client-side pre-check."""
    return await load_upload_limit(session, get_app_settings(request))


def get_ingest_settings_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    _user: UserSchema = Depends(require_root),
) -> IngestSettingsService:
    """Build root-only settings CRUD on the root request transaction."""
    return IngestSettingsService(
        IngestConfigRepository(session),
        defaults=ingest_runtime_defaults(get_app_settings(request)),
    )


async def load_ingest_runtime_config(
    session_factory: async_sessionmaker[AsyncSession],
    defaults: IngestRuntimeConfig,
) -> IngestRuntimeConfig:
    """Load one immutable snapshot through a root system session.

    The ingestion config is a global singleton; the worker reads it without any
    user context because it is not private archive data.
    """
    async with system_session(session_factory) as session:
        service = IngestSettingsService(
            IngestConfigRepository(session),
            defaults=defaults,
        )
        return await service.get_runtime_config()


async def load_ingest_runtime_peek(
    session_factory: async_sessionmaker[AsyncSession],
    defaults: IngestRuntimeConfig,
) -> IngestRuntimeConfig:
    """Read one snapshot without creating or repairing the singleton row."""
    async with system_session(session_factory) as session:
        service = IngestSettingsService(
            IngestConfigRepository(session),
            defaults=defaults,
        )
        return await service.peek_runtime_config()


async def get_ingest_runtime_config(request: Request) -> IngestRuntimeConfig:
    """Load one immutable snapshot for a worker loop or job.

    The read uses its own short-lived system session instead of the request
    session so a streaming or long-lived worker caller never holds a connection
    open.
    """
    database = cast(Database, request.app.state.db)
    defaults = ingest_runtime_defaults(get_app_settings(request))
    return await load_ingest_runtime_config(database.session_factory, defaults)


async def get_upload_ingest_runtime_config(request: Request) -> IngestRuntimeConfig:
    """Return the stored upload snapshot without materializing global settings.

    A synchronous upload must not make an absent ``ingest_config`` row exist;
    the settings API remains the only path that lazily creates or repairs it.
    """
    database = cast(Database, request.app.state.db)
    defaults = ingest_runtime_defaults(get_app_settings(request))
    return await load_ingest_runtime_peek(database.session_factory, defaults)


async def get_upload_file_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
    runtime_config: IngestRuntimeConfig = Depends(get_upload_ingest_runtime_config),
) -> FileService:
    """Build the synchronous upload service with the stored vision settings.

    Only ``POST /files`` needs the stored prompts and language; reads, moves,
    copies, deletes, chunk windows, and content keep the plain
    ``get_file_service`` so they do not load the global config on every request.
    The settings read is deliberately non-materializing: uploads never create
    the settings row.
    """
    return await build_file_service(
        request.app.state,
        session,
        user_id=user.user_id,
        runtime_config=runtime_config,
    )


def get_provider_probe(request: Request) -> ProviderProbe:
    """Return the per-request endpoint probe, or the test seam on ``app.state``.

    The probe is stateless and cheap, but one instance per request keeps the
    timeout snapshot and the factory consistent across every changed slot in a
    single save. Tests install a deterministic fake as ``app.state.provider_probe``
    so no assignment test can reach a real provider.
    """
    override = getattr(request.app.state, "provider_probe", None)
    if override is not None:
        return cast(ProviderProbe, override)
    return ProviderProbe(ProviderFactory(get_app_settings(request)))


def build_model_assignment_service(
    request: Request,
    session: AsyncSession,
    *,
    probe: ProviderProbe | None = None,
) -> ModelAssignmentService:
    """Compose the assignment service on the caller's request session.

    The repository reads ``app_user`` (an auth table) and
    ``chat_provider_config`` (a global config table); no private archive row is
    touched. The runtime supplies the resolved chain used for row-id lookups and
    for the stored key a probe needs.
    """
    runtime = get_ai_runtime(request)
    return ModelAssignmentService(
        session=session,
        repository=ModelAssignmentRepository(session),
        runtime=runtime,
        defaults=runtime.defaults,
        probe=probe if probe is not None else get_provider_probe(request),
    )


def get_model_assignment_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    probe: ProviderProbe = Depends(get_provider_probe),
) -> ModelAssignmentService:
    """FastAPI dependency for the assignment router."""
    return build_model_assignment_service(request, session, probe=probe)


class AuthAccountDirectory:
    """Adapter from the auth slice's account table to ``AccountDirectoryProtocol``.

    It lives in the composition root because it reads ``app_user`` (owned by
    the auth slice) and exposes only the minimal identity sharing needs.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._users = UserRepository(session)

    async def get_active(self, user_id: int) -> AccountRef | None:
        found = await self.get_many([user_id])
        return found.get(user_id)

    async def get_many(self, user_ids: Sequence[int]) -> dict[int, AccountRef]:
        users = await self._users.list_active_by_ids(user_ids)
        return {
            user.id: AccountRef(
                user_id=user.id,
                username=user.username,
                display_name=user.display_name,
            )
            for user in users
        }


def build_file_move_service(
    file_service: FileService,
    session: AsyncSession,
    *,
    user_id: int,
) -> FileMoveService:
    """Compose one owner's library mover on the file service's session."""
    return FileMoveService(
        files=file_service,
        shares=FileShareRepository(session, user_id),
        directory=AuthAccountDirectory(session),
    )


def build_trash_service(state: State, session: AsyncSession, *, user_id: int) -> TrashService:
    """Compose one owner's paper basket on the caller's session."""
    return TrashService(
        user_id=user_id,
        trash_repository=TrashRepository(session, user_id),
        file_repository=FileRepository(session, user_id),
        folder_repository=FolderRepository(session, user_id),
        chunk_repository=ChunkRepository(session, user_id),
        cache=cast(CacheProtocol, state.cache),
    )


def get_trash_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> TrashService:
    """The signed-in account's paper basket on the request transaction."""
    return build_trash_service(request.app.state, session, user_id=user.user_id)


def get_trash_purge_service(
    request: Request,
    user: UserSchema = Depends(require_authenticated),
) -> TrashPurgeService:
    """Permanent deletion in its own owner-scoped transaction, bytes after commit."""
    state = request.app.state
    database = cast(Database, state.db)

    async def build(session: AsyncSession) -> TrashService:
        return build_trash_service(state, session, user_id=user.user_id)

    return TrashPurgeService(
        session_scope=lambda: database.user_session(user.user_id, user.role),
        build_trash=build,
        storage=cast(FileStorageProtocol, state.storage),
    )


def get_file_share_service(
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> FileShareService:
    """The owner side of sharing for the signed-in account."""
    return FileShareService(
        user_id=user.user_id,
        share_repository=FileShareRepository(session, user.user_id),
        file_repository=FileRepository(session, user.user_id),
        folder_repository=FolderRepository(session, user.user_id),
        directory=AuthAccountDirectory(session),
    )


def build_shared_file_reader(
    session: AsyncSession,
    *,
    user_id: int,
    file_service: FileService,
) -> SharedWithMeService:
    """The recipient side without copies: the agent's read of shared search hits."""
    return SharedWithMeService(
        user_id=user_id,
        shared_repository=SharedItemRepository(session, user_id),
        directory=AuthAccountDirectory(session),
        file_service=file_service,
    )


async def get_shared_file_reader(
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
    file_service: FileService = Depends(get_file_service),
) -> SharedWithMeService:
    """The recipient's read of a shared file's text (the ``/tools/read_file`` fallback)."""
    return build_shared_file_reader(session, user_id=user.user_id, file_service=file_service)


async def get_shared_with_me_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> SharedWithMeService:
    """The recipient side: reads shared rows, writes copies to the caller's archive."""
    ingest_job_service = await build_ingest_job_service(
        request.app.state,
        session,
        user_id=user.user_id,
    )
    return SharedWithMeService(
        user_id=user.user_id,
        shared_repository=SharedItemRepository(session, user.user_id),
        directory=AuthAccountDirectory(session),
        file_service=ingest_job_service.file_service,
        ingest_job_service=ingest_job_service,
    )


def get_file_index_settings_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> FileIndexSettingsService:
    """Read (any account) or write (root, enforced by RLS and the router)."""
    return FileIndexSettingsService(
        FileIndexConfigRepository(session), pool_size=settings.search_candidate_limit
    )


async def get_file_index_rebuild_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> FileIndexRebuildService:
    """Build the signed-in account's own index status and rebuild service."""
    state = request.app.state
    settings = get_app_settings(request)
    runtime = cast(AiRuntime, state.ai_runtime)
    assignment = await load_assignment(session, user.user_id)
    built = build_user_text_generator(runtime, assignment, slot="auxiliary")
    generator = _context_generator(state, built.generator)
    return FileIndexRebuildService(
        user_id=user.user_id,
        repository=FileIndexRepository(session, user.user_id),
        chunk_repository=ChunkRepository(session, user.user_id),
        auxiliary_model_configured=bool(getattr(generator, "configured", False)),
        contextual_retrieval_enabled=settings.contextual_retrieval_enabled,
        context_max_chunks=settings.contextual_retrieval_max_chunks,
        context_concurrency=settings.contextual_retrieval_concurrency,
        embedding_batch_size=settings.ingest_embedding_batch_size,
    )


async def get_file_index_admin_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    _user: UserSchema = Depends(require_root),
) -> FileIndexAdminService:
    """Root's cross-account counts and fan-out (each job in its owner's session)."""
    return FileIndexAdminService(
        database=cast(Database, request.app.state.db),
        repository_factory=lambda owner_session, owner_id: FileIndexRepository(
            owner_session, owner_id
        ),
        queue_factory=FileIndexJobQueue,
    )


def build_file_index_rebuild_worker(state: State, database: Database) -> FileIndexRebuildWorker:
    """Compose the worker-only file-index rebuild loop.

    Every owner's collaborators are built inside that owner's ``user_session``
    with the account's own auxiliary model and allowances; the context gate
    is shared by every job in the process.
    """
    settings = cast(Settings, state.settings)
    runtime = cast(AiRuntime, state.ai_runtime)
    slots = asyncio.Semaphore(max(1, settings.contextual_retrieval_concurrency))

    async def tools(session: AsyncSession, owner_id: int) -> RebuildTools:
        quota = AccountQuotaService(database, owner_id)
        chunk_repository, indexer = _build_indexer(state, session, user_id=owner_id)
        contextualizer = None
        if settings.contextual_retrieval_enabled:
            assignment = await load_assignment(session, owner_id)
            built = build_user_text_generator(runtime, assignment, slot="auxiliary")
            contextualizer = build_chunk_contextualizer(
                settings,
                MeteredTextGenerator(_context_generator(state, built.generator), quota),
                user_id=owner_id,
                semaphore=slots,
            )
        return RebuildTools(
            repository=FileIndexRepository(session, owner_id),
            chunk_repository=chunk_repository,
            indexer=indexer,
            contextualizer=contextualizer,
            embedding_allowed=quota.embedding_allowed,
        )

    return FileIndexRebuildWorker(
        database=database,
        tools=tools,
        queue=FileIndexJobQueue,
        cache=cast(CacheProtocol, state.cache),
        max_chunks_per_file=settings.max_chunks_per_file,
    )


def build_window_reindex_worker(state: State, database: Database) -> WindowReindexWorker:
    """Compose the worker-only automatic re-index into the window shape.

    An account's memories are re-cut with that account's own indexer (its
    embedding allowance applies); the story memories with the ownerless one
    root's story editor uses. File rebuilds are queued as ``system`` jobs.
    """

    def tools(session: AsyncSession, owner_id: int | None) -> WindowReindexTools:
        if owner_id is None:
            story = build_story_memory_service(state, session)
            return WindowReindexTools(
                chunk_repository=story.chunk_repository, indexer=story.indexer
            )
        chunk_repository, indexer = _build_indexer(state, session, user_id=owner_id)
        return WindowReindexTools(
            chunk_repository=chunk_repository,
            indexer=indexer,
            embedding_allowed=AccountQuotaService(database, owner_id).embedding_allowed,
        )

    async def queue_file_rebuilds() -> int:
        queued, _active, _up_to_date = await queue_outdated_rebuilds(
            database,
            FileIndexJobQueue,
            lambda owner_session, owner_id: FileIndexRepository(owner_session, owner_id),
            requested_by=REQUESTED_BY_SYSTEM,
        )
        return queued

    return WindowReindexWorker(
        database=database,
        tools=tools,
        queue_file_rebuilds=queue_file_rebuilds,
        cache=cast(CacheProtocol, state.cache),
    )


def _owner_scope(database: Database) -> OwnerScope:
    """Open one account's own RLS session (``app.user_id`` and that account's role)."""

    def scope(owner_id: int, role: str) -> AbstractAsyncContextManager[AsyncSession]:
        return database.user_session(owner_id, role)

    return scope


def get_storage_cleanup_admin_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_root),
) -> StorageCleanupAdminService:
    """Root's storage cleanup: counts in each owner's session, runs in the root session."""
    state = request.app.state
    database = cast(Database, state.db)
    remote_address = request.client.host if request.client else "unknown"

    async def verify_password(password: str) -> None:
        await build_auth_service(session, state).verify_root_password(
            user.user_id,
            password,
            remote_address=remote_address,
            purpose="storage-cleanup",
        )

    return StorageCleanupAdminService(
        actor_user_id=user.user_id,
        actor_username=user.username,
        runs=StorageCleanupRunRepository(session),
        owner_scope=_owner_scope(database),
        owner_repository=StorageCleanupRepository,
        verify_password=verify_password,
    )


def get_storage_cleanup_notice_service(
    session: AsyncSession = Depends(get_db_session),
    user: UserSchema = Depends(require_authenticated),
) -> StorageCleanupNoticeService:
    """The signed-in account's own cleanup notices."""
    return StorageCleanupNoticeService(
        repository=StorageCleanupRepository(session, user.user_id),
    )


def build_storage_cleanup_worker(state: State, database: Database) -> StorageCleanupWorker:
    """Compose the worker-only storage cleanup loop.

    Runs are claimed and updated in a root ``system_session``; every count and
    deletion runs in the affected owner's ``user_session`` through the paper
    basket's purge path. The maintenance session is never used.
    """
    return StorageCleanupWorker(
        system_scope=database.system_session,
        owner_scope=_owner_scope(database),
        runs=StorageCleanupRunRepository,
        owner_repository=StorageCleanupRepository,
        trash=lambda session, owner_id: build_trash_service(state, session, user_id=owner_id),
        storage=cast(FileStorageProtocol, state.storage),
    )


def url_download_limit(settings: Settings, upload_limit: int) -> int:
    """The byte cap of one URL download.

    ``APSOR_URL_DOWNLOAD_MAX_BYTES``, but never more than the effective upload
    limit, because the ingest job the download is handed to refuses a larger
    file.
    """
    return max(1, min(settings.url_download_max_bytes, upload_limit))


def _download_progress_bus(state: State) -> UrlDownloadProgressBusProtocol | None:
    bus = getattr(state, "progress_bus", None)
    if bus is None or not hasattr(bus, "publish_download"):
        return None
    return cast(UrlDownloadProgressBusProtocol, bus)


def build_url_download_service(
    state: State,
    database: Database,
    *,
    user_id: int,
    role: str,
    upload_limit: int | None = None,
) -> UrlDownloadService:
    """One owner's downloads on short owner sessions (agent tool and API).

    ``upload_limit`` is the effective upload limit the agent's tool services
    already read; only a download's plan (its approval card) shows the cap, so
    the list, read, and probe callers leave it out and get the environment
    value. The worker enforces the effective cap per attempt either way.
    """
    settings = cast(Settings, state.settings)
    return UrlDownloadService(
        user_id=user_id,
        session_scope=lambda: database.user_session(user_id, role),
        repository=UrlDownloadRepository,
        max_bytes=url_download_limit(
            settings,
            upload_limit if upload_limit is not None else settings.max_upload_bytes,
        ),
        progress_bus=_download_progress_bus(state),
    )


def get_url_download_service(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> UrlDownloadService:
    return build_url_download_service(
        request.app.state,
        cast(Database, request.app.state.db),
        user_id=user.user_id,
        role=user.role,
    )


def get_url_download_progress_service(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> UrlDownloadProgressService:
    database = cast(Database, request.app.state.db)
    return UrlDownloadProgressService(
        user_id=user.user_id,
        session_scope=lambda: database.user_session(user.user_id, user.role),
        repository=UrlDownloadRepository,
        progress_bus=_download_progress_bus(request.app.state),
        ingest_bus=get_progress_bus(request.app.state),
    )


def build_url_fetcher(state: State) -> UrlFetcherProtocol:
    """The guarded fetcher; tests install ``app.state.url_fetcher`` (offline)."""
    injected = getattr(state, "url_fetcher", None)
    if injected is not None:
        return cast(UrlFetcherProtocol, injected)
    settings = cast(Settings, state.settings)
    return GuardedUrlFetcher(
        connect_timeout_seconds=settings.url_download_connect_timeout_seconds,
        read_timeout_seconds=settings.url_download_read_timeout_seconds,
    )


def build_url_download_worker(state: State, database: Database) -> UrlDownloadWorker:
    """Compose the worker-only URL download loop.

    Claims and recovery run in the maintenance session and return ids only;
    reads, progress, and the hand-over to an ingest job run in the owner's
    ``user_session``. The lease outlasts the idle read timeout, so a quiet
    but live connection never loses its row.
    """
    settings = cast(Settings, state.settings)

    async def ingest_jobs(session: AsyncSession, user_id: int) -> IngestJobService:
        return await build_ingest_job_service(state, session, user_id=user_id)

    async def upload_limit() -> int:
        # Read per attempt, so a limit root changes applies to the next download.
        config = await load_ingest_runtime_peek(
            database.session_factory, ingest_runtime_defaults(settings)
        )
        return config.max_upload_bytes

    lease_seconds = max(120.0, settings.url_download_read_timeout_seconds * 2 + 30.0)
    return UrlDownloadWorker(
        maintenance_scope=database.maintenance_session,
        owner_scope=_owner_scope(database),
        queue=UrlDownloadQueueRepository,
        repository=UrlDownloadRepository,
        fetcher=build_url_fetcher(state),
        storage=cast(FileStorageProtocol, state.storage),
        ingest_jobs=ingest_jobs,
        max_bytes=settings.url_download_max_bytes,
        upload_limit=upload_limit,
        total_timeout_seconds=settings.url_download_total_timeout_seconds,
        lease=timedelta(seconds=lease_seconds),
        progress_bus=_download_progress_bus(state),
        max_attempts=settings.url_download_max_attempts,
        poll_seconds=settings.url_download_poll_seconds,
        concurrency=settings.url_download_concurrency,
    )
