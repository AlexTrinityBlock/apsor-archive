"""Search result counts, per-account index status, and rebuild requests.

``FileIndexSettingsService`` is the root-managed global result counts.
``FileIndexRebuildService`` is bound to one account: its status, a cost
estimate, and starting, cancelling, or resuming that account's own rebuild.
``FileIndexAdminService`` lets root queue a rebuild for every account and see
per-account counts; each job row is still written in its owner's session.
"""

from datetime import datetime

from app.infrastructure.database.session import Database
from app.module.knowledge.domain.file_index_domain import (
    DEFAULT_SEARCH_LIMITS,
    TOP_K_FIELDS,
    TOP_K_MIN,
    RebuildEstimateInputs,
    SearchLimits,
    estimate_rebuild,
)
from app.module.knowledge.exception.domain_error import (
    FileIndexRebuildActiveError,
    FileIndexRebuildNotActiveError,
    FileIndexRebuildNotFoundError,
    FileIndexUpToDateError,
    SearchTopKAbovePoolError,
)
from app.module.knowledge.model.file_index_model import (
    PAUSE_EMBEDDING_ALLOWANCE,
    REBUILD_CANCELLED,
    REBUILD_CANCELLING,
    REBUILD_PAUSED,
    REBUILD_QUEUED,
    REBUILD_RUNNING,
    REBUILD_SCOPE_OUTDATED,
    REQUESTED_BY_ROOT,
    REQUESTED_BY_SELF,
    REQUESTED_BY_SYSTEM,
    FileIndexConfigModel,
    FileIndexRebuildJobModel,
)
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.file_index_protocol import (
    FileIndexConfigRepositoryProtocol,
    FileIndexJobQueueFactory,
    FileIndexRepositoryFactory,
    FileIndexRepositoryProtocol,
)
from app.module.knowledge.schema.file_index_schema import (
    FileIndexAccountStatusSchema,
    FileIndexEstimateSchema,
    FileIndexLimitsSchema,
    FileIndexRebuildAllResultSchema,
    FileIndexRebuildJobSchema,
    FileIndexSettingsReadSchema,
    FileIndexSettingsUpdateSchema,
    FileIndexSettingsValuesSchema,
    FileIndexStatusSchema,
)
from app.shared.text.windows import WINDOW_STRIDE_CHARS
from app.shared.time import utcnow


class FileIndexSettingsService:
    """Root-only read and write of the global search result counts."""

    def __init__(
        self,
        repository: FileIndexConfigRepositoryProtocol,
        *,
        pool_size: int,
    ) -> None:
        self.repository = repository
        # The search candidate pool: the upper bound of every result count.
        self.pool_size = pool_size

    async def get_settings(self) -> FileIndexSettingsReadSchema:
        row = await self.repository.get_singleton()
        return _settings_schema(
            await self.repository.get_limits(), row.updated_at if row else None, self.pool_size
        )

    async def update_settings(
        self,
        payload: FileIndexSettingsUpdateSchema,
    ) -> FileIndexSettingsReadSchema:
        return await self._save(payload.to_limits())

    async def reset_settings(self) -> FileIndexSettingsReadSchema:
        return await self._save(DEFAULT_SEARCH_LIMITS)

    async def _save(self, limits: SearchLimits) -> FileIndexSettingsReadSchema:
        for name in TOP_K_FIELDS:
            if getattr(limits, name) > self.pool_size:
                raise SearchTopKAbovePoolError(name, self.pool_size)
        row = await self.repository.get_singleton() or FileIndexConfigModel(id=1)
        now = utcnow()
        row.file_search_top_k = limits.file_search_top_k
        row.memory_search_top_k = limits.memory_search_top_k
        row.summary_search_top_k = limits.summary_search_top_k
        row.updated_at = now
        await self.repository.save(row)
        return _settings_schema(limits, now, self.pool_size)


def _settings_schema(
    limits: SearchLimits,
    updated_at: datetime | None,
    pool_size: int,
) -> FileIndexSettingsReadSchema:
    return FileIndexSettingsReadSchema(
        config=FileIndexSettingsValuesSchema.from_limits(limits),
        defaults=FileIndexSettingsValuesSchema.from_limits(DEFAULT_SEARCH_LIMITS),
        limits=FileIndexLimitsSchema(top_k_min=TOP_K_MIN, top_k_max=pool_size),
        updated_at=updated_at,
    )


