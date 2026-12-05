"""SQL for root storage cleanup.

``StorageCleanupRepository`` is bound to one owner and runs inside that
owner's ``user_session``: every statement repeats ``user_id = :user_id`` and
RLS (``file_owner``, ``trash_entry_owner``, ``storage_cleanup_notice_owner``)
is the defense-in-depth layer. It returns counts and ids, never names.

``StorageCleanupRunRepository`` reads and writes the root-only run ledger and
lists account identities from ``app_user`` (an auth table outside RLS). It
needs a transaction carrying ``app.user_role = 'root'``: the root request
session or ``system_session``.
"""

from datetime import datetime, timedelta

from sqlalchemy import bindparam, case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.storage_cleanup_domain import CleanupCounts
from app.module.knowledge.model.ingest_job_model import INGEST_ACTIVE_STATUSES
from app.module.knowledge.model.storage_cleanup_model import (
    CLEANUP_ACTIVE_STATUSES,
    CLEANUP_FAILED,
    CLEANUP_QUEUED,
    CLEANUP_RUNNING,
    StorageCleanupNoticeModel,
    StorageCleanupRunModel,
    StorageCleanupTombstoneModel,
)
from app.module.knowledge.protocol.storage_cleanup_protocol import CleanupAccount

_ACTIVE_JOBS = tuple(INGEST_ACTIVE_STATUSES)

# The same rule as ``TrashRepository.version_chain_ids`` (the paper basket's
# permanent delete): the entries' files and the older versions only they reach.
# An older version that is also the history of a live current file or of a
# basket entry outside this cleanup is kept, with everything older than it.
_BASKET = text(
    """
    WITH RECURSIVE entries AS (
        SELECT id FROM trash_entry
        WHERE user_id = :user_id AND deleted_at <= :cutoff
    ),
    seeds AS (
        SELECT f.id FROM file f
        WHERE f.user_id = :user_id
          AND f.trash_entry_id IN (SELECT id FROM entries)
    ),
    chain AS (
        SELECT f.id, f.supersedes_file_id
        FROM file f
        WHERE f.user_id = :user_id AND f.id IN (SELECT id FROM seeds)
        UNION
        SELECT o.id, o.supersedes_file_id
        FROM file o
        JOIN chain c ON o.id = c.supersedes_file_id AND o.user_id = :user_id
    ),
    kept AS (
        SELECT f.id, f.supersedes_file_id
        FROM file f
        WHERE f.user_id = :user_id
          AND f.id NOT IN (SELECT id FROM seeds)
          AND ((f.is_current AND f.deleted_at IS NULL) OR f.trash_entry_id IS NOT NULL)
        UNION
        SELECT o.id, o.supersedes_file_id
        FROM file o
        JOIN kept k ON o.id = k.supersedes_file_id AND o.user_id = :user_id
    ),
    purged AS (
        SELECT f.id, f.size_bytes
        FROM file f
        WHERE f.user_id = :user_id
          AND f.id IN (SELECT id FROM chain)
          AND (f.id IN (SELECT id FROM seeds) OR f.id NOT IN (SELECT id FROM kept))
    )
    SELECT (SELECT count(*) FROM entries) AS items,
           (SELECT count(*) FROM purged) AS files,
           (SELECT coalesce(sum(size_bytes), 0) FROM purged) AS bytes
    """
)

_BASKET_IDS = text(
    """
    SELECT id FROM trash_entry
    WHERE user_id = :user_id AND deleted_at <= :cutoff
    ORDER BY id
    """
)

