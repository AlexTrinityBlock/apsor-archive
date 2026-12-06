"""File index profile settings, per-account status, and rebuild requests.

``FileIndexSettingsService`` is the root-managed global profile.
``FileIndexRebuildService`` is bound to one account: its status, a cost
estimate, and starting, cancelling, or resuming that account's own rebuild.
``FileIndexAdminService`` lets root queue a rebuild for every account and see
per-account counts; each job row is still written in its owner's session.
"""

from datetime import datetime

from app.infrastructure.database.session import Database
from app.module.knowledge.domain.file_index_domain import (
    CHAR_SIZE_RANGE,
    DEFAULT_PROFILE,
    PRESETS,
    TOKEN_SIZE_RANGE,
    TOP_K_FIELDS,
    TOP_K_MIN,
    FileIndexProfile,
    RebuildEstimateInputs,
    estimate_rebuild,
    preset_profile,
)
from app.module.knowledge.exception.domain_error import (
    FileIndexRebuildActiveError,
    FileIndexRebuildNotActiveError,
    FileIndexRebuildNotFoundError,
    FileIndexUpToDateError,
    SearchTopKAbovePoolError,
)
from app.module.knowledge.model.file_index_model import (
    REBUILD_CANCELLED,
    REBUILD_CANCELLING,
    REBUILD_PAUSED,
    REBUILD_QUEUED,
    REBUILD_RUNNING,
    REBUILD_SCOPE_OUTDATED,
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
    FileIndexPresetSchema,
    FileIndexRebuildAllResultSchema,
    FileIndexRebuildJobSchema,
    FileIndexSettingsReadSchema,
    FileIndexSettingsUpdateSchema,
    FileIndexSettingsValuesSchema,
    FileIndexStatusSchema,
)
from app.shared.text.token_estimate import estimate_tokens
from app.shared.time import utcnow


class FileIndexSettingsService:
    """Root-only read and write of the global file index profile."""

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
            self.profile_of(row), row.updated_at if row else None, self.pool_size
        )

    @staticmethod
    def profile_of(row: FileIndexConfigModel | None) -> FileIndexProfile:
        if row is None:
            return DEFAULT_PROFILE
        try:
            return FileIndexProfile(
                preset=row.preset,
                chunk_unit="tokens" if row.chunk_unit == "tokens" else "chars",
                chunk_size=row.chunk_size,
                chunk_overlap=row.chunk_overlap,
                file_search_top_k=row.file_search_top_k,
                memory_search_top_k=row.memory_search_top_k,
                summary_search_top_k=row.summary_search_top_k,
            )
        except ValueError:
            return DEFAULT_PROFILE

    async def update_settings(
        self,
        payload: FileIndexSettingsUpdateSchema,
    ) -> FileIndexSettingsReadSchema:
        return await self._save(payload.to_profile())

    async def reset_settings(self) -> FileIndexSettingsReadSchema:
        return await self._save(DEFAULT_PROFILE)

    async def _save(self, profile: FileIndexProfile) -> FileIndexSettingsReadSchema:
        for name in TOP_K_FIELDS:
            if getattr(profile, name) > self.pool_size:
                raise SearchTopKAbovePoolError(name, self.pool_size)
        row = await self.repository.get_singleton() or FileIndexConfigModel(id=1)
        now = utcnow()
        row.preset = profile.preset
        row.chunk_unit = profile.chunk_unit
        row.chunk_size = profile.chunk_size
        row.chunk_overlap = profile.chunk_overlap
        row.file_search_top_k = profile.file_search_top_k
        row.memory_search_top_k = profile.memory_search_top_k
        row.summary_search_top_k = profile.summary_search_top_k
        row.updated_at = now
        await self.repository.save(row)
        return _settings_schema(profile, now, self.pool_size)


def _settings_schema(
    profile: FileIndexProfile,
    updated_at: datetime | None,
    pool_size: int,
) -> FileIndexSettingsReadSchema:
    presets = [
        FileIndexPresetSchema(
            id=preset_id,  # type: ignore[arg-type]
            chunk_unit=values.chunk_unit,
            chunk_size=values.chunk_size,
            chunk_overlap=values.chunk_overlap,
            file_search_top_k=values.file_search_top_k,
            profile_key=preset_profile(preset_id).profile_key,
        )
        for preset_id, values in PRESETS.items()
    ]
    return FileIndexSettingsReadSchema(
        config=FileIndexSettingsValuesSchema.from_profile(profile),
        defaults=FileIndexSettingsValuesSchema.from_profile(DEFAULT_PROFILE),
        presets=presets,
        limits=FileIndexLimitsSchema(
            token_size_min=TOKEN_SIZE_RANGE[0],
            token_size_max=TOKEN_SIZE_RANGE[1],
            char_size_min=CHAR_SIZE_RANGE[0],
            char_size_max=CHAR_SIZE_RANGE[1],
            top_k_min=TOP_K_MIN,
            top_k_max=pool_size,
        ),
        profile_key=profile.profile_key,
        updated_at=updated_at,
    )