def job_schema(job: FileIndexRebuildJobModel) -> FileIndexRebuildJobSchema:
    return FileIndexRebuildJobSchema(
        id=job.id,
        status=job.status,  # type: ignore[arg-type]
        scope=job.scope,  # type: ignore[arg-type]
        requested_by=job.requested_by,  # type: ignore[arg-type]
        files_total=job.files_total,
        files_done=job.files_done,
        files_skipped=job.files_skipped,
        chunks_written=job.chunks_written,
        contexts_generated=job.contexts_generated,
        contexts_missing=job.contexts_missing,
        error_code=job.error_code,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        updated_at=job.updated_at,
    )


class FileIndexRebuildService:
    """One account's index status, estimate, and rebuild lifecycle."""

    def __init__(
        self,
        *,
        user_id: int,
        repository: FileIndexRepositoryProtocol,
        chunk_repository: ChunkRepositoryProtocol,
        auxiliary_model_configured: bool,
        contextual_retrieval_enabled: bool,
        context_max_chunks: int,
        context_concurrency: int,
        embedding_batch_size: int,
    ) -> None:
        self.user_id = user_id
        self.repository = repository
        self.chunk_repository = chunk_repository
        self.auxiliary_model_configured = auxiliary_model_configured
        self.contexts_enabled = contextual_retrieval_enabled and auxiliary_model_configured
        self.context_max_chunks = context_max_chunks
        self.context_concurrency = context_concurrency
        self.embedding_batch_size = embedding_batch_size

    async def status(self) -> FileIndexStatusSchema:
        active = await self.repository.get_active_job()
        last = await self.repository.get_last_finished_job()
        return FileIndexStatusSchema(
            files_total=await self.repository.count_files(),
            files_outdated=await self.repository.count_outdated(),
            auxiliary_model_configured=self.auxiliary_model_configured,
            active_job=job_schema(active) if active is not None else None,
            last_job=job_schema(last) if last is not None else None,
        )

    async def estimate(self, scope: str) -> FileIndexEstimateSchema:
        counts = await self.repository.estimate_counts(
            scope=scope,
            large_file_chars=self.context_max_chunks * WINDOW_STRIDE_CHARS,
        )
        estimate = estimate_rebuild(
            RebuildEstimateInputs(
                files=counts.files,
                source_chars=counts.source_chars,
                large_files=counts.large_files,
                large_file_chars=counts.large_file_chars,
            ),
            context_enabled=self.contexts_enabled,
            embedding_batch_size=self.embedding_batch_size,
            context_concurrency=self.context_concurrency,
        )
        return FileIndexEstimateSchema(
            scope=scope,  # type: ignore[arg-type]
            files=estimate.files,
            est_chunks=estimate.est_chunks,
            context_calls=estimate.context_calls,
            files_without_context=estimate.files_without_context,
            embedding_batches=estimate.embedding_batches,
            minutes_low=estimate.minutes_low,
            minutes_high=estimate.minutes_high,
            auxiliary_model_configured=self.auxiliary_model_configured,
        )

    async def start(
        self, scope: str, *, requested_by: str = REQUESTED_BY_SELF
    ) -> FileIndexRebuildJobSchema:
        if await self.repository.get_active_job() is not None:
            raise FileIndexRebuildActiveError()
        files = await self.repository.count_target_files(scope, 0)
        if files == 0:
            raise FileIndexUpToDateError()
        job = await self.repository.add_job(
            new_rebuild_job(self.user_id, scope, files, requested_by)
        )
        if job is None:
            raise FileIndexRebuildActiveError()
        return job_schema(job)

    async def cancel(self, job_id: int) -> FileIndexRebuildJobSchema:
        job = await self._require_job(job_id)
        now = utcnow()
        if job.status in (REBUILD_QUEUED, REBUILD_PAUSED):
            await self.chunk_repository.delete_staged(job.id)
            job.status = REBUILD_CANCELLED
            job.cancel_requested = True
            job.lease_until = None
            job.finished_at = now
        elif job.status == REBUILD_RUNNING:
            # The worker notices between files and cleans its staged rows.
            job.status = REBUILD_CANCELLING
            job.cancel_requested = True
        elif job.status != REBUILD_CANCELLING:
            raise FileIndexRebuildNotActiveError(job_id)
        job.updated_at = now
        await self.repository.flush()
        return job_schema(job)

    async def resume(self, job_id: int) -> FileIndexRebuildJobSchema:
        job = await self._require_job(job_id)
        if job.status != REBUILD_PAUSED:
            raise FileIndexRebuildNotActiveError(job_id)
        job.status = REBUILD_QUEUED
        job.error_code = None
        job.updated_at = utcnow()
        await self.repository.flush()
        return job_schema(job)

    async def _require_job(self, job_id: int) -> FileIndexRebuildJobModel:
        job = await self.repository.get_job(job_id, for_update=True)
        if job is None:
            raise FileIndexRebuildNotFoundError(job_id)
        return job


