"""Root storage cleanup: per-account usage, preview, durable runs, owner notices.

This is a narrow, documented exception to "root is not a data superuser".
Root sees only per-account counts and bytes (never names, paths, or content)
and can permanently remove two kinds of rows:

* ``empty_basket``: paper basket entries moved there at or before the cutoff,
  through the same ``TrashService.purge_entries`` path as the person's own
  Delete forever (every version, chunk, n-gram, thumbnail, share, finished
  job, then the stored bytes after commit).
* ``prune_versions``: historical versions of live files beyond the newest
  ``keep_versions``, replaced at or before the cutoff, through
  ``TrashService.purge_versions`` (the same row and byte path). Current
  versions, basket items, story memories, and every other table are never
  touched.

No RLS policy is widened. Every count and every deletion runs in the affected
owner's own ``user_session`` (the owner's ``app.user_id`` and role), opened by
the service for that account only; the root request session reads only the
account directory (``app_user``, outside RLS) and the root-only run ledger
(``storage_cleanup_run``). The worker claims and updates runs in a root
``system_session``; it never uses the maintenance (RLS-bypassing) session.
Executing requires the root password again; every run is the audit record.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.storage_cleanup_domain import (
    VERSION_BATCH,
    CleanupCounts,
    CleanupOptions,
    CleanupPreviewExpiredError,
    InvalidCleanupOptionsError,
    account_entry,
    batches,
    build_options,
    check_preview_fresh,
    result_entry,
    total_of,
)
from app.module.knowledge.exception.domain_error import (
    InvalidStorageCleanupError,
    StorageCleanupAccountNotFoundError,
    StorageCleanupActiveError,
    StorageCleanupNoticeNotFoundError,
    StorageCleanupPreviewChangedError,
    StorageCleanupPreviewExpiredError,
    StorageCleanupRunNotFoundError,
    TrashEntryBusyError,
    TrashEntryNotFoundError,
)
from app.module.knowledge.model.storage_cleanup_model import (
    CLEANUP_COMPLETED,
    CLEANUP_EMPTY_BASKET,
    CLEANUP_FAILED,
    CLEANUP_MAX_ATTEMPTS,
    CLEANUP_QUEUED,
    CLEANUP_RUNNING,
    StorageCleanupRunModel,
)
from app.module.knowledge.protocol.file_storage_protocol import FileStorageProtocol
from app.module.knowledge.protocol.storage_cleanup_protocol import (
    CleanupAccount,
    StorageCleanupRepositoryFactory,
    StorageCleanupRepositoryProtocol,
    StorageCleanupRunRepositoryFactory,
    StorageCleanupRunRepositoryProtocol,
)
from app.module.knowledge.schema.storage_cleanup_schema import (
    StorageAccountUsageSchema,
    StorageCleanupAccountCountsSchema,
    StorageCleanupAccountResultSchema,
    StorageCleanupNoticeListSchema,
    StorageCleanupNoticeSchema,
    StorageCleanupPreviewRequestSchema,
    StorageCleanupPreviewSchema,
    StorageCleanupRunListSchema,
    StorageCleanupRunRequestSchema,
    StorageCleanupRunSchema,
    StorageUsageSchema,
)
from app.module.knowledge.service.trash_service import TrashService
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

OwnerScope = Callable[[int, str], AbstractAsyncContextManager[AsyncSession]]
SystemScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
PasswordCheck = Callable[[str], Awaitable[None]]
TrashFactory = Callable[[AsyncSession, int], TrashService]

RUN_HISTORY_LIMIT = 50
NOTICE_LIMIT = 10
LEASE = timedelta(minutes=10)
FAIL_INTERNAL = "internal_error"
FAIL_ATTEMPTS = "too_many_attempts"
# Stored objects deleted between two lease renewals.
RENEW_EVERY_OBJECTS = 25


def _role(value: str) -> str:
    return "root" if value == "root" else "user"


async def _account_counts(
    owner_scope: OwnerScope,
    repository: StorageCleanupRepositoryFactory,
    account: CleanupAccount,
    options: CleanupOptions,
) -> CleanupCounts:
    """Count what ``options`` would remove from one account, in its own session."""
    async with owner_scope(account.user_id, _role(account.role)) as session:
        owner = repository(session, account.user_id)
        if options.action == CLEANUP_EMPTY_BASKET:
            return await owner.basket_summary(options.cutoff)
        return await owner.version_summary(options.keep_versions, options.cutoff)


def run_schema(run: StorageCleanupRunModel) -> StorageCleanupRunSchema:
    preview = [StorageCleanupAccountCountsSchema(**row) for row in run.preview]
    target_username = None
    if run.target_user_id is not None:
        target_username = next(
            (row.username for row in preview if row.user_id == run.target_user_id), None
        )
    return StorageCleanupRunSchema(
        id=run.id,
        action=run.action,  # type: ignore[arg-type]
        status=run.status,  # type: ignore[arg-type]
        target_user_id=run.target_user_id,
        target_username=target_username,
        older_than_days=run.older_than_days,
        keep_versions=run.keep_versions,
        as_of=run.as_of,
        cutoff_at=run.cutoff_at,
        requested_by_user_id=run.requested_by_user_id,
        requested_by_username=run.requested_by_username,
        accounts_total=run.accounts_total,
        accounts_done=run.accounts_done,
        items_deleted=run.items_deleted,
        files_deleted=run.files_deleted,
        bytes_deleted=run.bytes_deleted,
        items_skipped=run.items_skipped,
        error_code=run.error_code,
        preview=preview,
        results=[StorageCleanupAccountResultSchema(**row) for row in run.results],
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


class StorageCleanupAdminService:
    """Root's request-path surface: usage, preview, start, and run history."""

    def __init__(
        self,
        *,
        actor_user_id: int,
        actor_username: str,
        runs: StorageCleanupRunRepositoryProtocol,
        owner_scope: OwnerScope,
        owner_repository: StorageCleanupRepositoryFactory,
        verify_password: PasswordCheck,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.actor_user_id = actor_user_id
        self.actor_username = actor_username
        self.runs = runs
        self.owner_scope = owner_scope
        self.owner_repository = owner_repository
        self.verify_password = verify_password
        self.clock = clock

    async def usage(self) -> StorageUsageSchema:
        """Every account's basket and old-version totals; counts only."""
        now = self.clock()
        accounts: list[StorageAccountUsageSchema] = []
        for account in await self.runs.accounts():
            async with self.owner_scope(account.user_id, _role(account.role)) as session:
                owner = self.owner_repository(session, account.user_id)
                basket = await owner.basket_summary(now)
                versions = await owner.version_summary(0, now)
            accounts.append(
                StorageAccountUsageSchema(
                    user_id=account.user_id,
                    username=account.username,
                    display_name=account.display_name,
                    role=_role(account.role),  # type: ignore[arg-type]
                    is_active=account.is_active,
                    basket_entries=basket.items,
                    basket_files=basket.files,
                    basket_bytes=basket.bytes,
                    old_versions=versions.items,
                    old_version_bytes=versions.bytes,
                )
            )
        return StorageUsageSchema(
            accounts=accounts,
            basket_entries=sum(item.basket_entries for item in accounts),
            basket_bytes=sum(item.basket_bytes for item in accounts),
            old_versions=sum(item.old_versions for item in accounts),
            old_version_bytes=sum(item.old_version_bytes for item in accounts),
        )

    def _options(
        self,
        payload: StorageCleanupPreviewRequestSchema | StorageCleanupRunRequestSchema,
        as_of: datetime,
    ) -> CleanupOptions:
        try:
            return build_options(
                action=payload.action,
                user_id=payload.user_id,
                older_than_days=payload.older_than_days,
                keep_versions=payload.keep_versions,
                as_of=as_of,
            )
        except InvalidCleanupOptionsError as exc:
            raise InvalidStorageCleanupError(str(exc)) from exc

    async def _targets(self, options: CleanupOptions) -> list[CleanupAccount]:
        accounts = await self.runs.accounts()
        if options.user_id is None:
            return accounts
        chosen = [account for account in accounts if account.user_id == options.user_id]
        if not chosen:
            raise StorageCleanupAccountNotFoundError(options.user_id)
        return chosen

    async def _preview_rows(self, options: CleanupOptions) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for account in await self._targets(options):
            counts = await _account_counts(
                self.owner_scope, self.owner_repository, account, options
            )
            rows.append(account_entry(account.user_id, account.username, counts))
        return rows

    async def preview(
        self, payload: StorageCleanupPreviewRequestSchema
    ) -> StorageCleanupPreviewSchema:
        now = self.clock()
        as_of = min(payload.as_of or now, now)
        try:
            check_preview_fresh(as_of, now)
        except CleanupPreviewExpiredError as exc:
            raise StorageCleanupPreviewExpiredError() from exc
        options = self._options(payload, as_of)
        rows = await self._preview_rows(options)
        total = total_of(rows)
        return StorageCleanupPreviewSchema(
            action=options.action,
            user_id=options.user_id,
            older_than_days=options.older_than_days,
            keep_versions=options.keep_versions,
            as_of=options.as_of,
            cutoff_at=options.cutoff,
            accounts=[StorageCleanupAccountCountsSchema(**row) for row in rows],
            items=total.items,
            files=total.files,
            bytes=total.bytes,
        )

    async def _account_plan(
        self, account: CleanupAccount, options: CleanupOptions
    ) -> tuple[CleanupCounts, list[int]]:
        """Counts and the exact ids a run will remove from one account."""
        async with self.owner_scope(account.user_id, _role(account.role)) as session:
            owner = self.owner_repository(session, account.user_id)
            if options.action == CLEANUP_EMPTY_BASKET:
                counts = await owner.basket_summary(options.cutoff)
                ids = await owner.basket_entry_ids(options.cutoff)
            else:
                counts = await owner.version_summary(options.keep_versions, options.cutoff)
                ids = await owner.version_ids(options.keep_versions, options.cutoff)
        return counts, ids

    async def start(self, payload: StorageCleanupRunRequestSchema) -> StorageCleanupRunSchema:
        """Queue a previewed cleanup after the root password is confirmed again.

        The run repeats the preview's options and cutoff. The ids to remove are
        fixed now, per account, and the run is refused when they add up to more
        items than the preview the person confirmed (``expected_items``); the
        worker removes only these ids, so a run never removes more than it showed.
        """
        await self.verify_password(payload.password)
        now = self.clock()
        as_of = min(payload.as_of, now)
        try:
            check_preview_fresh(as_of, now)
        except CleanupPreviewExpiredError as exc:
            raise StorageCleanupPreviewExpiredError() from exc
        options = self._options(payload, as_of)
        if await self.runs.active() is not None:
            raise StorageCleanupActiveError()
        rows: list[dict[str, Any]] = []
        targets: dict[str, list[int]] = {}
        for account in await self._targets(options):
            counts, ids = await self._account_plan(account, options)
            rows.append(account_entry(account.user_id, account.username, counts))
            if ids:
                targets[str(account.user_id)] = ids
        if total_of(rows).items > payload.expected_items:
            raise StorageCleanupPreviewChangedError()
        run = await self.runs.add(
            StorageCleanupRunModel(
                requested_by_user_id=self.actor_user_id,
                requested_by_username=self.actor_username,
                action=options.action,
                target_user_id=options.user_id,
                older_than_days=options.older_than_days,
                keep_versions=options.keep_versions,
                as_of=options.as_of,
                cutoff_at=options.cutoff,
                status=CLEANUP_QUEUED,
                preview=rows,
                results=[],
                targets=targets,
                accounts_total=sum(1 for row in rows if row["items"] > 0),
                accounts_done=0,
                items_deleted=0,
                files_deleted=0,
                bytes_deleted=0,
                items_skipped=0,
                attempts=0,
                created_at=now,
                updated_at=now,
            )
        )
        if run is None:
            raise StorageCleanupActiveError()
        logger.info(
            "storage cleanup queued run_id=%s action=%s accounts=%s",
            run.id,
            run.action,
            run.accounts_total,
        )
        return run_schema(run)

    async def list_runs(self) -> StorageCleanupRunListSchema:
        return StorageCleanupRunListSchema(
            runs=[run_schema(run) for run in await self.runs.list_recent(RUN_HISTORY_LIMIT)]
        )

    async def get_run(self, run_id: int) -> StorageCleanupRunSchema:
        run = await self.runs.get(run_id)
        if run is None:
            raise StorageCleanupRunNotFoundError(run_id)
        return run_schema(run)


class StorageCleanupNoticeService:
    """The signed-in owner's notices about administrator cleanups."""

    def __init__(
        self,
        *,
        repository: StorageCleanupRepositoryProtocol,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.repository = repository
        self.clock = clock

    async def list_notices(self) -> StorageCleanupNoticeListSchema:
        notices = await self.repository.list_notices(NOTICE_LIMIT)
        return StorageCleanupNoticeListSchema(
            notices=[
                StorageCleanupNoticeSchema(
                    id=notice.id,
                    action=notice.action,  # type: ignore[arg-type]
                    items=notice.items,
                    files=notice.files,
                    bytes=notice.bytes,
                    created_at=notice.created_at,
                )
                for notice in notices
            ]
        )

    async def dismiss(self, notice_id: int) -> None:
        if not await self.repository.dismiss_notice(notice_id, self.clock()):
            raise StorageCleanupNoticeNotFoundError(notice_id)


class _LeaseLostError(Exception):
    """This worker no longer owns the run (its lease expired and it was reclaimed)."""


@dataclass
class _RunSnapshot:
    run_id: int
    attempt: int
    options: CleanupOptions
    preview: list[dict[str, Any]]
    results: list[dict[str, Any]]
    targets: dict[str, list[int]]


@dataclass
class _Progress:
    """One account's running totals inside a run."""

    counts: CleanupCounts
    skipped: int
    cursor: int


class StorageCleanupWorker:
    """Claim queued cleanup runs and carry them out account by account.

    Fencing: ``claim`` returns the attempt number, and every progress write
    checks that the run is still running under that attempt, so a worker whose
    lease lapsed stops instead of writing over a newer worker. The lease is
    renewed with every progress write and while stored bytes are deleted.

    Resume: what each account lost is accumulated in the owner's notice in the
    same transaction as the purge, so a resumed run starts from the notice's
    totals (never from zero) and from the per-account cursor in ``results``.
    A run that lost its worker ``CLEANUP_MAX_ATTEMPTS`` times is failed.
    """

    def __init__(
        self,
        *,
        system_scope: SystemScope,
        owner_scope: OwnerScope,
        runs: StorageCleanupRunRepositoryFactory,
        owner_repository: StorageCleanupRepositoryFactory,
        trash: TrashFactory,
        storage: FileStorageProtocol,
        poll_seconds: float = 5.0,
        lease: timedelta = LEASE,
        max_attempts: int = CLEANUP_MAX_ATTEMPTS,
    ) -> None:
        self.system_scope = system_scope
        self.owner_scope = owner_scope
        self.runs = runs
        self.owner_repository = owner_repository
        self.trash = trash
        self.storage = storage
        self.poll_seconds = max(0.1, poll_seconds)
        self.lease = lease
        self.max_attempts = max(1, max_attempts)

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("storage cleanup worker started")
        while stop_event is None or not stop_event.is_set():
            processed = False
            try:
                processed = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("storage cleanup cycle failed")
            if processed:
                await asyncio.sleep(0)
                continue
            if stop_event is None:
                await asyncio.sleep(self.poll_seconds)
                continue
            with suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)

    async def drain(self, max_runs: int = 10) -> int:
        """Run queued cleanups until none is left (tests and ``--once``)."""
        ran = 0
        for _ in range(max(1, max_runs)):
            if not await self.run_once():
                break
            ran += 1
        return ran

    async def run_once(self) -> bool:
        now = utcnow()
        async with self.system_scope() as session:
            runs = self.runs(session)
            await runs.recover_stale(now, max_attempts=self.max_attempts, error_code=FAIL_ATTEMPTS)
            claimed = await runs.claim(now, self.lease)
        if claimed is None:
            return False
        run_id, attempt = claimed
        try:
            await self.process(run_id, attempt)
        except asyncio.CancelledError:
            raise
        except _LeaseLostError:
            logger.warning("storage cleanup lease lost run_id=%s attempt=%s", run_id, attempt)
        except Exception:
            logger.exception("storage cleanup failed run_id=%s", run_id)
            await self._finish(run_id, attempt, CLEANUP_FAILED, FAIL_INTERNAL)
        return True

    async def _snapshot(
        self, run_id: int, attempt: int
    ) -> tuple[_RunSnapshot, dict[int, CleanupAccount]] | None:
        async with self.system_scope() as session:
            runs = self.runs(session)
            run = await runs.get(run_id)
            if run is None or run.status != CLEANUP_RUNNING or run.attempts != attempt:
                return None
            accounts = {account.user_id: account for account in await runs.accounts()}
            snapshot = _RunSnapshot(
                run_id=run.id,
                attempt=attempt,
                options=CleanupOptions(
                    action=run.action,  # type: ignore[arg-type]
                    user_id=run.target_user_id,
                    older_than_days=run.older_than_days,
                    keep_versions=run.keep_versions,
                    as_of=run.as_of,
                ),
                preview=list(run.preview),
                results=list(run.results),
                targets={str(key): list(value) for key, value in dict(run.targets).items()},
            )
        return snapshot, accounts

    async def process(self, run_id: int, attempt: int) -> None:
        loaded = await self._snapshot(run_id, attempt)
        if loaded is None:
            return
        snapshot, accounts = loaded
        done = {int(row["user_id"]) for row in snapshot.results if row.get("done")}
        for row in snapshot.preview:
            user_id = int(row["user_id"])
            if int(row.get("items", 0)) == 0 or user_id in done:
                continue
            account = accounts.get(user_id)
            if account is None:
                continue
            await self._clean_account(snapshot, account)
        await self._finish(run_id, attempt, CLEANUP_COMPLETED, None)

    async def _resume_point(self, snapshot: _RunSnapshot, account: CleanupAccount) -> _Progress:
        """Where an account stands: the notice's totals and the stored cursor."""
        previous = next(
            (row for row in snapshot.results if int(row["user_id"]) == account.user_id), None
        )
        async with self.owner_scope(account.user_id, _role(account.role)) as session:
            owner = self.owner_repository(session, account.user_id)
            counts = await owner.removed_by_run(snapshot.run_id)
        return _Progress(
            counts=counts,
            skipped=int(previous.get("skipped", 0)) if previous else 0,
            cursor=int(previous.get("cursor", 0)) if previous else 0,
        )

    async def _clean_account(self, snapshot: _RunSnapshot, account: CleanupAccount) -> None:
        options = snapshot.options
        ids = snapshot.targets.get(str(account.user_id), [])
        progress = await self._resume_point(snapshot, account)
        size = 1 if options.action == CLEANUP_EMPTY_BASKET else VERSION_BATCH
        position = progress.cursor
        for batch in batches(ids[position:], size):
            removed, skipped = await self._purge(snapshot, account, batch)
            position += len(batch)
            progress = _Progress(
                counts=progress.counts + removed,
                skipped=progress.skipped + skipped,
                cursor=position,
            )
            await self._record(snapshot, account, progress, done=False)
        await self._record(snapshot, account, progress, done=True)
        logger.info(
            "storage cleanup account done run_id=%s user_id=%s items=%s skipped=%s",
            snapshot.run_id,
            account.user_id,
            progress.counts.items,
            progress.skipped,
        )

    async def _purge(
        self,
        snapshot: _RunSnapshot,
        account: CleanupAccount,
        ids: list[int],
    ) -> tuple[CleanupCounts, int]:
        """Remove one batch in the owner's session, then its bytes after commit.

        The owner's notice (and, for versions, the tombstones) are written in
        the same transaction as the rows are removed. Returns what was removed
        and how many ids were skipped (busy, or no longer eligible).
        """
        options = snapshot.options
        now = utcnow()
        try:
            async with self.owner_scope(account.user_id, _role(account.role)) as session:
                trash = self.trash(session, account.user_id)
                owner = self.owner_repository(session, account.user_id)
                if options.action == CLEANUP_EMPTY_BASKET:
                    plan = await trash.purge_entries(ids)
                    removed = CleanupCounts(
                        items=plan.deleted_entries,
                        files=plan.deleted_files,
                        bytes=plan.deleted_bytes,
                    )
                    skipped = 0
                else:
                    plan = await trash.purge_versions(ids)
                    removed = CleanupCounts(
                        items=plan.deleted_files,
                        files=plan.deleted_files,
                        bytes=plan.deleted_bytes,
                    )
                    skipped = plan.skipped_files
                    await owner.add_tombstones(
                        run_id=snapshot.run_id, file_ids=plan.purged_file_ids, now=now
                    )
                await owner.record_removed(
                    run_id=snapshot.run_id, action=options.action, counts=removed, now=now
                )
        except TrashEntryBusyError:
            return CleanupCounts(), len(ids)
        except TrashEntryNotFoundError:
            # Restored, or already removed by an earlier attempt: nothing to do.
            return CleanupCounts(), 0
        await self._delete_objects(snapshot, plan.objects)
        return removed, skipped

    async def _delete_objects(
        self, snapshot: _RunSnapshot, objects: Sequence[tuple[str, str | None]]
    ) -> None:
        for position, (key, backend) in enumerate(objects, start=1):
            try:
                await self.storage.delete(key, backend=backend)
            except Exception:
                logger.warning("Could not delete a stored object from %s", backend)
            if position % RENEW_EVERY_OBJECTS == 0:
                await self._renew(snapshot)

    async def _fenced(
        self, session: AsyncSession, snapshot: _RunSnapshot
    ) -> StorageCleanupRunModel:
        run = await self.runs(session).get(snapshot.run_id, for_update=True)
        if run is None or run.status != CLEANUP_RUNNING or run.attempts != snapshot.attempt:
            raise _LeaseLostError()
        return run

    async def _renew(self, snapshot: _RunSnapshot) -> None:
        now = utcnow()
        async with self.system_scope() as session:
            run = await self._fenced(session, snapshot)
            run.lease_until = now + self.lease
            run.updated_at = now

    async def _record(
        self,
        snapshot: _RunSnapshot,
        account: CleanupAccount,
        progress: _Progress,
        *,
        done: bool,
    ) -> None:
        entry = {
            **result_entry(
                account.user_id,
                account.username,
                progress.counts,
                skipped=progress.skipped,
                done=done,
            ),
            "cursor": progress.cursor,
        }
        results = [
            row for row in snapshot.results if int(row["user_id"]) != account.user_id
        ] + [entry]
        now = utcnow()
        async with self.system_scope() as session:
            run = await self._fenced(session, snapshot)
            total = total_of(results)
            run.results = cast(list[dict[str, Any]], list(results))
            run.accounts_done = sum(1 for row in results if row.get("done"))
            run.items_deleted = total.items
            run.files_deleted = total.files
            run.bytes_deleted = total.bytes
            run.items_skipped = sum(int(row.get("skipped", 0)) for row in results)
            run.lease_until = now + self.lease
            run.updated_at = now
        snapshot.results = results

    async def _finish(self, run_id: int, attempt: int, status: str, error: str | None) -> None:
        try:
            async with self.system_scope() as session:
                run = await self.runs(session).get(run_id, for_update=True)
                if run is None or run.status != CLEANUP_RUNNING or run.attempts != attempt:
                    logger.warning("storage cleanup finish skipped, lease lost run_id=%s", run_id)
                    return
                now = utcnow()
                run.status = status
                run.error_code = error
                run.lease_until = None
                run.finished_at = now
                run.updated_at = now
        except Exception:
            logger.exception("could not record the storage cleanup outcome run_id=%s", run_id)


__all__ = [
    "StorageCleanupAdminService",
    "StorageCleanupNoticeService",
    "StorageCleanupWorker",
    "run_schema",
]
