"""SQL for URL downloads: the owner's rows and the worker's claims.

``UrlDownloadRepository`` runs in the owner's RLS session and repeats the
owner predicate in SQL. ``UrlDownloadQueueRepository`` runs only in the
worker's maintenance session; it claims, recovers, and enumerates rows across
owners and returns ids only (``id``, ``user_id``, the attempt token), never a
URL, name, or path. Every write of a running attempt is fenced by the attempt
token, so a worker whose lease was recovered can no longer change the row.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.model.ingest_job_model import FileIngestJobModel
from app.module.knowledge.model.url_download_model import (
    URL_DOWNLOAD_STATUS_CANCELED,
    URL_DOWNLOAD_STATUS_DOWNLOADING,
    URL_DOWNLOAD_STATUS_FAILED,
    URL_DOWNLOAD_STATUS_INGESTING,
    URL_DOWNLOAD_STATUS_QUEUED,
    URL_DOWNLOAD_TERMINAL_STATUSES,
    UrlDownloadModel,
)
from app.module.knowledge.protocol.url_download_protocol import (
    ClaimedDownload,
    IngestOutcome,
    IngestProgress,
)

# The stable code of a download whose worker vanished too often.
INTERRUPTED_CODE = "url_download_failed"
INTERRUPTED_DETAIL = (
    "The download was interrupted several times (the worker stopped), so it was given up."
)


class UrlDownloadRepository:
    """One owner's downloads, inside that owner's RLS session."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def add(self, download: UrlDownloadModel) -> UrlDownloadModel:
        self.session.add(download)
        await self.session.flush()
        return download

    async def get(self, download_id: int, *, for_update: bool = False) -> UrlDownloadModel | None:
        statement = select(UrlDownloadModel).where(
            UrlDownloadModel.id == download_id,
            UrlDownloadModel.user_id == self.user_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_recent(
        self, *, conversation_id: int | None, limit: int
    ) -> list[UrlDownloadModel]:
        statement = select(UrlDownloadModel).where(UrlDownloadModel.user_id == self.user_id)
        if conversation_id is not None:
            statement = statement.where(UrlDownloadModel.conversation_id == conversation_id)
        statement = statement.order_by(
            UrlDownloadModel.created_at.desc(), UrlDownloadModel.id.desc()
        ).limit(limit)
        return list((await self.session.execute(statement)).scalars().all())

    async def unfinished_for_run(self, origin_run_id: int) -> list[UrlDownloadModel]:
        """The run's downloads that want a wake-up and have not reached a terminal state."""
        statement = (
            select(UrlDownloadModel)
            .where(
                UrlDownloadModel.user_id == self.user_id,
                UrlDownloadModel.origin_run_id == origin_run_id,
                UrlDownloadModel.wake_agent.is_(True),
                UrlDownloadModel.status.not_in(URL_DOWNLOAD_TERMINAL_STATUSES),
            )
            .order_by(UrlDownloadModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def owned_attempt(self, download_id: int, token: str) -> UrlDownloadModel | None:
        """The row, locked, while this attempt still holds it."""
        statement = (
            select(UrlDownloadModel)
            .where(
                UrlDownloadModel.id == download_id,
                UrlDownloadModel.user_id == self.user_id,
                UrlDownloadModel.status == URL_DOWNLOAD_STATUS_DOWNLOADING,
                UrlDownloadModel.attempt_token == token,
            )
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def record_progress(
        self,
        download_id: int,
        token: str,
        *,
        bytes_done: int,
        bytes_per_second: int | None,
        lease_until: datetime,
        now: datetime,
    ) -> UrlDownloadModel | None:
        """Write progress and renew the lease; ``None`` when the attempt lost the row."""
        statement = (
            update(UrlDownloadModel)
            .where(
                UrlDownloadModel.id == download_id,
                UrlDownloadModel.user_id == self.user_id,
                UrlDownloadModel.status == URL_DOWNLOAD_STATUS_DOWNLOADING,
                UrlDownloadModel.attempt_token == token,
            )
            .values(
                bytes_done=bytes_done,
                bytes_per_second=bytes_per_second,
                lease_expires_at=lease_until,
                updated_at=now,
            )
            .returning(UrlDownloadModel)
            .execution_options(synchronize_session=False)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def ingesting(self) -> list[UrlDownloadModel]:
        statement = (
            select(UrlDownloadModel)
            .where(
                UrlDownloadModel.user_id == self.user_id,
                UrlDownloadModel.status == URL_DOWNLOAD_STATUS_INGESTING,
            )
            .with_for_update(skip_locked=True)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def ingest_outcome(self, job_id: int) -> IngestOutcome | None:
        """The state of the ingest job a download was handed to."""
        statement = select(
            FileIngestJobModel.status,
            FileIngestJobModel.file_id,
            FileIngestJobModel.target_file_id,
            FileIngestJobModel.path,
            FileIngestJobModel.error_code,
            FileIngestJobModel.error_detail,
        ).where(
            FileIngestJobModel.id == job_id,
            FileIngestJobModel.user_id == self.user_id,
        )
        row = (await self.session.execute(statement)).first()
        if row is None:
            return None
        return IngestOutcome(
            status=row.status,
            file_id=row.file_id if row.file_id is not None else row.target_file_id,
            path=row.path,
            error_code=row.error_code,
            error_detail=row.error_detail,
        )

    async def ingest_progress(self, job_ids: Sequence[int]) -> dict[int, IngestProgress]:
        """Durable progress counters of the owner's ingest jobs, by job id."""
        if not job_ids:
            return {}
        statement = select(
            FileIngestJobModel.id,
            FileIngestJobModel.status,
            FileIngestJobModel.chunks_total,
            FileIngestJobModel.chunks_contextualized,
            FileIngestJobModel.chunks_embedded,
        ).where(
            FileIngestJobModel.id.in_(job_ids),
            FileIngestJobModel.user_id == self.user_id,
        )
        return {
            row.id: IngestProgress(
                job_id=row.id,
                status=row.status,
                chunks_total=row.chunks_total,
                chunks_contextualized=row.chunks_contextualized,
                chunks_embedded=row.chunks_embedded,
            )
            for row in (await self.session.execute(statement)).all()
        }


class UrlDownloadQueueRepository:
    """Cross-owner claims and recovery; maintenance session only, ids only."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def claim(self, now: datetime, lease: timedelta) -> ClaimedDownload | None:
        """Lease the oldest queued download (``FOR UPDATE SKIP LOCKED``)."""
        candidate = (
            select(UrlDownloadModel.id)
            .where(
                UrlDownloadModel.status == URL_DOWNLOAD_STATUS_QUEUED,
                UrlDownloadModel.cancel_requested.is_(False),
            )
            .order_by(UrlDownloadModel.created_at, UrlDownloadModel.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        token = str(uuid4())
        statement = (
            update(UrlDownloadModel)
            .where(UrlDownloadModel.id == candidate)
            .values(
                status=URL_DOWNLOAD_STATUS_DOWNLOADING,
                attempts=UrlDownloadModel.attempts + 1,
                attempt_token=token,
                lease_expires_at=now + lease,
                started_at=func.coalesce(UrlDownloadModel.started_at, now),
                updated_at=now,
            )
            .returning(UrlDownloadModel.id, UrlDownloadModel.user_id, UrlDownloadModel.attempts)
            .execution_options(synchronize_session=False)
        )
        row = (await self.session.execute(statement)).first()
        if row is None:
            return None
        return ClaimedDownload(
            download_id=int(row.id),
            user_id=int(row.user_id),
            token=token,
            attempt=int(row.attempts),
        )

    async def recover_stale(
        self, now: datetime, *, max_attempts: int
    ) -> list[tuple[int, int, str]]:
        """Settle downloads whose worker's lease ran out.

        A canceled one becomes ``canceled``; one that ran out of attempts
        becomes ``failed``; any other goes back to ``queued``. Returns
        ``(id, user_id, new status)`` so the caller can drop a partial object
        in the owner's session.
        """
        stale = and_(
            UrlDownloadModel.status == URL_DOWNLOAD_STATUS_DOWNLOADING,
            UrlDownloadModel.lease_expires_at < now,
        )
        rows = (
            await self.session.execute(
                select(
                    UrlDownloadModel.id,
                    UrlDownloadModel.user_id,
                    UrlDownloadModel.attempts,
                    UrlDownloadModel.cancel_requested,
                )
                .where(stale)
                .with_for_update(skip_locked=True)
            )
        ).all()
        settled: list[tuple[int, int, str]] = []
        for row in rows:
            if row.cancel_requested:
                status = URL_DOWNLOAD_STATUS_CANCELED
                values: dict[str, object] = {
                    "error_code": "url_download_canceled",
                    "error_detail": "The download was canceled; nothing was saved.",
                    "finished_at": now,
                }
            elif row.attempts >= max_attempts:
                status = URL_DOWNLOAD_STATUS_FAILED
                values = {
                    "error_code": INTERRUPTED_CODE,
                    "error_detail": INTERRUPTED_DETAIL,
                    "finished_at": now,
                }
            else:
                status = URL_DOWNLOAD_STATUS_QUEUED
                values = {"bytes_done": 0, "bytes_per_second": None}
            await self.session.execute(
                update(UrlDownloadModel)
                .where(UrlDownloadModel.id == row.id, stale)
                .values(
                    status=status,
                    attempt_token=None,
                    lease_expires_at=None,
                    updated_at=now,
                    **values,
                )
                .execution_options(synchronize_session=False)
            )
            settled.append((int(row.id), int(row.user_id), status))
        return settled

    async def ingesting_owners(self, limit: int) -> list[int]:
        """Owners with a download waiting for its ingest job (ids only)."""
        statement = (
            select(UrlDownloadModel.user_id)
            .where(UrlDownloadModel.status == URL_DOWNLOAD_STATUS_INGESTING)
            .group_by(UrlDownloadModel.user_id)
            .order_by(UrlDownloadModel.user_id)
            .limit(limit)
        )
        return [int(value) for value in (await self.session.execute(statement)).scalars().all()]


__all__ = [
    "INTERRUPTED_CODE",
    "UrlDownloadQueueRepository",
    "UrlDownloadRepository",
]