class FileIndexAdminService:
    """Root's cross-account view and fan-out; counts only, never content."""

    def __init__(
        self,
        *,
        database: Database,
        repository_factory: FileIndexRepositoryFactory,
        queue_factory: FileIndexJobQueueFactory,
    ) -> None:
        self.database = database
        self.repository_factory = repository_factory
        self.queue_factory = queue_factory

    async def account_statuses(self) -> list[FileIndexAccountStatusSchema]:
        async with self.database.maintenance_session() as session:
            rows = await self.queue_factory(session).account_statuses()
        return [
            FileIndexAccountStatusSchema(
                user_id=row.user_id,
                username=row.username,
                files_total=row.files_total,
                files_outdated=row.files_outdated,
                job_status=row.job_status,  # type: ignore[arg-type]
                files_done=row.files_done,
                job_files_total=row.job_files_total,
            )
            for row in rows
        ]

    async def rebuild_all(self) -> FileIndexRebuildAllResultSchema:
        """Queue an out-of-date rebuild in every account's own session."""
        queued, active, up_to_date = await queue_outdated_rebuilds(
            self.database,
            self.queue_factory,
            self.repository_factory,
            requested_by=REQUESTED_BY_ROOT,
        )
        return FileIndexRebuildAllResultSchema(
            queued=queued,
            already_active=active,
            up_to_date=up_to_date,
        )


def new_rebuild_job(
    user_id: int, scope: str, files: int, requested_by: str
) -> FileIndexRebuildJobModel:
    """A queued rebuild job with zeroed counters."""
    return FileIndexRebuildJobModel(
        user_id=user_id,
        status=REBUILD_QUEUED,
        scope=scope,
        requested_by=requested_by,
        cancel_requested=False,
        cursor_file_id=0,
        files_total=files,
        files_done=0,
        files_skipped=0,
        chunks_written=0,
        contexts_generated=0,
        contexts_missing=0,
        estimate={},
        attempts=0,
    )


async def queue_outdated_rebuilds(
    database: Database,
    queue_factory: FileIndexJobQueueFactory,
    repository_factory: FileIndexRepositoryFactory,
    *,
    requested_by: str,
) -> tuple[int, int, int]:
    """Queue an ``outdated`` rebuild for every account with files not cut into windows.

    Owner ids come from a maintenance session; each count and job insert runs
    in that owner's own session. A ``system`` job that an account's spent
    embedding allowance paused is queued again here (it pauses again at its
    next file if the allowance still refuses), so the automatic re-index
    resumes without the owner. Returns ``(queued, already_active, up_to_date)``;
    a resumed job counts as queued.
    """
    async with database.maintenance_session() as session:
        accounts = await queue_factory(session).account_ids()
    queued = active = up_to_date = 0
    for owner_id, role in accounts:
        async with database.user_session(owner_id, role) as session:
            repository = repository_factory(session, owner_id)
            job = await repository.get_active_job()
            if job is not None:
                if (
                    job.status == REBUILD_PAUSED
                    and job.requested_by == REQUESTED_BY_SYSTEM
                    and job.error_code == PAUSE_EMBEDDING_ALLOWANCE
                ):
                    job.status = REBUILD_QUEUED
                    job.error_code = None
                    job.updated_at = utcnow()
                    queued += 1
                else:
                    active += 1
                continue
            files = await repository.count_target_files(REBUILD_SCOPE_OUTDATED, 0)
            if files == 0:
                up_to_date += 1
                continue
            added = await repository.add_job(
                new_rebuild_job(owner_id, REBUILD_SCOPE_OUTDATED, files, requested_by)
            )
            if added is None:
                active += 1
                continue
            queued += 1
    return queued, active, up_to_date


__all__ = [
    "FileIndexAdminService",
    "FileIndexRebuildService",
    "FileIndexSettingsService",
    "job_schema",
    "new_rebuild_job",
    "queue_outdated_rebuilds",
]
