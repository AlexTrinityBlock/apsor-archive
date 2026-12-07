"""Worker-only loop that keeps the vector space consistent with the embedder.

Each cycle:

1. refreshes the provider snapshot, so a Settings change or a new
   environment/Compose model is seen without a restart;
2. **re-embeds** every chunk whose vector came from another model than the
   active one (``EmbeddingReindexer`` with ``stale_only=True``, the same batch
   path as root's "Re-embed library"), a bounded number of batches per owner
   per cycle so every account advances;
3. once nothing is stale, **reconciles the HNSW index**: with
   ``mode = 'hnsw'`` it builds the index the settings and the active embedding
   space call for (``CREATE INDEX CONCURRENTLY``), then drops every other
   managed HNSW index; with ``mode = 'exact'`` it drops them all.

Nothing here is held in memory between cycles that a restart would lose: the
stale rows are the re-embed's to-do list and the catalog is the index's. A
build that fails (or a worker that dies mid-build) leaves an invalid index;
the next cycle drops it and tries again after a growing backoff.

Search keeps working throughout. Recall scores only rows of the active model
(the old model's query vectors can no longer be made), so during a re-embed
search covers the rows already re-embedded, and the planner uses an HNSW index
only once it is valid; until then recall is an exact scan.

Provider failures pause the loop with the embedding backfill's circuit breaker
(exponential backoff up to 30 minutes); a provider change closes it at once.
Progress is published to the cache for the root status endpoint.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database
from app.module.knowledge.domain.embedding_backfill_domain import (
    CircuitBreaker,
    failure_code,
    utc_now,
)
from app.module.knowledge.domain.vector_search_domain import HnswIndexSpec, VectorSearchSettings
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.vector_index_protocol import (
    ChunkMaintenanceProtocol,
    VectorIndexProtocol,
)
from app.module.knowledge.service.embedding_reindexer import EmbeddingReindexer

logger = logging.getLogger(__name__)

VECTOR_MAINTENANCE_INTERVAL_SECONDS = 30
# Batches (of ``REINDEX_BATCH_SIZE`` chunks) per owner per cycle.
REEMBED_BATCHES_PER_OWNER = 8
STATUS_CACHE_KEY = "apsor:vector-maintenance:status"
STATUS_TTL_SECONDS = 24 * 60 * 60

STATE_DISABLED = "disabled"
STATE_IDLE = "idle"
STATE_REEMBEDDING = "reembedding"
STATE_BUILDING = "building"
STATE_PAUSED = "paused"

type EmbedderRefresh = Callable[[], Awaitable[EmbedderProtocol]]
type SettingsLoader = Callable[[], Awaitable[VectorSearchSettings]]
type MaintenanceFactory = Callable[[AsyncSession], ChunkMaintenanceProtocol]


@dataclass
class VectorMaintenanceCycle:
    """Outcome of one cycle."""

    state: str = STATE_IDLE
    reembedded: int = 0
    stale_remaining: int = 0
    index_built: str | None = None
    indexes_dropped: int = 0


class VectorMaintenanceWorker:
    """Re-embed after a model change, then keep the HNSW index in step."""

    def __init__(
        self,
        *,
        database: Database,
        embedder_refresh: EmbedderRefresh,
        settings_loader: SettingsLoader,
        reindexer: EmbeddingReindexer,
        maintenance_factory: MaintenanceFactory,
        index_repository: VectorIndexProtocol,
        cache: CacheProtocol | None = None,
        interval_seconds: float = VECTOR_MAINTENANCE_INTERVAL_SECONDS,
        batches_per_owner: int = REEMBED_BATCHES_PER_OWNER,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.database = database
        self.embedder_refresh = embedder_refresh
        self.settings_loader = settings_loader
        self.reindexer = reindexer
        self.maintenance_factory = maintenance_factory
        self.index_repository = index_repository
        self.cache = cache
        self.interval_seconds = max(0.0, interval_seconds)
        self.batches_per_owner = max(1, batches_per_owner)
        self.now = now
        self.provider_breaker = CircuitBreaker()
        self.build_breaker = CircuitBreaker()
        self._last_model: str | None = None
        self.last_build_seconds: float | None = None

    # ------------------------------------------------------------------
    # Loop control
    # ------------------------------------------------------------------

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Run cycles; continue at once while re-embedding makes progress."""
        logger.info("vector maintenance started")
        while stop_event is None or not stop_event.is_set():
            try:
                cycle = await self.run_once()
            except Exception:
                logger.exception("vector maintenance cycle failed")
                cycle = VectorMaintenanceCycle()
            if cycle.reembedded:
                await asyncio.sleep(0)
                continue
            await self._sleep(stop_event)

    async def _sleep(self, stop_event: asyncio.Event | None) -> None:
        if self.interval_seconds <= 0:
            await asyncio.sleep(0)
            return
        if stop_event is None:
            await asyncio.sleep(self.interval_seconds)
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)
        except TimeoutError:
            pass

    async def drain(self, *, max_cycles: int = 1000) -> VectorMaintenanceCycle:
        """Run cycles until nothing more happens now (tests, ``worker --once``)."""
        cycle = VectorMaintenanceCycle()
        for _ in range(max_cycles):
            cycle = await self.run_once()
            if not cycle.reembedded:
                return cycle
        return cycle

    # ------------------------------------------------------------------
    # One cycle
    # ------------------------------------------------------------------

    async def run_once(self) -> VectorMaintenanceCycle:
        embedder = await self.embedder_refresh()
        settings = await self.settings_loader()
        cycle = VectorMaintenanceCycle()
        if embedder.dimension <= 0:
            cycle.state = STATE_DISABLED
            await self._publish(cycle, None)
            return cycle
        model = embedder.model_name
        if model != self._last_model:
            # A new embedding space: resume at once, whatever failed before.
            if self._last_model is not None:
                logger.info("embedding model changed; re-embedding stale vectors")
            self.provider_breaker.reset()
            self.build_breaker.reset()
            self._last_model = model
        if self.provider_breaker.is_open(self.now()):
            cycle.state = STATE_PAUSED
            await self._publish(cycle, model)
            return cycle

        counts = await self.reindexer.stale_counts(model)
        if counts.stale_chunks:
            await self._reembed(embedder, cycle)
            cycle.stale_remaining = (await self.reindexer.stale_counts(model)).stale_chunks
            cycle.state = (
                STATE_PAUSED if self.provider_breaker.is_open(self.now()) else (STATE_REEMBEDDING)
            )
            # The old space's index is useless now; free it while re-embedding.
            await self._reconcile_index(None, cycle)
            await self._publish(cycle, model)
            return cycle

        wanted = await self._wanted_index(model, settings)
        await self._reconcile_index(wanted, cycle)
        await self._publish(cycle, model)
        return cycle

    async def _reembed(self, embedder: EmbedderProtocol, cycle: VectorMaintenanceCycle) -> None:
        for owner_id in await self.reindexer.owner_ids(stale_for_model=embedder.model_name):
            result = await self.reindexer.reindex_owner(
                owner_id,
                embedder,
                stale_only=True,
                max_batches=self.batches_per_owner,
            )
            cycle.reembedded += result.updated
            if result.error is not None:
                code = failure_code(result.error.status_code)
                until = self.provider_breaker.trip(code, self.now())
                logger.warning(
                    "re-embed paused after a provider failure code=%s resume_at=%s",
                    code,
                    until.isoformat(),
                )
                return
        if cycle.reembedded:
            self.provider_breaker.reset()

    async def _wanted_index(
        self,
        model: str,
        settings: VectorSearchSettings,
    ) -> HnswIndexSpec | None:
        if not settings.uses_hnsw:
            return None
        async with self.database.maintenance_session() as session:
            dimension = await self.maintenance_factory(session).space_dimension(model)
        if dimension is None:
            return None
        return HnswIndexSpec(
            model=model,
            dimension=dimension,
            m=settings.m,
            ef_construction=settings.ef_construction,
        )

    async def _reconcile_index(
        self,
        wanted: HnswIndexSpec | None,
        cycle: VectorMaintenanceCycle,
    ) -> None:
        """Build ``wanted`` if missing, then drop every other managed index."""
        async with self.index_repository.lock() as held:
            if not held:
                return
            existing = {state.name: state for state in await self.index_repository.list_indexes()}
            if wanted is not None:
                state = existing.pop(wanted.name, None)
                if state is not None and not state.valid:
                    # A failed or interrupted build: drop it and build again.
                    await self.index_repository.drop(state.name)
                    state = None
                if state is None and not await self._build(wanted, cycle):
                    return
            for name in existing:
                await self.index_repository.drop(name)
                cycle.indexes_dropped += 1

    async def _build(self, spec: HnswIndexSpec, cycle: VectorMaintenanceCycle) -> bool:
        if self.build_breaker.is_open(self.now()):
            return False
        cycle.state = STATE_BUILDING
        await self._publish(cycle, spec.model)
        started = time.perf_counter()
        try:
            await self.index_repository.build(spec)
        except Exception as exc:
            until = self.build_breaker.trip("index_build_failed", self.now())
            logger.warning(
                "HNSW index build failed (%s); exact search continues, retry at %s",
                type(exc).__name__,
                until.isoformat(),
            )
            try:
                await self.index_repository.drop(spec.name)
            except Exception:
                logger.warning("could not drop the invalid HNSW index %s", spec.name)
            cycle.state = STATE_IDLE
            return False
        self.build_breaker.reset()
        self.last_build_seconds = round(time.perf_counter() - started, 3)
        cycle.index_built = spec.name
        cycle.state = STATE_IDLE
        logger.info(
            "HNSW index built name=%s dimension=%d m=%d ef_construction=%d seconds=%.1f",
            spec.name,
            spec.dimension,
            spec.m,
            spec.ef_construction,
            self.last_build_seconds,
        )
        return True

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    async def _publish(self, cycle: VectorMaintenanceCycle, model: str | None) -> None:
        if self.cache is None:
            return
        now = self.now()
        breaker = self.provider_breaker
        build = self.build_breaker
        payload: dict[str, object] = {
            "state": cycle.state,
            "model": model,
            "resume_at": (
                breaker.open_until.isoformat()
                if breaker.open_until is not None and breaker.is_open(now)
                else None
            ),
            "last_error_code": breaker.last_error_code or build.last_error_code,
            "build_retry_at": (
                build.open_until.isoformat()
                if build.open_until is not None and build.is_open(now)
                else None
            ),
            "last_build_seconds": self.last_build_seconds,
            "updated_at": now.isoformat(),
        }
        try:
            await self.cache.set_json(STATUS_CACHE_KEY, payload, STATUS_TTL_SECONDS)
        except Exception:  # pragma: no cover - the cache is disposable.
            logger.debug("could not publish the vector maintenance status")


__all__ = [
    "REEMBED_BATCHES_PER_OWNER",
    "STATE_BUILDING",
    "STATE_DISABLED",
    "STATE_IDLE",
    "STATE_PAUSED",
    "STATE_REEMBEDDING",
    "STATUS_CACHE_KEY",
    "VECTOR_MAINTENANCE_INTERVAL_SECONDS",
    "VectorMaintenanceCycle",
    "VectorMaintenanceWorker",
]
