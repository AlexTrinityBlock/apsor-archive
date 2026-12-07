"""Persistence for vector search: its settings row, re-embed counts, HNSW DDL.

- ``VectorSearchConfigRepository`` reads and writes the global singleton
  (RLS: read-all, root-write).
- ``ChunkMaintenanceRepository`` runs in a maintenance session and returns
  owner ids and aggregate counts only, never chunk content.
- ``VectorIndexRepository`` creates and drops the managed HNSW indexes on
  ``chunk``. ``CREATE INDEX CONCURRENTLY`` cannot run inside a transaction
  block, so each statement runs on its own autocommit connection of the
  owning login (the table owner); no archive row is read or returned.
"""

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from sqlalchemy import String, func, literal, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.module.knowledge.domain.vector_search_domain import (
    DEFAULT_VECTOR_SEARCH,
    HNSW_BUILD_MAINTENANCE_WORK_MEM,
    HNSW_BUILD_PARALLEL_WORKERS,
    HNSW_INDEX_PREFIX,
    HnswIndexSpec,
    VectorSearchSettings,
)
from app.module.knowledge.model.chunk_model import ChunkModel
from app.module.knowledge.model.vector_search_model import VectorSearchConfigModel
from app.module.knowledge.protocol.vector_index_protocol import (
    HnswIndexState,
    StaleEmbeddingCounts,
)
from app.module.knowledge.repository.chunk_repository import stale_embedding_filters

SINGLETON_ID = 1
# One advisory lock key for HNSW maintenance, so two workers never build at once.
HNSW_LOCK_KEY = 0x6170736F72686E73  # "apsorhns"
_INDEX_NAME = re.compile(rf"^{HNSW_INDEX_PREFIX}[0-9]+_[0-9a-f]{{12}}$")


def settings_from_row(row: VectorSearchConfigModel | None) -> VectorSearchSettings:
    """Return the stored settings, or the built-in defaults without a usable row."""
    if row is None:
        return DEFAULT_VECTOR_SEARCH
    try:
        return VectorSearchSettings(
            mode=row.mode,  # type: ignore[arg-type]
            m=row.m,
            ef_construction=row.ef_construction,
            ef_search=row.ef_search,
            iterative_scan=row.iterative_scan,  # type: ignore[arg-type]
            max_scan_tuples=row.max_scan_tuples,
            scan_mem_multiplier=float(row.scan_mem_multiplier),
        )
    except ValueError:
        return DEFAULT_VECTOR_SEARCH


class VectorSearchConfigRepository:
    """The singleton ``vector_search_config`` row."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_singleton(self) -> VectorSearchConfigModel | None:
        return await self.session.get(VectorSearchConfigModel, SINGLETON_ID)

    async def get_settings(self) -> VectorSearchSettings:
        return settings_from_row(await self.get_singleton())

    async def save(self, config: VectorSearchConfigModel) -> VectorSearchConfigModel:
        self.session.add(config)
        await self.session.flush()
        return config


class ChunkMaintenanceRepository:
    """Cross-account owner ids and counts (maintenance session only)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def owner_ids(self, *, stale_for_model: str | None = None) -> list[int | None]:
        statement = select(ChunkModel.user_id).distinct()
        if stale_for_model is not None:
            statement = statement.where(*stale_embedding_filters(stale_for_model))
        rows = (await self.session.execute(statement.order_by(ChunkModel.user_id))).all()
        return [int(row[0]) if row[0] is not None else None for row in rows]

    async def stale_counts(self, model: str) -> StaleEmbeddingCounts:
        stale = stale_embedding_filters(model)
        statement = select(
            func.count(ChunkModel.id).filter(*stale),
            func.count(func.distinct(func.coalesce(ChunkModel.user_id, 0))).filter(*stale),
            func.count(ChunkModel.id).filter(
                ChunkModel.embedding.is_not(None), ChunkModel.embedding_model == model
            ),
        )
        stale_chunks, stale_accounts, current = (await self.session.execute(statement)).one()
        return StaleEmbeddingCounts(
            stale_chunks=int(stale_chunks or 0),
            stale_accounts=int(stale_accounts or 0),
            current_model_chunks=int(current or 0),
        )

    async def space_dimension(self, model: str) -> int | None:
        """The dimension ``model``'s stored vectors have (one row is enough)."""
        statement = (
            select(func.vector_dims(ChunkModel.embedding))
            .where(ChunkModel.embedding.is_not(None), ChunkModel.embedding_model == model)
            .limit(1)
        )
        value = (await self.session.execute(statement)).scalar_one_or_none()
        return int(value) if value is not None else None