# Walk back from every live current version through the versions it replaced.
# ``depth`` 1 is the newest historical version; ``replaced_at`` is when the
# next newer version was created. Rows in the paper basket, deleted rows, and
# the chains behind a deleted file are never reached. When histories branch, a
# version goes only if every path to it qualifies (smallest depth, latest
# replacement). A version that is also the history of a paper basket file is
# kept so a restore brings its history back, and a version an active
# ingestion job reads or writes is left alone.
_VERSIONS = text(
    """
    WITH RECURSIVE walk AS (
        SELECT f.id, f.supersedes_file_id, f.created_at,
               0 AS depth, NULL::timestamptz AS replaced_at
        FROM file f
        WHERE f.user_id = :user_id AND f.is_current AND f.deleted_at IS NULL
        UNION ALL
        SELECT o.id, o.supersedes_file_id, o.created_at,
               w.depth + 1, w.created_at
        FROM walk w
        JOIN file o ON o.id = w.supersedes_file_id AND o.user_id = :user_id
        WHERE NOT o.is_current
          AND o.deleted_at IS NULL
          AND o.trash_entry_id IS NULL
          AND w.depth < 100000
    ),
    basket_history AS (
        SELECT f.id, f.supersedes_file_id
        FROM file f
        WHERE f.user_id = :user_id AND f.trash_entry_id IS NOT NULL
        UNION
        SELECT o.id, o.supersedes_file_id
        FROM file o
        JOIN basket_history b ON o.id = b.supersedes_file_id AND o.user_id = :user_id
    ),
    candidates AS (
        SELECT w.id
        FROM walk w
        WHERE w.depth > 0
        GROUP BY w.id
        HAVING min(w.depth) > :keep AND max(w.replaced_at) <= :cutoff
    )
    SELECT f.id, f.size_bytes
    FROM candidates c
    JOIN file f ON f.id = c.id AND f.user_id = :user_id
    WHERE f.id NOT IN (SELECT id FROM basket_history)
      AND NOT EXISTS (
          SELECT 1 FROM file_ingest_job j
          WHERE j.user_id = :user_id
            AND j.status IN :active
            AND (j.file_id = f.id OR j.source_file_id = f.id)
      )
    ORDER BY f.id
    """
).bindparams(bindparam("active", expanding=True))


