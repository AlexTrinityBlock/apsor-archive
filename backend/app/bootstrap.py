"""Process bootstrap shared by the API lifespan and the ingestion worker.

Both entrypoints need the same process-wide resources (database, cache,
progress bus, storage, secret cipher, provider-error notices, and the AI
runtime). Only the worker — or the API in the opt-in single-process dev mode
(``APSOR_INGEST_WORKER_ENABLED=true``) — also runs the background loops: the
ingestion poller, the RabbitMQ consumer, the one-time chat-upload backfill, and the
conversation-history indexer.

This module is entrypoint tier, a sibling of ``main.py`` and ``worker.py``. It
wires slices together and must not hold business logic.
"""

import asyncio
import logging
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from starlette.datastructures import State

from app.infrastructure.ai.provider_factory import (
    ProviderFactory,
    provider_defaults_from_settings,
)
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.cache.agent_run_bus import build_run_event_bus
from app.infrastructure.cache.progress_bus import build_progress_bus
from app.infrastructure.cache.resilient_cache import build_cache
from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import Database
from app.infrastructure.files.storage_factory import build_file_storage
from app.infrastructure.queue.rabbitmq import RabbitMQJobConsumer
from app.infrastructure.sandbox.monty_sandbox import build_code_sandbox
from app.infrastructure.security.login_throttle import build_login_throttle
from app.infrastructure.security.password_hasher import Argon2PasswordHasher
from app.infrastructure.security.secret_cipher import SecretCipher
from app.module.agent.dependencies import (
    build_chat_upload_backfill,
    build_headless_run_executor,
    build_schedule_dispatcher,
    build_wakeup_dispatcher,
)
from app.module.agent.service.chat_upload_backfill import ChatUploadBackfill
from app.module.agent.service.headless_run_executor import HeadlessRunExecutor
from app.module.agent.service.history_indexer import AgentHistoryIndexer
from app.module.agent.service.schedule_dispatcher import ScheduleDispatcher
from app.module.agent.service.wakeup_dispatcher import WakeupDispatcher
from app.module.auth.dependencies import auto_initialize_root
from app.module.auth.service.password_work import run_password_work
from app.module.companion.dependencies import (
    build_life_story_worker,
    seed_companion,
)
from app.module.companion.service.life_story_worker import LifeStoryWorker
from app.module.knowledge.dependencies import (
    build_chunk_range_backfill,
    build_embedding_backfill,
    build_file_index_rebuild_worker,
    build_history_chunk_store,
    build_ingest_worker,
    build_job_consumer,
    build_provider_refresh,
    build_storage_cleanup_worker,
    build_thumbnail_backfill,
    build_url_download_worker,
    build_vector_maintenance_worker,
    build_window_reindex_worker,
    ingest_runtime_defaults,
    load_ingest_runtime_config,
    reload_ai_runtime,
    seed_bundled_embedding,
)
from app.module.knowledge.service.chunk_range_backfill import ChunkRangeBackfill
from app.module.knowledge.service.embedding_backfill import EmbeddingBackfill
from app.module.knowledge.service.file_index_rebuild_worker import FileIndexRebuildWorker
from app.module.knowledge.service.ingest_job_service import IngestWorker
from app.module.knowledge.service.provider_error_notice_service import (
    ProviderErrorNoticeService,
)
from app.module.knowledge.service.storage_cleanup_service import StorageCleanupWorker
from app.module.knowledge.service.thumbnail_backfill import FileThumbnailBackfill
from app.module.knowledge.service.url_download_service import UrlDownloadWorker
from app.module.knowledge.service.vector_maintenance_worker import VectorMaintenanceWorker
from app.module.knowledge.service.window_reindex_worker import WindowReindexWorker
from app.secret_rotation import (
    SecretKeyMismatchError,
    rotate_stored_secrets,
    secret_key_lock,
)
from app.shared.cpu_runner import executor_cpu_runner

logger = logging.getLogger(__name__)


