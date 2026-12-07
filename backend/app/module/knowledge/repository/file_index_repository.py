"""Persistence for the search result counts and per-account rebuild jobs.

``FileIndexConfigRepository`` reads and writes the global singleton (RLS:
read-all, root-write). ``FileIndexRepository`` is bound to one owner and runs
inside that owner's session; every statement also names the owner. The
``FileIndexJobQueue`` runs in a maintenance session and touches job ids,
owner ids, statuses, and counters only, never file names or chunk text.
"""

from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.module.knowledge.domain.file_index_domain import (
    DEFAULT_SEARCH_LIMITS,
    SearchLimits,
)
from app.module.knowledge.model.chunk_model import SOURCE_FILE, ChunkModel
from app.module.knowledge.model.file_index_model import (
    REBUILD_ACTIVE_STATUSES,
    REBUILD_SCOPE_ALL,
    REBUILD_SCOPE_OUTDATED,
    FileIndexConfigModel,
    FileIndexRebuildJobModel,
)
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.protocol.file_index_protocol import (
    AccountIndexStatus,
    EstimateCounts,
)
from app.shared.text.windows import WINDOW_SHAPE

SINGLETON_ID = 1


def limits_from_row(row: FileIndexConfigModel | None) -> SearchLimits:
    """Return the stored result counts, or the built-in defaults without a row."""
    if row is None:
        return DEFAULT_SEARCH_LIMITS
    try:
        return SearchLimits(
            file_search_top_k=row.file_search_top_k,
            memory_search_top_k=row.memory_search_top_k,
            summary_search_top_k=row.summary_search_top_k,
        )
    except ValueError:
        return DEFAULT_SEARCH_LIMITS


async def load_search_limits(session: AsyncSession) -> SearchLimits:
    """Read the global result counts in any session (the table is read-all)."""
    return await FileIndexConfigRepository(session).get_limits()