class StorageCleanupRepository:
    """One owner's cleanup candidates and notices (counts and ids only)."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def basket_summary(self, cutoff: datetime) -> CleanupCounts:
        row = (
            await self.session.execute(_BASKET, {"user_id": self.user_id, "cutoff": cutoff})
        ).one()
        return CleanupCounts(items=int(row.items), files=int(row.files), bytes=int(row.bytes))

    async def basket_entry_ids(self, cutoff: datetime) -> list[int]:
        rows = await self.session.execute(_BASKET_IDS, {"user_id": self.user_id, "cutoff": cutoff})
        return [int(value) for value in rows.scalars().all()]

    async def _versions(self, keep: int, cutoff: datetime) -> list[tuple[int, int]]:
        rows = await self.session.execute(
            _VERSIONS,
            {
                "user_id": self.user_id,
                "keep": keep,
                "cutoff": cutoff,
                "active": list(_ACTIVE_JOBS),
            },
        )
        return [(int(row.id), int(row.size_bytes)) for row in rows.all()]

    async def version_summary(self, keep: int, cutoff: datetime) -> CleanupCounts:
        rows = await self._versions(keep, cutoff)
        return CleanupCounts(
            items=len(rows),
            files=len(rows),
            bytes=sum(size for _, size in rows),
        )

    async def version_ids(self, keep: int, cutoff: datetime) -> list[int]:
        return [file_id for file_id, _ in await self._versions(keep, cutoff)]

    async def record_removed(
        self,
        *,
        run_id: int,
        action: str,
        counts: CleanupCounts,
        now: datetime,
    ) -> None:
        """Add one purge batch to this run's notice for the owner (one row per run).

        Called in the same transaction as the purge, so the owner is told about
        everything that was removed even if the worker stops right after.
        """
        if counts.empty:
            return
        statement = insert(StorageCleanupNoticeModel).values(
            user_id=self.user_id,
            run_id=run_id,
            action=action,
            items=counts.items,
            files=counts.files,
            bytes=counts.bytes,
            created_at=now,
        )
        excluded = statement.excluded
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    StorageCleanupNoticeModel.run_id,
                    StorageCleanupNoticeModel.user_id,
                ],
                index_where=StorageCleanupNoticeModel.run_id.is_not(None),
                set_={
                    "items": StorageCleanupNoticeModel.items + excluded["items"],
                    "files": StorageCleanupNoticeModel.files + excluded["files"],
                    "bytes": StorageCleanupNoticeModel.bytes + excluded["bytes"],
                    "created_at": excluded.created_at,
                    "dismissed_at": None,
                },
            )
        )

    async def removed_by_run(self, run_id: int) -> CleanupCounts:
        """What this run has already removed here (the notice is the ledger)."""
        statement = select(
            StorageCleanupNoticeModel.items,
            StorageCleanupNoticeModel.files,
            StorageCleanupNoticeModel.bytes,
        ).where(
            StorageCleanupNoticeModel.user_id == self.user_id,
            StorageCleanupNoticeModel.run_id == run_id,
        )
        row = (await self.session.execute(statement)).one_or_none()
        if row is None:
            return CleanupCounts()
        return CleanupCounts(items=int(row.items), files=int(row.files), bytes=int(row.bytes))

    async def add_tombstones(self, *, run_id: int, file_ids: list[int], now: datetime) -> None:
        if not file_ids:
            return
        statement = insert(StorageCleanupTombstoneModel).values(
            [
                {"user_id": self.user_id, "file_id": file_id, "run_id": run_id, "created_at": now}
                for file_id in file_ids
            ]
        )
        await self.session.execute(statement.on_conflict_do_nothing())

    async def list_notices(self, limit: int) -> list[StorageCleanupNoticeModel]:
        statement = (
            select(StorageCleanupNoticeModel)
            .where(
                StorageCleanupNoticeModel.user_id == self.user_id,
                StorageCleanupNoticeModel.dismissed_at.is_(None),
            )
            .order_by(StorageCleanupNoticeModel.id.desc())
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def dismiss_notice(self, notice_id: int, now: datetime) -> bool:
        result = await self.session.execute(
            update(StorageCleanupNoticeModel)
            .where(
                StorageCleanupNoticeModel.user_id == self.user_id,
                StorageCleanupNoticeModel.id == notice_id,
                StorageCleanupNoticeModel.dismissed_at.is_(None),
            )
            .values(dismissed_at=now)
        )
        return bool(getattr(result, "rowcount", 0))


class StorageCleanupRunRepository:
    """The root-only run ledger and the account directory it needs."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def accounts(self) -> list[CleanupAccount]:
        rows = await self.session.execute(
            text("SELECT id, username, display_name, role, is_active FROM app_user ORDER BY id")
        )
        return [
            CleanupAccount(
                user_id=int(row.id),
                username=str(row.username),
                display_name=str(row.display_name or row.username),
                role=str(row.role or "user"),
                is_active=bool(row.is_active),
            )
            for row in rows.all()
        ]

    async def add(self, run: StorageCleanupRunModel) -> StorageCleanupRunModel | None:
        """Insert a queued run; ``None`` when another run is still active."""
        try:
            async with self.session.begin_nested():
                self.session.add(run)
                await self.session.flush()
        except IntegrityError:
            return None
        return run

    async def get(self, run_id: int, *, for_update: bool = False) -> StorageCleanupRunModel | None:
        statement = select(StorageCleanupRunModel).where(StorageCleanupRunModel.id == run_id)
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_recent(self, limit: int) -> list[StorageCleanupRunModel]:
        statement = (
            select(StorageCleanupRunModel).order_by(StorageCleanupRunModel.id.desc()).limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def active(self) -> StorageCleanupRunModel | None:
        statement = select(StorageCleanupRunModel).where(
            StorageCleanupRunModel.status.in_(CLEANUP_ACTIVE_STATUSES)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def recover_stale(self, now: datetime, *, max_attempts: int, error_code: str) -> int:
        """Requeue a running run whose lease expired (the worker stopped).

        A run that already used ``max_attempts`` claims is failed instead, so a
        run that keeps killing its worker cannot block every later run.
        """
        exhausted = StorageCleanupRunModel.attempts >= max_attempts
        result = await self.session.execute(
            update(StorageCleanupRunModel)
            .where(
                StorageCleanupRunModel.status == CLEANUP_RUNNING,
                StorageCleanupRunModel.lease_until < now,
            )
            .values(
                status=case((exhausted, CLEANUP_FAILED), else_=CLEANUP_QUEUED),
                error_code=case((exhausted, error_code), else_=None),
                finished_at=case((exhausted, now), else_=None),
                lease_until=None,
                updated_at=now,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def claim(self, now: datetime, lease: timedelta) -> tuple[int, int] | None:
        """Lease the oldest queued run; return its id and this claim's attempt number.

        The attempt number is the fencing token: a worker writes progress only
        while the run is still running under the same attempt.
        """
        candidate = (
            select(StorageCleanupRunModel.id)
            .where(StorageCleanupRunModel.status == CLEANUP_QUEUED)
            .order_by(StorageCleanupRunModel.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        run_id = (await self.session.execute(candidate)).scalar_one_or_none()
        if run_id is None:
            return None
        attempt = (
            await self.session.execute(
                update(StorageCleanupRunModel)
                .where(StorageCleanupRunModel.id == run_id)
                .values(
                    status=CLEANUP_RUNNING,
                    lease_until=now + lease,
                    attempts=StorageCleanupRunModel.attempts + 1,
                    started_at=func.coalesce(StorageCleanupRunModel.started_at, now),
                    updated_at=now,
                )
                .returning(StorageCleanupRunModel.attempts)
            )
        ).scalar_one()
        return int(run_id), int(attempt)


__all__ = ["StorageCleanupRepository", "StorageCleanupRunRepository"]