async def open_process_state(state: State, settings: Settings) -> None:
    """Create the process-wide resources on ``state`` and load providers.

    The caller owns ``state`` and must call :func:`close_process_state` when the
    process stops, even if this coroutine raises after partially succeeding.
    """
    state.settings = settings
    # The bounded pool for pure-CPU work that would otherwise stall the event
    # loop (search reranks, the agent's transcript decode); see
    # ``app.shared.cpu_runner``.
    state.cpu_pool = ThreadPoolExecutor(
        max_workers=settings.cpu_workers, thread_name_prefix="apsor-cpu"
    )
    state.cpu_runner = executor_cpu_runner(state.cpu_pool)
    state.db = Database(
        settings.database_url,
        direct_url=settings.direct_database_url,
        echo=settings.debug,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
    )
    state.cache = build_cache(settings.cache_url)
    state.progress_bus = build_progress_bus(settings.cache_url)
    # Live events of headless agent runs (worker -> attach endpoint).
    state.agent_run_bus = build_run_event_bus(
        settings.cache_url, single_process=settings.ingest_worker_enabled
    )
    state.login_throttle = build_login_throttle(
        settings.cache_url,
        limit=settings.login_attempt_limit,
        window_minutes=settings.login_window_minutes,
    )
    # Build the unknown-user dummy hash now, so the first sign-in with an
    # unknown name costs no more than any other.
    await run_password_work(Argon2PasswordHasher().dummy_hash)
    state.storage = build_file_storage(settings)
    await _initialize_root_account(state, settings)
    cipher = await open_secret_cipher(state, settings)
    notice_service = ProviderErrorNoticeService(state.db.session_factory)
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=cipher,
        defaults=provider_defaults_from_settings(settings),
        reporter=notice_service.report,
    )
    if settings.embedding_seed_enabled:
        await _seed_bundled_embedding(state)
    await reload_ai_runtime(runtime, state.db.session_factory)
    state.secret_cipher = cipher
    state.ai_runtime = runtime
    state.provider_notice_service = notice_service
    # The run_code sandbox pool: no worker runs until a program does.
    state.code_sandbox = build_code_sandbox(settings)
    await state.code_sandbox.open()
    await _seed_companion_world(state)


async def _seed_bundled_embedding(state: State) -> None:
    """Add the bundled local embedding row when no embedding row is active.

    Models come only from provider rows, so a fresh install needs this row to
    search. The API and the worker both reach this; the knowledge slice
    serializes them with an advisory lock. A failure is logged and the archive
    starts without embeddings until root adds a row in Settings.
    """
    try:
        await seed_bundled_embedding(state.db.session_factory)
    except Exception:
        logger.exception("bundled embedding seed failed; add an embedding row in Settings")


async def _initialize_root_account(state: State, settings: Settings) -> None:
    """Create root with a random password on the very first start.

    The API and the worker both reach this; the auth slice serializes them with
    an advisory lock. A failure is logged and the web setup form stays
    available, exactly as with ``APSOR_ROOT_AUTO_INIT=false``.
    """
    try:
        await auto_initialize_root(state.db, settings)
    except Exception:
        logger.exception("root auto-initialization failed; the web setup form stays available")


async def open_secret_cipher(state: State, settings: Settings) -> SecretCipher:
    """Build the cipher and rotate legacy secrets under the secret-key lock.

    The API and the worker build the cipher (which may create the key or salt
    file) and judge the stored secrets one at a time, so neither runs on a
    salt the other removed.
    """
    async with secret_key_lock(state.db):
        cipher = SecretCipher.from_settings(settings)
        await _rotate_legacy_secrets(state, cipher)
    return cipher


async def _rotate_legacy_secrets(state: State, cipher: SecretCipher) -> None:
    """Re-encrypt legacy passphrase-key ciphertexts under the Argon2id key.

    A no-op for a Fernet key or the key file. A new salt that cannot decrypt
    any stored secret is removed again and stops the start. Any other failure is logged and
    startup continues: the cipher still decrypts the legacy ciphertexts, and
    the next start tries again. Only the exception type is logged: a database
    error message can carry the statement parameters, which are ciphertexts.
    """
    try:
        await rotate_stored_secrets(state.db, cipher)
    except SecretKeyMismatchError:
        raise
    except Exception as exc:
        # No traceback or message: either could carry ciphertext parameters.
        logger.error(
            "secret key rotation failed error=%s; legacy ciphertexts still decrypt",
            type(exc).__name__,
        )


async def _seed_companion_world(state: State) -> None:
    """Apply the shipped companion seed and install the live providers.

    Both the API lifespan and the worker open their process state here, so
    either may seed first; the seeder takes an advisory lock and is a no-op
    once the bundle is applied. A failure is logged and the providers fall back
    to the seed files, so a bad seed never takes the archive down.
    """
    try:
        result = await seed_companion(state)
    except Exception:
        logger.exception("companion seed failed; serving the seed files until it succeeds")
        return
    if result.applied:
        logger.info("companion world seeded content_version=%s", result.content_version)


async def close_process_state(state: State) -> None:
    """Release whatever :func:`open_process_state` managed to create.

    The CPU pool is shut down even when closing a connection raises.
    """
    try:
        code_sandbox = getattr(state, "code_sandbox", None)
        if code_sandbox is not None:
            await code_sandbox.close()
        progress_bus = getattr(state, "progress_bus", None)
        if progress_bus is not None:
            await progress_bus.close()
        run_bus = getattr(state, "agent_run_bus", None)
        close_run_bus = getattr(run_bus, "close", None)
        if close_run_bus is not None:
            await close_run_bus()
        cache = getattr(state, "cache", None)
        if cache is not None:
            await cache.close()
        database = getattr(state, "db", None)
        if database is not None:
            await database.dispose()
    finally:
        cpu_pool = getattr(state, "cpu_pool", None)
        if cpu_pool is not None:
            # Work still queued belongs to requests that are gone with the process.
            cpu_pool.shutdown(wait=False, cancel_futures=True)