class FileIndexConfigRepository:
    """The singleton ``file_index_config`` row."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_singleton(self) -> FileIndexConfigModel | None:
        return await self.session.get(FileIndexConfigModel, SINGLETON_ID)

    async def get_limits(self) -> SearchLimits:
        return limits_from_row(await self.get_singleton())

    async def save(self, config: FileIndexConfigModel) -> FileIndexConfigModel:
        self.session.add(config)
        await self.session.flush()
        return config


class FileIndexRepository:
    """One owner's file-index status, estimates, and rebuild jobs."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    # --- files ---------------------------------------------------------------

    def _current_files(self) -> list[ColumnElement[bool]]:
        return [
            FileModel.user_id == self.user_id,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
        ]

    def _scope_filter(self, scope: str) -> list[ColumnElement[bool]]:
        """``outdated``: files not cut into windows yet; ``all``: every file."""
        if scope == REBUILD_SCOPE_ALL:
            return []
        return [
            or_(
                FileModel.chunk_profile.is_(None),
                FileModel.chunk_profile != WINDOW_SHAPE,
            )
        ]

    async def count_files(self) -> int:
        statement = select(func.count(FileModel.id)).where(*self._current_files())
        return int((await self.session.execute(statement)).scalar_one())

    async def count_outdated(self) -> int:
        statement = select(func.count(FileModel.id)).where(
            *self._current_files(),
            *self._scope_filter(REBUILD_SCOPE_OUTDATED),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def count_target_files(self, scope: str, after_id: int) -> int:
        statement = select(func.count(FileModel.id)).where(
            *self._current_files(),
            *self._scope_filter(scope),
            FileModel.id > after_id,
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def next_target_file_ids(
        self,
        *,
        scope: str,
        after_id: int,
        limit: int,
    ) -> list[int]:
        statement = (
            select(FileModel.id)
            .where(
                *self._current_files(),
                *self._scope_filter(scope),
                FileModel.id > after_id,
            )
            .order_by(FileModel.id)
            .limit(limit)
        )
        return [int(value) for value in (await self.session.execute(statement)).scalars()]

    async def estimate_counts(
        self,
        *,
        scope: str,
        large_file_chars: int,
    ) -> EstimateCounts:
        """Aggregate sizes of the files a rebuild would visit (counts only).

        ``large_file_chars`` classifies a file as too large for contextual
        retrieval by its current text length, a threshold the caller derives
        from the window stride and the per-file context limit.
        """
        per_file = (
            select(
                ChunkModel.source_id.label("file_id"),
                func.sum(ChunkModel.char_count).label("chars"),
                func.count(ChunkModel.id).label("chunks"),
            )
            .join(
                FileModel,
                and_(
                    FileModel.id == ChunkModel.source_id,
                    FileModel.user_id == ChunkModel.user_id,
                ),
            )
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == SOURCE_FILE,
                ChunkModel.is_current.is_(True),
                *self._current_files(),
                *self._scope_filter(scope),
            )
            .group_by(ChunkModel.source_id)
            .subquery()
        )
        row = (
            await self.session.execute(
                select(
                    func.count(per_file.c.file_id),
                    func.coalesce(func.sum(per_file.c.chars), 0),
                    func.count(per_file.c.file_id).filter(per_file.c.chars > large_file_chars),
                    func.coalesce(
                        func.sum(per_file.c.chars).filter(per_file.c.chars > large_file_chars),
                        0,
                    ),
                )
            )
        ).one()
        return EstimateCounts(
            files=int(row[0]),
            source_chars=int(row[1]),
            large_files=int(row[2]),
            large_file_chars=int(row[3]),
        )

    async def lock_current_file(self, file_id: int) -> FileModel | None:
        statement = (
            select(FileModel)
            .where(FileModel.id == file_id, *self._current_files())
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_file(self, file_id: int) -> FileModel | None:
        statement = select(FileModel).where(FileModel.id == file_id, *self._current_files())
        return (await self.session.execute(statement)).scalar_one_or_none()

    # --- jobs ----------------------------------------------------------------

    async def add_job(self, job: FileIndexRebuildJobModel) -> FileIndexRebuildJobModel | None:
        """Insert a queued job, or return ``None`` when one is already active.

        Two concurrent starts (a double click, or root's fan-out racing the
        owner) both pass the active-job check; the partial unique index
        rejects the loser, and only its savepoint is rolled back.
        """
        job.user_id = self.user_id
        try:
            async with self.session.begin_nested():
                self.session.add(job)
                await self.session.flush()
        except IntegrityError:
            if await self.get_active_job() is None:
                raise
            return None
        return job

    async def get_job(
        self,
        job_id: int,
        *,
        for_update: bool = False,
    ) -> FileIndexRebuildJobModel | None:
        statement = select(FileIndexRebuildJobModel).where(
            FileIndexRebuildJobModel.user_id == self.user_id,
            FileIndexRebuildJobModel.id == job_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_active_job(self) -> FileIndexRebuildJobModel | None:
        statement = select(FileIndexRebuildJobModel).where(
            FileIndexRebuildJobModel.user_id == self.user_id,
            FileIndexRebuildJobModel.status.in_(REBUILD_ACTIVE_STATUSES),
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_last_finished_job(self) -> FileIndexRebuildJobModel | None:
        statement = (
            select(FileIndexRebuildJobModel)
            .where(
                FileIndexRebuildJobModel.user_id == self.user_id,
                FileIndexRebuildJobModel.status.not_in(REBUILD_ACTIVE_STATUSES),
            )
            .order_by(FileIndexRebuildJobModel.id.desc())
            .limit(1)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def extend_lease(self, job_id: int, until: datetime) -> None:
        """Keep this owner's running job's lease fresh."""
        await self.session.execute(
            update(FileIndexRebuildJobModel)
            .where(
                FileIndexRebuildJobModel.user_id == self.user_id,
                FileIndexRebuildJobModel.id == job_id,
                FileIndexRebuildJobModel.status.in_(("running", "cancelling")),
            )
            .values(lease_until=until)
        )

    async def flush(self) -> None:
        await self.session.flush()


class FileIndexJobQueue:
    """Cross-account job bookkeeping; maintenance session, ids and counts only."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def cancelling_jobs(self, now: datetime) -> list[tuple[int, int, str]]:
        """Return ``cancelling`` jobs no worker holds, for staged-row cleanup."""
        rows = await self.session.execute(
            text(
                """
                SELECT j.id, j.user_id, u.role
                FROM file_index_rebuild_job j
                JOIN app_user u ON u.id = j.user_id
                WHERE j.status = 'cancelling'
                  AND (j.lease_until IS NULL OR j.lease_until < :now)
                ORDER BY j.id
                """
            ),
            {"now": now},
        )
        return [(int(row[0]), int(row[1]), str(row[2] or "user")) for row in rows.all()]

    async def recover_stale(self, now: datetime) -> int:
        """Requeue running jobs whose lease expired (the worker crashed)."""
        result = await self.session.execute(
            text(
                """
                UPDATE file_index_rebuild_job
                SET status = 'queued', lease_until = NULL, updated_at = :now
                WHERE status = 'running' AND lease_until < :now
                """
            ),
            {"now": now},
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def claim(self, now: datetime, lease: timedelta) -> tuple[int, int, str] | None:
        """Lease the oldest queued job; return ``(job_id, user_id, role)``."""
        row = (
            await self.session.execute(
                text(
                    """
                    WITH next_job AS MATERIALIZED (
                        SELECT id FROM file_index_rebuild_job
                        WHERE status = 'queued'
                        ORDER BY created_at, id
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    UPDATE file_index_rebuild_job AS job
                    SET status = 'running', lease_until = :lease_until,
                        attempts = job.attempts + 1,
                        started_at = coalesce(job.started_at, :now),
                        updated_at = :now
                    FROM next_job
                    WHERE job.id = next_job.id
                    RETURNING job.id, job.user_id
                    """
                ),
                {"now": now, "lease_until": now + lease},
            )
        ).one_or_none()
        if row is None:
            return None
        job_id, user_id = int(row[0]), int(row[1])
        role = (
            await self.session.execute(
                text("SELECT role FROM app_user WHERE id = :user_id"),
                {"user_id": user_id},
            )
        ).scalar_one_or_none()
        return job_id, user_id, str(role or "user")

    async def account_ids(self) -> list[tuple[int, str]]:
        rows = await self.session.execute(text("SELECT id, role FROM app_user ORDER BY id"))
        return [(int(row[0]), str(row[1] or "user")) for row in rows.all()]

    async def account_statuses(self) -> list[AccountIndexStatus]:
        """Per-account counts and job status; never paths or content."""
        rows = await self.session.execute(
            text(
                """
                SELECT u.id, u.username,
                       coalesce(f.files_total, 0) AS files_total,
                       coalesce(f.files_outdated, 0) AS files_outdated,
                       j.status, coalesce(j.files_done, 0), coalesce(j.files_total, 0)
                FROM app_user u
                LEFT JOIN (
                    SELECT user_id,
                           count(*) AS files_total,
                           count(*) FILTER (
                               WHERE chunk_profile IS DISTINCT FROM :target
                           ) AS files_outdated
                    FROM file
                    WHERE is_current AND deleted_at IS NULL
                    GROUP BY user_id
                ) f ON f.user_id = u.id
                LEFT JOIN file_index_rebuild_job j
                    ON j.user_id = u.id
                   AND j.status IN ('queued', 'running', 'paused', 'cancelling')
                ORDER BY u.id
                """
            ),
            {"target": WINDOW_SHAPE},
        )
        return [
            AccountIndexStatus(
                user_id=int(row[0]),
                username=str(row[1]),
                files_total=int(row[2]),
                files_outdated=int(row[3]),
                job_status=str(row[4]) if row[4] is not None else None,
                files_done=int(row[5]),
                job_files_total=int(row[6]),
            )
            for row in rows.all()
        ]


__all__ = [
    "SINGLETON_ID",
    "FileIndexConfigRepository",
    "FileIndexJobQueue",
    "FileIndexRepository",
    "limits_from_row",
    "load_search_limits",
]