class VectorIndexRepository:
    """DDL for the managed HNSW indexes, one autocommit connection per step."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    @asynccontextmanager
    async def _autocommit(self) -> AsyncIterator[AsyncConnection]:
        async with self.engine.connect() as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            yield connection

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[bool]:
        """Hold the HNSW maintenance advisory lock if it is free."""
        async with self._autocommit() as connection:
            acquired = bool(
                (
                    await connection.execute(
                        text("SELECT pg_try_advisory_lock(:key)"), {"key": HNSW_LOCK_KEY}
                    )
                ).scalar_one()
            )
            try:
                yield acquired
            finally:
                if acquired:
                    await connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": HNSW_LOCK_KEY}
                    )

    async def list_indexes(self) -> Sequence[HnswIndexState]:
        """Every managed HNSW index on ``chunk`` with its validity and size."""
        statement = text(
            """
            SELECT c.relname AS name,
                   i.indisvalid AND i.indisready AS valid,
                   pg_relation_size(c.oid) AS size_bytes
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            WHERE i.indrelid = 'chunk'::regclass
              AND c.relname LIKE :prefix
            ORDER BY c.relname
            """
        )
        async with self._autocommit() as connection:
            rows = (await connection.execute(statement, {"prefix": f"{HNSW_INDEX_PREFIX}%"})).all()
        return [
            HnswIndexState(
                name=str(row.name), valid=bool(row.valid), size_bytes=int(row.size_bytes)
            )
            for row in rows
        ]

    async def build(self, spec: HnswIndexSpec) -> None:
        """``CREATE INDEX CONCURRENTLY`` the index ``spec`` describes.

        Reads and writes on ``chunk`` continue during the build; the planner
        ignores the index until it is valid. A failed build leaves an invalid
        index, which the caller drops before trying again.
        """
        name = _checked_name(spec.name)
        dimension = int(spec.dimension)
        async with self._autocommit() as connection:
            model = _string_literal(connection, spec.model)
            await connection.execute(
                text("SELECT set_config('maintenance_work_mem', :value, false)"),
                {"value": HNSW_BUILD_MAINTENANCE_WORK_MEM},
            )
            await connection.execute(
                text("SELECT set_config('max_parallel_maintenance_workers', :value, false)"),
                {"value": str(HNSW_BUILD_PARALLEL_WORKERS)},
            )
            try:
                # Every interpolated value is checked above: the name matches
                # the managed pattern, the numbers are ints, and the model is
                # quoted by the dialect's literal renderer.
                await connection.execute(
                    text(
                        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON chunk "
                        f"USING hnsw ((embedding::halfvec({dimension})) halfvec_ip_ops) "
                        f"WITH (m = {int(spec.m)}, ef_construction = {int(spec.ef_construction)}) "
                        f"WHERE embedding_model = {model} "
                        f"AND vector_dims(embedding) = {dimension}"
                    )
                )
            finally:
                await connection.execute(text("RESET maintenance_work_mem"))
                await connection.execute(text("RESET max_parallel_maintenance_workers"))

    async def drop(self, name: str) -> None:
        checked = _checked_name(name)
        async with self._autocommit() as connection:
            await connection.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {checked}"))


def _checked_name(name: str) -> str:
    if not _INDEX_NAME.fullmatch(name):
        raise ValueError("not a managed HNSW index name")
    return name


def _string_literal(connection: AsyncConnection, value: str) -> str:
    """Render ``value`` as an SQL string literal with the dialect's quoting."""
    return str(
        literal(value, type_=String()).compile(
            dialect=connection.dialect, compile_kwargs={"literal_binds": True}
        )
    )


__all__ = [
    "HNSW_LOCK_KEY",
    "ChunkMaintenanceRepository",
    "VectorIndexRepository",
    "VectorSearchConfigRepository",
    "settings_from_row",
]