async def build_state_ingest_worker(
    state: State,
    settings: Settings,
    *,
    load_config: bool = True,
) -> IngestWorker:
    """Build the durable-ingestion worker over an opened process ``state``.

    With ``load_config`` the worker reads the database-backed runtime limits
    now and before each claim; without it (tests) it uses the environment
    defaults only.
    """
    database: Database = state.db
    defaults = ingest_runtime_defaults(settings)
    config = defaults
    if load_config:
        config = await load_ingest_runtime_config(database.session_factory, defaults)
    return build_ingest_worker(
        state,
        database.session_factory,
        settings,
        runtime_config=config,
        config_provider=(
            (lambda: load_ingest_runtime_config(database.session_factory, defaults))
            if load_config
            else None
        ),
        provider_refresh=build_provider_refresh(state.ai_runtime, database.session_factory),
        progress_bus=state.progress_bus,
    )


@dataclass
class BackgroundServices:
    """The worker-owned loops: ingestion, dispatch consumer, backfills, history."""

    worker: IngestWorker
    # Moves the retired temporary chat images into the archive, then stops.
    chat_upload_backfill: ChatUploadBackfill
    history_indexer: AgentHistoryIndexer
    consumer: RabbitMQJobConsumer | None = None
    # Only the dedicated worker process starts the backfills (see worker.py).
    thumbnail_backfill: FileThumbnailBackfill | None = None
    # --- C: life stories --- written only by the dedicated worker.
    life_stories: LifeStoryWorker | None = None
    embedding_backfill: EmbeddingBackfill | None = None
    file_index_rebuild: FileIndexRebuildWorker | None = None
    # Re-cuts memories and queues file rebuilds indexed before the windows.
    window_reindex: WindowReindexWorker | None = None
    storage_cleanup: StorageCleanupWorker | None = None
    # Runs the agent's download_url downloads and hands the bytes to ingestion.
    url_downloads: UrlDownloadWorker | None = None
    # Fills chunk.char_start/char_end of files indexed before ranges existed.
    chunk_range_backfill: ChunkRangeBackfill | None = None
    # Re-embeds after an embedding model change and keeps the HNSW index in step.
    vector_maintenance: VectorMaintenanceWorker | None = None
    # Runs headless agent runs (wake-ups) with no browser attached.
    headless_runs: HeadlessRunExecutor | None = None
    # Delivers finished background work back to the agent (APSOR_AGENT_WAKEUP_*).
    wakeups: WakeupDispatcher | None = None
    # Fires due daily schedules into their conversations (APSOR_AGENT_SCHEDULE_*).
    schedules: ScheduleDispatcher | None = None
    _tasks: list[asyncio.Task[None]] = field(default_factory=list)

    def _spawn(self, coroutine: Coroutine[Any, Any, None], name: str) -> None:
        self._tasks.append(asyncio.create_task(coroutine, name=name))

    def start_side_loops(self, settings: Settings, stop_event: asyncio.Event | None) -> None:
        """Start the consumer, chat-upload backfill, and history loops as tasks."""
        self.consumer = build_job_consumer(settings, self.worker)
        if self.consumer is not None:
            self._spawn(self.consumer.run(), "ingest-rabbitmq-consumer")
        self._spawn(
            self.chat_upload_backfill.run_forever(stop_event),
            "chat-upload-backfill",
        )
        self._spawn(
            self.history_indexer.run_forever(stop_event),
            "conversation-history-indexer",
        )

    def start_thumbnail_backfill(self, stop_event: asyncio.Event | None) -> None:
        """Start the WebP thumbnail backfill loop (dedicated worker only)."""
        if self.thumbnail_backfill is not None:
            self._spawn(
                self.thumbnail_backfill.run_forever(stop_event),
                "file-thumbnail-backfill",
            )

    def start_life_stories(self, stop_event: asyncio.Event | None) -> None:
        """Start the life-story writer loop (dedicated worker only)."""
        if self.life_stories is not None:
            self._spawn(self.life_stories.run_forever(stop_event), "companion-life-stories")

    def start_embedding_backfill(self, stop_event: asyncio.Event | None) -> None:
        """Start the pending-embedding backfill loop (dedicated worker only)."""
        if self.embedding_backfill is not None:
            self._spawn(
                self.embedding_backfill.run_forever(stop_event),
                "embedding-backfill",
            )

    def start_file_index_rebuild(self, stop_event: asyncio.Event | None) -> None:
        """Start the per-account file-index rebuild loop (dedicated worker only)."""
        if self.file_index_rebuild is not None:
            self._spawn(
                self.file_index_rebuild.run_forever(stop_event),
                "file-index-rebuild",
            )

    def start_window_reindex(self, stop_event: asyncio.Event | None) -> None:
        """Start the automatic re-index into the window shape (dedicated worker only)."""
        if self.window_reindex is not None:
            self._spawn(self.window_reindex.run_forever(stop_event), "window-reindex")

    def start_chunk_range_backfill(self, stop_event: asyncio.Event | None) -> None:
        """Start the chunk character-range backfill loop (dedicated worker only)."""
        if self.chunk_range_backfill is not None:
            self._spawn(
                self.chunk_range_backfill.run_forever(stop_event),
                "chunk-range-backfill",
            )

    def start_vector_maintenance(self, stop_event: asyncio.Event | None) -> None:
        """Start the re-embed and HNSW index loop (dedicated worker only)."""
        if self.vector_maintenance is not None:
            self._spawn(
                self.vector_maintenance.run_forever(stop_event),
                "vector-maintenance",
            )

    def start_storage_cleanup(self, stop_event: asyncio.Event | None) -> None:
        """Start the root storage cleanup loop (worker, or the API dev mode)."""
        if self.storage_cleanup is not None:
            self._spawn(self.storage_cleanup.run_forever(stop_event), "storage-cleanup")

    def start_url_downloads(self, stop_event: asyncio.Event | None) -> None:
        """Start the URL download loop (worker, or the API dev mode)."""
        if self.url_downloads is not None:
            self._spawn(self.url_downloads.run_forever(stop_event), "url-downloads")

    def start_agent_wakeups(self, stop_event: asyncio.Event | None) -> None:
        """Start the headless-run executor and the wake-up and schedule dispatchers."""
        if self.headless_runs is not None:
            self._spawn(self.headless_runs.run_forever(stop_event), "agent-headless-runs")
        if self.wakeups is not None:
            self._spawn(self.wakeups.run_forever(stop_event), "agent-wakeups")
        if self.schedules is not None:
            self._spawn(self.schedules.run_forever(stop_event), "agent-schedules")

    def start_worker_loop(self) -> None:
        """Run the ingestion poller as a background task (API dev mode)."""
        self._spawn(self.worker.run_forever(), "ingest-worker")

    async def stop(self) -> None:
        """Cancel every started loop, close the consumer, and free the pool."""
        for task in reversed(self._tasks):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        if self.consumer is not None:
            await self.consumer.close()
            self.consumer = None
        self.worker.close()


