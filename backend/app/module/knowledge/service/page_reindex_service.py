"""Page re-index: re-ingest existing PDF, DOCX, and PPTX files to gain pages.

Chunks written before page numbers existed have ``page_start``/``page_end``
NULL and their file version has ``page_index_version IS NULL``. Pages cannot
be recovered reliably from stored chunk text alone (a scanned PDF's vision
output is not reproducible), so every such file is re-ingested through the
ordinary durable re-ingest job with ``reingest_mode = 'pages'``:

* the worker re-extracts the stored original exactly like a fresh upload
  (vision only when the normal rules ask for it, under the account's chat
  allowance), re-chunks with pages, contextualizes, and re-embeds;
* the new chunks are staged under a new file version, and the old version and
  its chunks stay current (and searchable) until the new version publishes;
* a failure (for example a scanned PDF while vision is unavailable) leaves the
  old version current and the job ``failed`` in the owner's job list, where
  the owner can retry it.

Nothing starts on deploy. ``apsor-archive reindex-pages`` enqueues the jobs;
the worker drains them with every other ingest job. Discovery enumerates owner
ids only through a maintenance session; candidates are listed and jobs written
in each owner's ``user_session``. A file that already had a page re-index job
(any status) is never enqueued again, so running the command twice is safe.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import ROLE_USER, Database
from app.module.knowledge.domain.page_span_domain import PAGED_EXTENSIONS
from app.module.knowledge.model.ingest_job_model import (
    INGEST_SOURCE_REINGEST,
    INGEST_STATUS_QUEUED,
    REINGEST_MODE_PAGES,
    FileIngestJobModel,
)
from app.module.knowledge.protocol.job_notifier_protocol import (
    JobNotifierProtocol,
    NullJobNotifier,
)
from app.module.knowledge.repository.ingest_job_repository import IngestJobRepository

logger = logging.getLogger(__name__)

_BATCH = 50
PAGE_REINDEX_STAGE = "Queued page re-index"


@dataclass(frozen=True)
class PageReindexSummary:
    """Counts only; never paths or content."""

    owners: int
    jobs_enqueued: int


class PageReindexService:
    """Owner-scoped listing and enqueueing of page re-index jobs."""

    def __init__(
        self,
        *,
        user_id: int,
        repository: IngestJobRepository,
        notifier: JobNotifierProtocol | None = None,
    ) -> None:
        self.user_id = user_id
        self.repository = repository
        self.notifier: JobNotifierProtocol = notifier or NullJobNotifier()

    async def candidate_ids(self, *, after_file_id: int, limit: int) -> list[int]:
        files = await self.repository.page_reindex_candidates(
            extensions=PAGED_EXTENSIONS,
            after_file_id=after_file_id,
            limit=limit,
        )
        return [file.id for file in files]

    async def enqueue(self, *, after_file_id: int, limit: int) -> tuple[int, int | None]:
        """Queue up to ``limit`` candidates after ``after_file_id``.

        Returns ``(jobs enqueued, last file id visited)``; the id is ``None``
        when no candidate is left. A path that became busy in the meantime is
        skipped (the active-path index refuses it) and picked up next run.
        """
        files = await self.repository.page_reindex_candidates(
            extensions=PAGED_EXTENSIONS,
            after_file_id=after_file_id,
            limit=limit,
        )
        if not files:
            return 0, None
        # Like every enqueue: no move decides while these jobs are queued.
        await self.repository.lock_tree(exclusive=False)
        enqueued: list[int] = []
        for file in files:
            job = FileIngestJobModel(
                user_id=self.user_id,
                source_kind=INGEST_SOURCE_REINGEST,
                reingest_mode=REINGEST_MODE_PAGES,
                source_file_id=file.id,
                path=file.raw_file_path,
                storage_key=None,
                storage_backend=None,
                mime_type=file.mime_type,
                file_name=file.file_name,
                size_bytes=file.size_bytes,
                occurred_at=file.created_at,
                status=INGEST_STATUS_QUEUED,
                stage=PAGE_REINDEX_STAGE,
                progress_pct=0,
            )
            try:
                async with self.repository.session.begin_nested():
                    await self.repository.add(job)
            except IntegrityError:
                logger.info(
                    "page re-index skipped a busy file user_id=%s file_id=%s",
                    self.user_id,
                    file.id,
                )
                continue
            enqueued.append(job.id)
        for job_id in enqueued:
            try:
                await self.notifier.notify(job_id)
            except Exception as exc:  # database polling remains the fallback
                logger.warning("page re-index wake-up failed (%s)", type(exc).__name__)
        return len(enqueued), files[-1].id


PageReindexServiceFactory = Callable[[AsyncSession, int], Awaitable[PageReindexService]]


class PageReindexer:
    """Enqueue page re-index jobs across accounts, explicitly."""

    def __init__(
        self,
        *,
        database: Database,
        service_factory: PageReindexServiceFactory,
        user_id: int | None = None,
        limit: int | None = None,
    ) -> None:
        self.database = database
        self.service_factory = service_factory
        self.user_id = user_id
        self.limit = limit if limit is None else max(0, limit)

    async def owners(self) -> list[int]:
        """Owner ids with a current page-based file lacking pages (ids only)."""
        async with self.database.maintenance_session() as session:
            rows = await session.execute(
                text(
                    """
                    SELECT DISTINCT user_id
                    FROM file
                    WHERE is_current
                      AND deleted_at IS NULL
                      AND storage_key IS NOT NULL
                      AND page_index_version IS NULL
                      AND extension = ANY(CAST(:extensions AS text[]))
                      AND (CAST(:user_id AS bigint) IS NULL
                           OR user_id = CAST(:user_id AS bigint))
                    ORDER BY user_id
                    """
                ),
                {"user_id": self.user_id, "extensions": list(PAGED_EXTENSIONS)},
            )
            return [int(row[0]) for row in rows.all()]

    def _remaining(self, done: int) -> int | None:
        return None if self.limit is None else max(0, self.limit - done)

    async def count_files(self) -> int:
        """Count the files a full run would enqueue (dry run)."""
        total = 0
        for owner_id in await self.owners():
            after = 0
            while True:
                async with self.database.user_session(owner_id, ROLE_USER) as session:
                    service = await self.service_factory(session, owner_id)
                    ids = await service.candidate_ids(after_file_id=after, limit=_BATCH)
                if not ids:
                    break
                total += len(ids)
                after = ids[-1]
        return total if self.limit is None else min(total, self.limit)

    async def run(self) -> PageReindexSummary:
        owners = await self.owners()
        enqueued = 0
        visited = 0
        for owner_id in owners:
            after = 0
            while True:
                remaining = self._remaining(enqueued)
                if remaining == 0:
                    break
                batch = _BATCH if remaining is None else min(_BATCH, remaining)
                async with self.database.user_session(owner_id, ROLE_USER) as session:
                    service = await self.service_factory(session, owner_id)
                    count, last = await service.enqueue(after_file_id=after, limit=batch)
                if last is None:
                    break
                enqueued += count
                after = last
            visited += 1
            logger.info("page re-index owner done user_id=%s jobs_total=%s", owner_id, enqueued)
            if self._remaining(enqueued) == 0:
                break
        return PageReindexSummary(owners=visited, jobs_enqueued=enqueued)


__all__ = [
    "PAGE_REINDEX_STAGE",
    "PageReindexService",
    "PageReindexServiceFactory",
    "PageReindexSummary",
    "PageReindexer",
]
