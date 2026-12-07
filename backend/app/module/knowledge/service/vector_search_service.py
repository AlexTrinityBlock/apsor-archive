"""Root's vector search settings and the live re-embed / HNSW status.

The settings row is global (read-all, root-write). The status combines three
sources, all free of archive content: aggregate counts from a maintenance
query (``EmbeddingReindexer.stale_counts``), the catalog's view of the managed
HNSW indexes, and the small record the worker's ``VectorMaintenanceWorker``
publishes in the cache.
"""

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.vector_search_domain import (
    DEFAULT_VECTOR_SEARCH,
    EmbeddingSpace,
    InvalidVectorSearchSettingsError,
    VectorSearchSettings,
    wanted_hnsw_index,
)
from app.module.knowledge.exception.domain_error import InvalidVectorSearchConfigError
from app.module.knowledge.model.vector_search_model import VectorSearchConfigModel
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.vector_index_protocol import (
    ChunkMaintenanceProtocol,
    VectorIndexProtocol,
)
from app.module.knowledge.schema.vector_search_schema import (
    VectorIndexStatusSchema,
    VectorMaintenanceState,
    VectorSearchSettingsReadSchema,
    VectorSearchSettingsUpdateSchema,
    VectorSearchSettingsValuesSchema,
    VectorSearchStatusSchema,
)
from app.module.knowledge.service.vector_maintenance_worker import STATUS_CACHE_KEY
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

_WORKER_STATES: frozenset[str] = frozenset(
    {"disabled", "idle", "reembedding", "building", "paused"}
)


class VectorSearchConfigStoreProtocol(Protocol):
    async def get_singleton(self) -> VectorSearchConfigModel | None: ...

    async def get_settings(self) -> VectorSearchSettings: ...

    async def save(self, config: VectorSearchConfigModel) -> VectorSearchConfigModel: ...


type MaintenanceScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
type MaintenanceFactory = Callable[[AsyncSession], ChunkMaintenanceProtocol]


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class VectorSearchSettingsService:
    """Read and write the global vector search settings; report progress."""

    def __init__(
        self,
        *,
        repository: VectorSearchConfigStoreProtocol,
        embedder: EmbedderProtocol,
        maintenance_scope: MaintenanceScope,
        maintenance_factory: MaintenanceFactory,
        index_repository: VectorIndexProtocol,
        cache: CacheProtocol,
        candidate_limit: int,
    ) -> None:
        self.repository = repository
        self.embedder = embedder
        self.maintenance_scope = maintenance_scope
        self.maintenance_factory = maintenance_factory
        self.index_repository = index_repository
        self.cache = cache
        self.candidate_limit = candidate_limit

    async def get_settings(self) -> VectorSearchSettingsReadSchema:
        row = await self.repository.get_singleton()
        settings = await self.repository.get_settings()
        return await self._read(settings, row.updated_at if row else None)

    async def update_settings(
        self,
        payload: VectorSearchSettingsUpdateSchema,
    ) -> VectorSearchSettingsReadSchema:
        try:
            settings = payload.to_settings()
            settings.check_pool(self.candidate_limit)
        except InvalidVectorSearchSettingsError as exc:
            raise InvalidVectorSearchConfigError(str(exc)) from exc
        return await self._save(settings)

    async def reset_settings(self) -> VectorSearchSettingsReadSchema:
        return await self._save(DEFAULT_VECTOR_SEARCH)

    async def _save(self, settings: VectorSearchSettings) -> VectorSearchSettingsReadSchema:
        row = await self.repository.get_singleton() or VectorSearchConfigModel(id=1)
        now = utcnow()
        row.mode = settings.mode
        row.m = settings.m
        row.ef_construction = settings.ef_construction
        row.ef_search = settings.ef_search
        row.iterative_scan = settings.iterative_scan
        row.max_scan_tuples = settings.max_scan_tuples
        row.scan_mem_multiplier = float(settings.scan_mem_multiplier)
        row.updated_at = now
        await self.repository.save(row)
        return await self._read(settings, now)

    async def _read(
        self,
        settings: VectorSearchSettings,
        updated_at: datetime | None,
    ) -> VectorSearchSettingsReadSchema:
        return VectorSearchSettingsReadSchema(
            config=VectorSearchSettingsValuesSchema.from_settings(settings),
            defaults=VectorSearchSettingsValuesSchema.from_settings(DEFAULT_VECTOR_SEARCH),
            updated_at=updated_at,
            status=await self.status(settings),
        )

    async def status(self, settings: VectorSearchSettings) -> VectorSearchStatusSchema:
        """Counts, index catalog state, and the worker's published record."""
        space: EmbeddingSpace | None = None
        if self.embedder.dimension > 0:
            space = EmbeddingSpace(
                model=self.embedder.model_name, dimension=self.embedder.dimension
            )
        stale_chunks = stale_accounts = current = 0
        wanted: str | None = None
        if space is not None:
            async with self.maintenance_scope() as session:
                counts = await self.maintenance_factory(session).stale_counts(space)
            stale_chunks = counts.stale_chunks
            stale_accounts = counts.stale_accounts
            current = counts.current_model_chunks
            spec = wanted_hnsw_index(settings, space, current)
            wanted = spec.name if spec is not None else None
        indexes = [
            VectorIndexStatusSchema(name=index.name, valid=index.valid, size_bytes=index.size_bytes)
            for index in await self.index_repository.list_indexes()
        ]
        published = await self._published()
        raw_state = published.get("state")
        state: VectorMaintenanceState = "unknown"
        if isinstance(raw_state, str) and raw_state in _WORKER_STATES:
            state = raw_state  # type: ignore[assignment]
        error_code = published.get("last_error_code")
        build_seconds = published.get("last_build_seconds")
        return VectorSearchStatusSchema(
            model=space.model if space is not None else None,
            dimension=space.dimension if space is not None else None,
            stale_chunks=stale_chunks,
            stale_accounts=stale_accounts,
            current_model_chunks=current,
            wanted_index=wanted,
            index_ready=any(index.valid and index.name == wanted for index in indexes),
            indexes=indexes,
            worker_state=state,
            last_error_code=error_code if isinstance(error_code, str) else None,
            resume_at=_parse_time(published.get("resume_at")),
            build_retry_at=_parse_time(published.get("build_retry_at")),
            last_build_seconds=(
                float(build_seconds)
                if isinstance(build_seconds, int | float) and not isinstance(build_seconds, bool)
                else None
            ),
            updated_at=_parse_time(published.get("updated_at")),
        )

    async def _published(self) -> dict[str, object]:
        try:
            value = await self.cache.get_json(STATUS_CACHE_KEY)
        except Exception:  # pragma: no cover - the cache is disposable.
            return {}
        return value if isinstance(value, dict) else {}


__all__ = ["VectorSearchSettingsService"]
