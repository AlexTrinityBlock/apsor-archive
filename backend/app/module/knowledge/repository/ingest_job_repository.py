"""SQLAlchemy persistence and lease operations for ingestion jobs.

Two access modes exist:

* an owner-scoped repository (``user_id`` set) used by request handlers and by
  per-job worker work; every read and write carries ``user_id``;
* a maintenance repository (``user_id=None``) used only with
  ``maintenance_session`` to claim and recover jobs across owners.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TypeVar
from uuid import uuid4

from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.ingest_job_model import (
    INGEST_ACTIVE_STATUSES,
    INGEST_PROCESSING_STATUSES,
    INGEST_SOURCE_REINGEST,
    INGEST_STATUS_FAILED,
    INGEST_STATUS_PARSING,
    INGEST_STATUS_QUEUED,
    REINGEST_MODE_PAGES,
    FileIngestJobModel,
)
from app.shared.time import utcnow

_Row = TypeVar("_Row")
# Namespace of the per-path writer lock (``lock_path``).
_PATH_LOCK_SCOPE = "apsor.file_path_write"
# Namespace of the per-owner file-tree lock (``lock_tree``): moves vs enqueues.
_TREE_LOCK_SCOPE = "apsor.file_tree_move"


@dataclass(frozen=True)
class RequeuedJob:
    """Immutable outcome of one atomic stale-job requeue."""

    user_id: int
    old_file_id: int | None
    # The interrupted attempt's token: only its own staged row is discarded.
    attempt_token: str | None = None


class IngestJobRepository:
    """Queries over the durable job queue; no parsing decisions live here."""

    def __init__(self, session: AsyncSession, user_id: int | None = None) -> None:
        self.session = session
        self.user_id = user_id

    def _scoped(self, statement: Select[_Row]) -> Select[_Row]:
        """Apply the owner predicate when this repository is not maintenance."""
        if self.user_id is None:
            return statement
        return statement.where(FileIngestJobModel.user_id == self.user_id)

    async def add(self, job: FileIngestJobModel) -> FileIngestJobModel:
        if self.user_id is not None:
            job.user_id = self.user_id
        self.session.add(job)
        await self.session.flush()
        return job

    async def get(self, job_id: int) -> FileIngestJobModel | None:
        statement = self._scoped(select(FileIngestJobModel).where(FileIngestJobModel.id == job_id))
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_recent(self, *, limit: int, offset: int) -> list[FileIngestJobModel]:
        statement = (
            self._scoped(
                select(FileIngestJobModel).order_by(
                    FileIngestJobModel.created_at.desc(),
                    FileIngestJobModel.id.desc(),
                )
            )
            .offset(offset)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def count(self) -> int:
        statement = self._scoped(select(func.count(FileIngestJobModel.id)))
        return int((await self.session.execute(statement)).scalar_one())

    async def active_for_path(self, path: str) -> FileIngestJobModel | None:
        """This owner's queued or running job for ``path``, if any (at most one)."""
        if self.user_id is None:
            raise ValueError("the active job of a path is owner-scoped")
        statement = self._scoped(
            select(FileIngestJobModel).where(
                FileIngestJobModel.path == path,
                FileIngestJobModel.status.in_(INGEST_ACTIVE_STATUSES),
            )
        ).limit(1)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def reserve_file_id(self) -> int:
        """Take the next ``file.id`` from its identity sequence for a future row.

        The sequence is global, so the id is never handed out again; reading
        it touches no file row and needs only the sequence grant.
        """
        statement = select(func.nextval(func.pg_get_serial_sequence("file", "id")))
        return int((await self.session.execute(statement)).scalar_one())

    async def for_target(self, file_id: int) -> FileIngestJobModel | None:
        """This owner's job that reserved ``file_id``, whatever its status."""
        if self.user_id is None:
            raise ValueError("the job of a reserved file id is owner-scoped")
        statement = self._scoped(
            select(FileIngestJobModel).where(FileIngestJobModel.target_file_id == file_id)
        ).limit(1)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def detach_file(self, file_id: int) -> None:
        """Clear ``file_id`` on this owner's jobs that point at ``file_id``.

        Deleting a staged file row would otherwise delete its job through the
        ``ON DELETE CASCADE`` foreign key; the heartbeat is left unchanged.
        """
        if self.user_id is None:
            raise ValueError("detaching a staged file is owner-scoped")
        await self.session.execute(
            update(FileIngestJobModel)
            .where(
                FileIngestJobModel.user_id == self.user_id,
                FileIngestJobModel.file_id == file_id,
            )
            .values(file_id=None, updated_at=FileIngestJobModel.updated_at)
        )

    async def owns_attempt(self, job_id: int, attempt_token: str) -> bool:
        """Lock the job and say whether attempt ``attempt_token`` still runs it.

        The row lock is held until the caller's transaction ends, so a
        recovery that would requeue the job waits for the write it fences.
        """
        statement = self._scoped(
            select(FileIngestJobModel.id)
            .where(
                FileIngestJobModel.id == job_id,
                FileIngestJobModel.attempt_token == attempt_token,
                FileIngestJobModel.status.in_(INGEST_PROCESSING_STATUSES),
            )
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def lock_tree(self, *, exclusive: bool) -> None:
        """Hold this owner's file-tree lock shared until the transaction ends.

        Every enqueue holds it shared, a move holds it exclusive
        (:meth:`try_lock_tree_exclusive`). A move therefore sees every job
        queued before it, and no job is queued while a move decides.
        ``exclusive`` waits without a bound; moves use the bounded try instead.
        """
        if self.user_id is None:
            raise ValueError("the file-tree lock is owner-scoped")
        function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        await self.session.execute(
            text(f"SELECT {function}(hashtext(:scope), hashtext(:key))"),
            {"scope": _TREE_LOCK_SCOPE, "key": str(self.user_id)},
        )

    async def try_lock_tree_exclusive(
        self,
        *,
        timeout_seconds: float,
        poll_seconds: float = 0.1,
    ) -> bool:
        """Take the file-tree lock exclusive within ``timeout_seconds``, or give up.

        It polls ``pg_try_advisory_xact_lock`` instead of waiting in the lock
        queue: a long shared hold (a large copy into the archive) makes a move
        report busy after a few seconds, and uploads queued behind a waiting
        move never stall. Re-taking a lock this transaction holds succeeds.
        """
        if self.user_id is None:
            raise ValueError("the file-tree lock is owner-scoped")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout_seconds)
        while True:
            taken = await self.session.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtext(:scope), hashtext(:key))"),
                {"scope": _TREE_LOCK_SCOPE, "key": str(self.user_id)},
            )
            if taken.scalar_one():
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(poll_seconds)

    async def active_paths(
        self,
        *,
        exact: Sequence[str],
        under: Sequence[str],
        limit: int,
    ) -> list[str]:
        """Paths of this owner's queued or running jobs at or inside the given paths.

        ``exact`` matches a job's path exactly; ``under`` matches a folder
        and everything below it (an exact prefix test, so ``%`` and ``_`` in
        names are not wildcards).
        """
        if self.user_id is None:
            raise ValueError("active job paths are owner-scoped")
        conditions: list[ColumnElement[bool]] = []
        if exact:
            conditions.append(FileIngestJobModel.path.in_(list(exact)))
        for folder in under:
            conditions.append(FileIngestJobModel.path == folder)
            conditions.append(func.starts_with(FileIngestJobModel.path, f"{folder.rstrip('/')}/"))
        if not conditions:
            return []
        statement = (
            select(FileIngestJobModel.path)
            .where(
                FileIngestJobModel.user_id == self.user_id,
                FileIngestJobModel.status.in_(INGEST_ACTIVE_STATUSES),
                or_(*conditions),
            )
            .distinct()
            .order_by(FileIngestJobModel.path)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def lock_path(self, path: str) -> None:
        """Serialize writers of one owner's path until this transaction ends.

        A transaction-level advisory lock keyed by owner and path: two
        concurrent ``text_edit`` calls on the same file read, decide, and
        enqueue one after the other instead of both editing the same version.
        """
        if self.user_id is None:
            raise ValueError("a path lock is owner-scoped")
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope), hashtext(:key))"),
            {"scope": _PATH_LOCK_SCOPE, "key": f"{self.user_id}:{path}"},
        )

    async def page_reindex_candidates(
        self,
        *,
        extensions: tuple[str, ...],
        after_file_id: int,
        limit: int,
    ) -> list[FileModel]:
        """Current files of this owner that still need the page re-index.

        A candidate is a current, stored, non-deleted file version with a
        page-based extension whose chunks predate page numbers
        (``page_index_version IS NULL``), that never had a page re-index job
        (whatever its outcome, so a second run enqueues nothing twice), and
        whose path has no active job right now. Owner-scoped only.
        """
        if self.user_id is None:
            raise ValueError("page re-index candidates are owner-scoped")
        job = FileIngestJobModel
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.is_current.is_(True),
                FileModel.deleted_at.is_(None),
                FileModel.storage_key.is_not(None),
                FileModel.page_index_version.is_(None),
                FileModel.extension.in_(extensions),
                FileModel.id > after_file_id,
                ~exists().where(
                    and_(
                        job.user_id == FileModel.user_id,
                        job.source_file_id == FileModel.id,
                        job.reingest_mode == REINGEST_MODE_PAGES,
                    )
                ),
                ~exists().where(
                    and_(
                        job.user_id == FileModel.user_id,
                        job.path == FileModel.raw_file_path,
                        job.status.in_(INGEST_ACTIVE_STATUSES),
                    )
                ),
            )
            .order_by(FileModel.id)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def _claim(
        self,
        statement: Select[FileIngestJobModel],
        *,
        now: datetime,
    ) -> FileIngestJobModel | None:
        job = (
            await self.session.execute(statement.with_for_update(skip_locked=True))
        ).scalar_one_or_none()
        if job is None:
            return None
        job.status = INGEST_STATUS_PARSING
        job.stage = "Reading and extracting text"
        job.progress_pct = 5
        job.stage_done = None
        job.stage_total = None
        job.stage_unit = None
        job.attempts += 1
        job.attempt_token = str(uuid4())
        job.started_at = now
        job.finished_at = None
        job.error_code = None
        job.error_detail = None
        job.updated_at = now
        await self.session.flush()
        return job

    async def claim_next(self) -> FileIngestJobModel | None:
        """Lease the oldest queued job with ``FOR UPDATE SKIP LOCKED``."""
        statement = self._scoped(
            select(FileIngestJobModel)
            .where(FileIngestJobModel.status == INGEST_STATUS_QUEUED)
            .order_by(FileIngestJobModel.created_at, FileIngestJobModel.id)
            .limit(1)
        )
        return await self._claim(statement, now=utcnow())

    async def claim(self, job_id: int) -> FileIngestJobModel | None:
        """Lease one specific queued job, used by tests and the ``--once`` mode."""
        statement = self._scoped(
            select(FileIngestJobModel)
            .where(
                FileIngestJobModel.id == job_id,
                FileIngestJobModel.status == INGEST_STATUS_QUEUED,
            )
            .limit(1)
        )
        return await self._claim(statement, now=utcnow())

    async def list_stale(self, *, stale_before: datetime) -> list[FileIngestJobModel]:
        """Lock and return processing jobs whose heartbeat has expired."""
        statement = self._scoped(
            select(FileIngestJobModel)
            .where(
                FileIngestJobModel.status.in_(INGEST_PROCESSING_STATUSES),
                FileIngestJobModel.updated_at < stale_before,
            )
            .with_for_update(skip_locked=True)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def clear_file_id(self, job_id: int) -> None:
        """Detach a staged file without refreshing the job heartbeat.

        Startup recovery must clear the foreign key before deleting the staged
        file (``ON DELETE CASCADE`` would otherwise remove the job). The
        heartbeat must stay stale so the requeue query still sees the row, so
        ``updated_at`` is assigned to itself to suppress the column's
        ``onupdate`` default.
        """
        statement = (
            update(FileIngestJobModel)
            .where(FileIngestJobModel.id == job_id)
            .values(file_id=None, updated_at=FileIngestJobModel.updated_at)
        )
        if self.user_id is not None:
            statement = statement.where(FileIngestJobModel.user_id == self.user_id)
        await self.session.execute(statement)

    async def requeue_one(
        self,
        job_id: int,
        *,
        stale_before: datetime,
    ) -> RequeuedJob | None:
        """Lock and atomically requeue one stale processing job.

        The row must still be processing and older than ``stale_before``; a
        concurrent heartbeat, progress update, or recovery wins and this returns
        ``None`` without changing anything. On success the staged ``file_id`` is
        detached in the same locked update and returned, so the caller can delete
        that file only after winning the race. Recovery does not consume another
        attempt because the claim that started the interrupted run already
        incremented the counter.
        """
        statement = self._scoped(
            select(FileIngestJobModel)
            .where(
                FileIngestJobModel.id == job_id,
                FileIngestJobModel.status.in_(INGEST_PROCESSING_STATUSES),
                FileIngestJobModel.updated_at < stale_before,
            )
            .with_for_update()
        )
        job = (await self.session.execute(statement)).scalar_one_or_none()
        if job is None:
            return None
        old_file_id = job.file_id
        old_token = job.attempt_token
        job.file_id = None
        job.attempt_token = None
        job.status = INGEST_STATUS_QUEUED
        job.stage = "Requeued after an interrupted worker"
        job.progress_pct = 0
        job.stage_done = None
        job.stage_total = None
        job.stage_unit = None
        job.chunks_total = None
        job.chunks_embedded = None
        job.chunks_contextualized = None
        job.started_at = None
        job.updated_at = utcnow()
        await self.session.flush()
        return RequeuedJob(
            user_id=job.user_id,
            old_file_id=old_file_id,
            attempt_token=old_token,
        )

    async def requeue_stale(
        self,
        *,
        stale_before: datetime,
        max_attempts: int,
    ) -> tuple[int, list[tuple[str, str | None]]]:
        """Recover jobs left mid-flight by a crashed process.

        A job whose last heartbeat is older than ``stale_before`` is returned to
        the queue. When the attempt budget is exhausted it becomes a terminal
        failure instead of being retried forever. Returns the recovered count
        and ``(storage_key, storage_backend)`` pairs for terminal payloads that
        can be removed.
        """
        statement = self._scoped(
            select(FileIngestJobModel)
            .where(
                FileIngestJobModel.status.in_(INGEST_PROCESSING_STATUSES),
                FileIngestJobModel.updated_at < stale_before,
            )
            .with_for_update(skip_locked=True)
        )
        jobs = list((await self.session.execute(statement)).scalars().all())
        now = utcnow()
        terminal_payloads: list[tuple[str, str | None]] = []
        for job in jobs:
            # The claim that started this attempt already incremented the
            # counter. Recovery must not consume a second attempt just because
            # the worker died before it could finish. The interrupted
            # attempt loses its token, so it can no longer write.
            job.updated_at = now
            job.attempt_token = None
            if job.attempts >= max_attempts:
                job.status = INGEST_STATUS_FAILED
                job.stage = "Interrupted too many times"
                job.error_code = "ingest_worker_lost"
                job.error_detail = (
                    "The worker stopped while this job was in progress and the "
                    "attempt limit was reached."
                )
                job.finished_at = now
                job.stage_done = None
                job.stage_total = None
                job.stage_unit = None
                if (
                    job.storage_key is not None
                    and job.file_id is None
                    and job.source_kind != INGEST_SOURCE_REINGEST
                ):
                    terminal_payloads.append((job.storage_key, job.storage_backend))
            else:
                job.status = INGEST_STATUS_QUEUED
                job.stage = "Requeued after an interrupted worker"
                job.progress_pct = 0
                job.stage_done = None
                job.stage_total = None
                job.stage_unit = None
                job.chunks_total = None
                job.chunks_embedded = None
                job.chunks_contextualized = None
                job.started_at = None
        await self.session.flush()
        return len(jobs), terminal_payloads

    @staticmethod
    def is_active(status: str) -> bool:
        return status in INGEST_ACTIVE_STATUSES