async def build_background_services(state: State, settings: Settings) -> BackgroundServices:
    """Assemble the worker-owned loops over an opened process ``state``."""
    database: Database = state.db
    worker = await build_state_ingest_worker(state, settings)
    history_indexer = AgentHistoryIndexer(
        database=database,
        store_factory=lambda session, user_id: build_history_chunk_store(
            state,
            session,
            user_id=user_id,
        ),
        cache=state.cache,
    )
    await worker.startup()
    url_downloads = build_url_download_worker(state, database)
    headless_runs = build_headless_run_executor(state)
    wakeups = (
        build_wakeup_dispatcher(state, on_run_created=headless_runs.nudge)
        if settings.agent_wakeup_enabled
        else None
    )
    if wakeups is not None:
        # In-process hint: a download that just ended is looked at at once;
        # the dispatcher's poll is the floor (an API cancel, another process).
        url_downloads.on_settled = wakeups.nudge
    schedules = (
        build_schedule_dispatcher(state, on_run_created=headless_runs.nudge)
        if settings.agent_schedule_enabled
        else None
    )
    return BackgroundServices(
        worker=worker,
        chat_upload_backfill=build_chat_upload_backfill(state),
        history_indexer=history_indexer,
        life_stories=build_life_story_worker(state),
        thumbnail_backfill=(
            build_thumbnail_backfill(state, database)
            if settings.thumbnail_backfill_enabled
            else None
        ),
        file_index_rebuild=build_file_index_rebuild_worker(state, database),
        window_reindex=build_window_reindex_worker(state, database),
        storage_cleanup=build_storage_cleanup_worker(state, database),
        url_downloads=url_downloads,
        headless_runs=headless_runs,
        wakeups=wakeups,
        schedules=schedules,
        chunk_range_backfill=build_chunk_range_backfill(state, database),
        vector_maintenance=build_vector_maintenance_worker(state, database),
        embedding_backfill=(
            build_embedding_backfill(state, database)
            if settings.embedding_backfill_enabled
            else None
        ),
    )