def job_schema(job: FileIndexRebuildJobModel) -> FileIndexRebuildJobSchema:
    return FileIndexRebuildJobSchema(
        id=job.id,
        status=job.status,  # type: ignore[arg-type]
        scope=job.scope,  # type: ignore[arg-type]
        target_profile=job.target_profile,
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
        profile: FileIndexProfile,
        auxiliary_model_configured: bool,
        contextual_retrieval_enabled: bool,
        context_max_chunks: int,
        context_concurrency: int,
        embedding_batch_size: int,
    ) -> None:
        self.user_id = user_id
        self.repository = repository
        self.chunk_repository = chunk_repository
        self.profile = profile
        self.auxiliary_model_configured = auxiliary_model_configured
        self.contexts_enabled = contextual_retrieval_enabled and auxiliary_model_configured
        self.context_max_chunks = context_max_chunks
        self.context_concurrency = context_concurrency
        self.embedding_batch_size = embedding_batch_size

    async def status(self) -> FileIndexStatusSchema:
        target = self.profile.profile_key
        active = await self.repository.get_active_job()
        last = await self.repository.get_last_finished_job()
        return FileIndexStatusSchema(
            profile_key=target,
            preset=self.profile.preset,  # type: ignore[arg-type]
            files_total=await self.repository.count_files(),
            files_outdated=await self.repository.count_outdated(target),
            auxiliary_model_configured=self.auxiliary_model_configured,
            active_job=job_schema(active) if active is not None else None,
            last_job=job_schema(last) if last is not None else None,
        )

    async def estimate(self, scope: str) -> FileIndexEstimateSchema:
        target = self.profile.profile_key
        large_chars = self.context_max_chunks * self.profile.approx_chars_per_chunk
        counts = await self.repository.estimate_counts(
            scope=scope,
            target_profile=target,
            large_file_chars=large_chars,
        )
        sample_text = "\n".join(counts.sample)
        estimate = estimate_rebuild(
            RebuildEstimateInputs(
                files=counts.files,
                source_chars=counts.source_chars,
                sample_chars=len(sample_text),
                sample_tokens=estimate_tokens(sample_text),
                large_files=counts.large_files,
                large_file_chars=counts.large_file_chars,
            ),
            self.profile,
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

    async def start(self, scope: str, *, requested_by: str = "self") -> FileIndexRebuildJobSchema:
        if await self.repository.get_active_job() is not None:
            raise FileIndexRebuildActiveError()
        target = self.profile.profile_key
        files = await self.repository.count_target_files(scope, target, 0)
        if files == 0:
            raise FileIndexUpToDateError()
        job = await self.repository.add_job(
            FileIndexRebuildJobModel(
                user_id=self.user_id,
                status=REBUILD_QUEUED,
                scope=scope,
                target_profile=target,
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
        profile: FileIndexProfile,
        repository_factory: FileIndexRepositoryFactory,
        queue_factory: FileIndexJobQueueFactory,
    ) -> None:
        self.database = database
        self.profile = profile
        self.repository_factory = repository_factory
        self.queue_factory = queue_factory

    async def account_statuses(self) -> list[FileIndexAccountStatusSchema]:
        async with self.database.maintenance_session() as session:
            rows = await self.queue_factory(session).account_statuses(self.profile.profile_key)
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
        async with self.database.maintenance_session() as session:
            accounts = await self.queue_factory(session).account_ids()
        queued = active = up_to_date = 0
        target = self.profile.profile_key
        for owner_id, role in accounts:
            async with self.database.user_session(owner_id, role) as session:
                repository = self.repository_factory(session, owner_id)
                if await repository.get_active_job() is not None:
                    active += 1
                    continue
                files = await repository.count_target_files(REBUILD_SCOPE_OUTDATED, target, 0)
                if files == 0:
                    up_to_date += 1
                    continue
                added = await repository.add_job(
                    FileIndexRebuildJobModel(
                        user_id=owner_id,
                        status=REBUILD_QUEUED,
                        scope=REBUILD_SCOPE_OUTDATED,
                        target_profile=target,
                        requested_by="root",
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
                )
                if added is None:
                    active += 1
                    continue
                queued += 1
        return FileIndexRebuildAllResultSchema(
            queued=queued,
            already_active=active,
            up_to_date=up_to_date,
        )


__all__ = [
    "FileIndexAdminService",
    "FileIndexRebuildService",
    "FileIndexSettingsService",
    "job_schema",
]
