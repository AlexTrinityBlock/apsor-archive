"""URL downloads: queue one, watch it, cancel it, and the worker that runs it.

The agent's ``download_url`` tool never waits for the network. It validates
the URL text, inserts a ``url_download`` row (``queued``), and returns. The
dedicated worker (``UrlDownloadWorker``) holds the connection:

1. it claims a queued row in a maintenance session (ids and a fence token
   only), then switches to the owner's ``user_session`` for everything else;
2. it opens the URL through the guarded fetcher (resolve once, public
   addresses only, pinned connection, manual redirects) with no database
   session open;
3. it streams the body into storage under the byte cap, writing progress in a
   short owner transaction at most about once a second (each write renews the
   lease and reads ``cancel_requested``) and publishing it on the progress bus;
4. it hands the stored bytes to an ordinary upload ingest job at a free path
   (``ChatUploadService.free_path``: a taken name gets `` (2)``; the default
   folder is the ``downloads`` system folder, created if needed), and the row
   becomes ``ingesting``; when that job is ready the row is ``ready`` with the
   file id, and when it fails the row fails with the ingest error code.

Every write of a running attempt is fenced by its attempt token. A worker that
vanishes leaves a lease that runs out; recovery puts the row back in the
queue, at most ``max_attempts`` claims in all.
"""

import asyncio
import builtins
import logging
import mimetypes
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.files.storage_errors import StorageError
from app.module.knowledge.domain.system_folder_domain import FOLDER_ROLE_DOWNLOADS
from app.module.knowledge.domain.url_download_domain import (
    DEFAULT_DOWNLOAD_FOLDER,
    choose_file_name,
    clean_file_name,
    ingest_view,
    log_url,
    media_type,
    name_suffix,
    normalize_folder,
    progress_pct,
    provisional_file_name,
    target_path,
    url_host,
    validate_download_url,
)
from app.module.knowledge.exception.domain_error import (
    FileStorageUnavailableError,
    InvalidPathError,
    KnowledgeError,
    UrlDownloadCanceledError,
    UrlDownloadError,
    UrlDownloadFailedError,
    UrlDownloadNotFoundError,
    UrlDownloadTimeoutError,
    UrlDownloadTooLargeError,
    UrlDownloadUnsupportedTypeError,
)
from app.module.knowledge.model.url_download_model import (
    URL_DOWNLOAD_STATUS_CANCELED,
    URL_DOWNLOAD_STATUS_DOWNLOADING,
    URL_DOWNLOAD_STATUS_FAILED,
    URL_DOWNLOAD_STATUS_INGESTING,
    URL_DOWNLOAD_STATUS_QUEUED,
    URL_DOWNLOAD_STATUS_READY,
    URL_DOWNLOAD_TERMINAL_STATUSES,
    UrlDownloadModel,
)
from app.module.knowledge.protocol.file_storage_protocol import FileStorageProtocol
from app.module.knowledge.protocol.progress_bus_protocol import (
    ProgressBusProtocol,
    ProgressBusUnavailable,
    UrlDownloadProgressBusProtocol,
)
from app.module.knowledge.protocol.url_download_protocol import (
    ClaimedDownload,
    UrlDownloadQueueFactory,
    UrlDownloadRepositoryFactory,
    UrlDownloadRepositoryProtocol,
)
from app.module.knowledge.protocol.url_fetcher_protocol import UrlFetcherProtocol
from app.module.knowledge.schema.url_download_schema import (
    UrlDownloadIngestSchema,
    UrlDownloadListSchema,
    UrlDownloadPlanSchema,
    UrlDownloadProgressEventSchema,
    UrlDownloadSchema,
    UrlDownloadStatus,
)
from app.module.knowledge.service.chat_upload_service import ChatUploadService
from app.module.knowledge.service.file_service import ALLOWED_EXTENSIONS, FileService
from app.module.knowledge.service.ingest_job_service import IngestJobService, StagedUpload
from app.module.knowledge.service.system_folder_service import SystemFolderService
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

# The worker's owner sessions use the ordinary user role, as the ingest
# worker's do; RLS on every touched table checks the owner id.
_WORKER_ROLE = "user"
# A progress write (and the lease renewal it carries) at most this often.
PROGRESS_INTERVAL_SECONDS = 1.0
# Ingest frames of one stream are at least this far apart (about four a second).
INGEST_FRAME_INTERVAL_SECONDS = 0.25
# Downloads listed at most per request.
LIST_LIMIT = 100
# Owners whose finished ingest jobs are looked at per worker cycle.
SYNC_OWNERS_PER_CYCLE = 100
CANCELED_DETAIL = "The download was canceled; nothing was saved."
_ALLOWED = frozenset(ALLOWED_EXTENSIONS)

SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
OwnerScope = Callable[[int, str], AbstractAsyncContextManager[AsyncSession]]
IngestJobsFactory = Callable[[AsyncSession, int], Awaitable[IngestJobService]]
Clock = Callable[[], float]


def to_schema(
    row: UrlDownloadModel, ingest: UrlDownloadIngestSchema | None = None
) -> UrlDownloadSchema:
    return UrlDownloadSchema(
        id=row.id,
        status=cast(UrlDownloadStatus, row.status),
        url=row.url,
        final_url=row.final_url,
        host=url_host(row.final_url or row.url),
        conversation_id=row.conversation_id,
        folder_path=row.folder_path,
        file_name=row.file_name,
        target_path=row.target_path,
        bytes_done=row.bytes_done,
        bytes_total=row.bytes_total,
        progress_pct=progress_pct(row.bytes_done, row.bytes_total),
        bytes_per_second=row.bytes_per_second,
        mime_type=row.mime_type,
        file_id=row.file_id,
        ingest_job_id=row.ingest_job_id,
        ingest=ingest,
        error_code=row.error_code,
        error_detail=row.error_detail,
        cancel_requested=row.cancel_requested,
        attempts=row.attempts,
        created_at=row.created_at,
        updated_at=row.updated_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


async def _ingest_views(
    repository: UrlDownloadRepositoryProtocol, rows: Sequence[UrlDownloadModel]
) -> dict[int, UrlDownloadIngestSchema]:
    """Ingest progress, by job id, of the rows that were handed to an ingest job."""
    job_ids = [row.ingest_job_id for row in rows if row.ingest_job_id is not None]
    progress = await repository.ingest_progress(job_ids)
    return {job_id: ingest_view(value) for job_id, value in progress.items()}


async def _to_schemas(
    repository: UrlDownloadRepositoryProtocol, rows: Sequence[UrlDownloadModel]
) -> list[UrlDownloadSchema]:
    views = await _ingest_views(repository, rows)
    return [
        to_schema(row, views.get(row.ingest_job_id) if row.ingest_job_id is not None else None)
        for row in rows
    ]


def to_event(row: UrlDownloadModel) -> UrlDownloadProgressEventSchema:
    return UrlDownloadProgressEventSchema(
        id=row.id,
        status=cast(UrlDownloadStatus, row.status),
        bytes_done=row.bytes_done,
        bytes_total=row.bytes_total,
        bytes_per_second=row.bytes_per_second,
        file_id=row.file_id,
        updated_at=row.updated_at,
    )


async def _publish(
    bus: UrlDownloadProgressBusProtocol | None, event: UrlDownloadProgressEventSchema
) -> None:
    """Publish a hint; a broken broker never fails the download."""
    if bus is None:
        return
    try:
        async with asyncio.timeout(1.0):
            await bus.publish_download(event)
    except Exception as exc:
        logger.debug("download progress publish failed (%s)", type(exc).__name__)


def plan_download(
    url: str,
    *,
    folder: str | None,
    file_name: str | None,
    max_bytes: int,
) -> UrlDownloadPlanSchema:
    """Validate a download request without queueing it.

    A requested name must carry an extension the File Library stores; a name
    taken from the URL or the server is settled by the worker.
    """
    normalized = validate_download_url(url)
    folder_path = normalize_folder(folder)
    requested = None
    if file_name is not None:
        requested = clean_file_name(file_name)
        if requested is None:
            raise InvalidPathError("file_name must name a file, such as report.pdf.")
        suffix = name_suffix(requested)
        if suffix not in _ALLOWED:
            raise UrlDownloadUnsupportedTypeError(suffix)
    name = provisional_file_name(requested, normalized)
    return UrlDownloadPlanSchema(
        url=normalized,
        host=url_host(normalized),
        folder_path=folder_path,
        requested_file_name=requested,
        file_name=name,
        target_path=target_path(folder_path, name),
        max_bytes=max_bytes,
    )


class UrlDownloadService:
    """One owner's downloads: queue, read, list, and cancel.

    Every call opens its own short owner transaction, so a queued row is
    committed (and visible to the worker) when ``enqueue`` returns.
    """

    def __init__(
        self,
        *,
        user_id: int,
        session_scope: SessionScope,
        repository: UrlDownloadRepositoryFactory,
        max_bytes: int,
        progress_bus: UrlDownloadProgressBusProtocol | None = None,
    ) -> None:
        self.user_id = user_id
        self.session_scope = session_scope
        self.repository = repository
        self.max_bytes = max_bytes
        self.progress_bus = progress_bus

    def plan(self, url: str, *, folder: str | None, file_name: str | None) -> UrlDownloadPlanSchema:
        return plan_download(url, folder=folder, file_name=file_name, max_bytes=self.max_bytes)

    async def enqueue(
        self,
        url: str,
        *,
        folder: str | None,
        file_name: str | None,
        conversation_id: int | None,
        origin_run_id: int | None = None,
        wake_agent: bool = False,
    ) -> UrlDownloadSchema:
        """Queue one download; ``wake_agent`` asks for a wake-up when it ends.

        The wake-up itself is recorded by a database trigger in the same
        transaction as the terminal transition; this slice never calls the agent.
        """
        plan = self.plan(url, folder=folder, file_name=file_name)
        now = utcnow()
        async with self.session_scope() as session:
            row = await self.repository(session, self.user_id).add(
                UrlDownloadModel(
                    user_id=self.user_id,
                    conversation_id=conversation_id,
                    origin_run_id=origin_run_id,
                    wake_agent=bool(wake_agent and conversation_id is not None and origin_run_id),
                    url=plan.url,
                    folder_path=plan.folder_path,
                    requested_file_name=plan.requested_file_name,
                    file_name=plan.file_name,
                    target_path=plan.target_path,
                    status=URL_DOWNLOAD_STATUS_QUEUED,
                    bytes_done=0,
                    attempts=0,
                    cancel_requested=False,
                    created_at=now,
                    updated_at=now,
                )
            )
            schema = to_schema(row)
        logger.info("url download queued id=%s host=%s", schema.id, log_url(plan.url))
        return schema

    async def get(self, download_id: int) -> UrlDownloadSchema:
        async with self.session_scope() as session:
            repository = self.repository(session, self.user_id)
            row = await repository.get(download_id)
            if row is None:
                raise UrlDownloadNotFoundError(download_id)
            return (await _to_schemas(repository, [row]))[0]

    async def list(self, *, conversation_id: int | None) -> UrlDownloadListSchema:
        async with self.session_scope() as session:
            repository = self.repository(session, self.user_id)
            rows = await repository.list_recent(conversation_id=conversation_id, limit=LIST_LIMIT)
            return UrlDownloadListSchema(downloads=await _to_schemas(repository, rows))

    async def unfinished_for_run(self, origin_run_id: int) -> "builtins.list[UrlDownloadSchema]":
        """Downloads an agent run queued that want a wake-up and have not ended."""
        async with self.session_scope() as session:
            rows = await self.repository(session, self.user_id).unfinished_for_run(origin_run_id)
            return [to_schema(row) for row in rows]

    async def cancel(self, download_id: int) -> UrlDownloadSchema:
        """Stop a download; idempotent.

        A queued one is canceled at once; a running one is asked to stop and
        the worker stops it within about a second. One that is already stored
        (``ingesting``) or finished is returned unchanged.
        """
        async with self.session_scope() as session:
            repository = self.repository(session, self.user_id)
            row = await repository.get(download_id, for_update=True)
            if row is None:
                raise UrlDownloadNotFoundError(download_id)
            now = utcnow()
            changed = False
            if row.status == URL_DOWNLOAD_STATUS_QUEUED:
                row.status = URL_DOWNLOAD_STATUS_CANCELED
                row.cancel_requested = True
                row.error_code = UrlDownloadCanceledError.code
                row.error_detail = CANCELED_DETAIL
                row.finished_at = now
                row.updated_at = now
                changed = True
            elif row.status == URL_DOWNLOAD_STATUS_DOWNLOADING and not row.cancel_requested:
                row.cancel_requested = True
                row.updated_at = now
                changed = True
            if changed:
                await session.flush()
            schema = (await _to_schemas(repository, [row]))[0]
            event = to_event(row)
        if changed:
            await _publish(self.progress_bus, event)
        return schema


class UrlDownloadProgressService:
    """Snapshot, subscribe, and fall back to polling for one download (SSE).

    The row is authoritative. Every frame carries the whole download: a bus
    event updates the counters of the last snapshot, and a new status is read
    again from the row in a short owner transaction. From ``ingesting`` on the
    frames follow the linked ingest job's durable progress instead.
    """

    def __init__(
        self,
        *,
        user_id: int,
        session_scope: SessionScope,
        repository: UrlDownloadRepositoryFactory,
        progress_bus: UrlDownloadProgressBusProtocol | None,
        ingest_bus: ProgressBusProtocol | None = None,
        keepalive_seconds: float = 15.0,
        poll_seconds: float = 1.0,
        frame_interval_seconds: float = INGEST_FRAME_INTERVAL_SECONDS,
    ) -> None:
        self.user_id = user_id
        self.session_scope = session_scope
        self.repository = repository
        self.progress_bus = progress_bus
        self.ingest_bus = ingest_bus
        self.frame_interval_seconds = max(0.0, frame_interval_seconds)
        self.keepalive_seconds = max(0.01, keepalive_seconds)
        self.poll_seconds = max(0.01, poll_seconds)

    async def _read(self, download_id: int) -> UrlDownloadSchema | None:
        async with self.session_scope() as session:
            repository = self.repository(session, self.user_id)
            row = await repository.get(download_id)
            if row is None:
                return None
            return (await _to_schemas(repository, [row]))[0]

    async def snapshot(self, download_id: int) -> UrlDownloadSchema:
        current = await self._read(download_id)
        if current is None:
            raise UrlDownloadNotFoundError(download_id)
        return current

    async def stream(
        self,
        download_id: int,
        *,
        initial: UrlDownloadSchema | None = None,
    ) -> AsyncIterator[str]:
        """Yield ``snapshot`` and then ``progress`` frames until a terminal status.

        While the file is being downloaded the frames follow the download's own
        events; once it is ``ingesting`` they follow the linked ingest job.
        """
        current = initial or await self.snapshot(download_id)
        yield _frame("snapshot", current)
        if current.status in URL_DOWNLOAD_TERMINAL_STATUSES:
            return
        state = _StreamState(current)
        async for frame in self._download_phase(download_id, state):
            yield frame
        if state.current.status == URL_DOWNLOAD_STATUS_INGESTING:
            async for frame in self._ingest_phase(download_id, state):
                yield frame

    async def _download_phase(self, download_id: int, state: "_StreamState") -> AsyncIterator[str]:
        """Frames from the download's events; ends at ``ingesting`` or a terminal status."""
        current = state.current
        if current.status == URL_DOWNLOAD_STATUS_INGESTING:
            return
        try:
            if self.progress_bus is None:
                raise ProgressBusUnavailable("no progress bus")
            async with self.progress_bus.subscribe_download(download_id) as events:
                reconciled = await self._read(download_id)
                if reconciled is not None and reconciled.updated_at > current.updated_at:
                    current = state.current = reconciled
                    yield _frame("progress", current)
                    if _download_phase_over(current):
                        return
                async for event in _with_keepalive(events, self.keepalive_seconds):
                    if event is None:
                        yield ": keepalive\n\n"
                        continue
                    if event.updated_at <= current.updated_at:
                        continue
                    if event.status != current.status:
                        fresh = await self._read(download_id)
                        if fresh is None:
                            state.current = current
                            return
                        current = fresh
                    else:
                        current = current.model_copy(
                            update={
                                "bytes_done": event.bytes_done,
                                "bytes_total": event.bytes_total,
                                "progress_pct": progress_pct(event.bytes_done, event.bytes_total),
                                "bytes_per_second": event.bytes_per_second,
                                "file_id": event.file_id,
                                "updated_at": event.updated_at,
                            }
                        )
                    state.current = current
                    yield _frame("progress", current)
                    if _download_phase_over(current):
                        return
        except ProgressBusUnavailable:
            logger.debug("download progress bus unavailable for %d; polling", download_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "download progress stream failed for %d (%s); polling",
                download_id,
                type(exc).__name__,
            )
        while True:
            await asyncio.sleep(self.poll_seconds)
            try:
                fresh = await self._read(download_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("could not poll download %d (%s)", download_id, type(exc).__name__)
                continue
            if fresh is None:
                return
            if fresh.updated_at <= current.updated_at:
                continue
            current = state.current = fresh
            yield _frame("progress", current)
            if _download_phase_over(current):
                return

    async def _ingest_phase(self, download_id: int, state: "_StreamState") -> AsyncIterator[str]:
        """Frames while the stored file is ingested, until a terminal status.

        The ingest bus only wakes the loop; every frame is a fresh read of the
        download and its job (PostgreSQL is the truth), sent when it differs
        from the last one and at most once per ``frame_interval_seconds``. The
        loop also wakes every ``poll_seconds`` so a lost hint, a missing bus,
        or the worker settling the download costs a delay and never a hang.
        """
        current = state.current
        wake = asyncio.Event()
        wake.set()  # read once at once: closes the gap since the last read

        async def listen(job_id: int) -> None:
            if self.ingest_bus is None:
                return
            try:
                async with self.ingest_bus.subscribe(job_id) as events:
                    async for _ in events:
                        wake.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("ingest hints stopped for download %d (%s)", download_id, exc)

        listener = (
            asyncio.create_task(listen(current.ingest_job_id))
            if current.ingest_job_id is not None
            else None
        )
        loop = asyncio.get_running_loop()
        last_sent = loop.time()
        wait = min(self.poll_seconds, self.keepalive_seconds)
        try:
            while True:
                with suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=wait)
                remaining = last_sent + self.frame_interval_seconds - loop.time()
                if remaining > 0:
                    await asyncio.sleep(remaining)
                wake.clear()
                try:
                    fresh = await self._read(download_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "could not read download %d (%s)", download_id, type(exc).__name__
                    )
                    continue
                if fresh is None:
                    return
                if fresh != current:
                    current = state.current = fresh
                    last_sent = loop.time()
                    yield _frame("progress", current)
                    if current.status in URL_DOWNLOAD_TERMINAL_STATUSES:
                        return
                elif loop.time() - last_sent >= self.keepalive_seconds:
                    last_sent = loop.time()
                    yield ": keepalive\n\n"
        finally:
            if listener is not None:
                listener.cancel()
                with suppress(asyncio.CancelledError):
                    await listener


@dataclass
class _StreamState:
    """The last full download a stream sent, shared between its two phases."""

    current: UrlDownloadSchema


def _download_phase_over(download: UrlDownloadSchema) -> bool:
    return (
        download.status in URL_DOWNLOAD_TERMINAL_STATUSES
        or download.status == URL_DOWNLOAD_STATUS_INGESTING
    )


def _frame(name: str, download: UrlDownloadSchema) -> str:
    return f"event: {name}\ndata: {download.model_dump_json()}\n\n"


async def _with_keepalive(
    events: AsyncIterator[UrlDownloadProgressEventSchema],
    keepalive_seconds: float,
) -> AsyncIterator[UrlDownloadProgressEventSchema | None]:
    """Relay events, yielding ``None`` whenever ``keepalive_seconds`` pass quietly."""
    queue: asyncio.Queue[UrlDownloadProgressEventSchema | None] = asyncio.Queue()

    async def pump() -> None:
        try:
            async for event in events:
                queue.put_nowait(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("download progress subscription failed (%s)", type(exc).__name__)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=keepalive_seconds)
            except TimeoutError:
                yield None
                continue
            if item is None:
                return
            yield item
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class _LeaseLostError(Exception):
    """This attempt no longer holds the download (its lease was recovered)."""


@dataclass
class _Meter:
    """Bytes counted while streaming, and when progress was last written."""

    started: float
    bytes_done: int = 0
    last_write: float = 0.0
    last_write_bytes: int = 0
    bytes_per_second: int | None = None


@dataclass(frozen=True)
class _Attempt:
    claimed: ClaimedDownload
    url: str
    folder_path: str
    requested_file_name: str | None
    # The byte cap of this attempt: the download limit, never above the
    # upload limit in effect when the attempt started.
    max_bytes: int


class UrlDownloadWorker:
    """Claim queued downloads, run them, and settle them when ingested."""

    def __init__(
        self,
        *,
        maintenance_scope: SessionScope,
        owner_scope: OwnerScope,
        queue: UrlDownloadQueueFactory,
        repository: UrlDownloadRepositoryFactory,
        fetcher: UrlFetcherProtocol,
        storage: FileStorageProtocol,
        ingest_jobs: IngestJobsFactory,
        max_bytes: int,
        total_timeout_seconds: float,
        upload_limit: Callable[[], Awaitable[int]] | None = None,
        lease: timedelta,
        progress_bus: UrlDownloadProgressBusProtocol | None = None,
        max_attempts: int = 3,
        poll_seconds: float = 1.0,
        concurrency: int = 2,
        progress_interval_seconds: float = PROGRESS_INTERVAL_SECONDS,
        clock: Clock = time.monotonic,
    ) -> None:
        self.maintenance_scope = maintenance_scope
        self.owner_scope = owner_scope
        self.queue = queue
        self.repository = repository
        self.fetcher = fetcher
        self.storage = storage
        self.ingest_jobs = ingest_jobs
        self.max_bytes = max_bytes
        # The effective upload limit, read when each attempt starts.
        self.upload_limit = upload_limit
        self.total_timeout_seconds = total_timeout_seconds
        self.lease = lease
        self.progress_bus = progress_bus
        self.max_attempts = max(1, max_attempts)
        self.poll_seconds = max(0.05, poll_seconds)
        self.concurrency = max(1, concurrency)
        self.progress_interval_seconds = max(0.0, progress_interval_seconds)
        self.clock = clock
        # Called after a download reaches a terminal state: an in-process hint
        # for whoever waits on it (the entrypoint wires the agent's wake-up
        # dispatcher). The durable record is written by the database itself.
        self.on_settled: Callable[[], None] | None = None

    def _settled(self) -> None:
        if self.on_settled is not None:
            try:
                self.on_settled()
            except Exception as exc:
                logger.warning("url download settle hint failed (%s)", type(exc).__name__)

    # ----- loop ---------------------------------------------------------

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("url download worker started")
        tasks: set[asyncio.Task[None]] = set()
        try:
            while stop_event is None or not stop_event.is_set():
                try:
                    await self.maintain()
                    while len(tasks) < self.concurrency:
                        claimed = await self._claim()
                        if claimed is None:
                            break
                        task = asyncio.create_task(
                            self.process(claimed), name=f"url-download-{claimed.download_id}"
                        )
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("url download cycle failed")
                if stop_event is None:
                    await asyncio.sleep(self.poll_seconds)
                    continue
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
        finally:
            for task in list(tasks):
                task.cancel()
            for task in list(tasks):
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def run_once(self) -> bool:
        """Recover, settle, and run at most one download to its end (tests, ``--once``)."""
        await self.maintain()
        claimed = await self._claim()
        if claimed is None:
            return False
        await self.process(claimed)
        return True

    async def drain(self, max_runs: int = 20) -> int:
        ran = 0
        for _ in range(max(1, max_runs)):
            if not await self.run_once():
                break
            ran += 1
        return ran

    async def maintain(self) -> None:
        """Requeue or settle stale attempts, then settle finished ingest jobs."""
        await self.recover_stale()
        await self.sync_ingesting()

    async def _claim(self) -> ClaimedDownload | None:
        async with self.maintenance_scope() as session:
            return await self.queue(session).claim(utcnow(), self.lease)

    async def recover_stale(self) -> int:
        async with self.maintenance_scope() as session:
            settled = await self.queue(session).recover_stale(
                utcnow(), max_attempts=self.max_attempts
            )
        for download_id, user_id, status in settled:
            logger.warning("url download lease expired id=%s now=%s", download_id, status)
            if status != URL_DOWNLOAD_STATUS_QUEUED:
                await self._drop_partial(download_id, user_id)
                self._settled()
        return len(settled)

    async def _drop_partial(self, download_id: int, user_id: int) -> None:
        """Delete the half-written object of a download that stopped for good."""
        async with self.owner_scope(user_id, _WORKER_ROLE) as session:
            row = await self.repository(session, user_id).get(download_id, for_update=True)
            if row is None:
                return
            stored = (row.storage_key, row.storage_backend)
            row.storage_key = None
            row.storage_backend = None
            await session.flush()
            event = to_event(row)
        await self._delete_object(*stored)
        await _publish(self.progress_bus, event)

    async def sync_ingesting(self) -> int:
        """Settle downloads whose ingest job finished; returns how many changed."""
        async with self.maintenance_scope() as session:
            owners = await self.queue(session).ingesting_owners(SYNC_OWNERS_PER_CYCLE)
        changed = 0
        for owner_id in owners:
            events: list[UrlDownloadProgressEventSchema] = []
            async with self.owner_scope(owner_id, _WORKER_ROLE) as session:
                repository = self.repository(session, owner_id)
                now = utcnow()
                for row in await repository.ingesting():
                    outcome = (
                        await repository.ingest_outcome(row.ingest_job_id)
                        if row.ingest_job_id is not None
                        else None
                    )
                    if outcome is None:
                        row.status = URL_DOWNLOAD_STATUS_FAILED
                        row.error_code = UrlDownloadFailedError.code
                        row.error_detail = "The file's indexing job disappeared."
                    elif outcome.status == "ready":
                        row.status = URL_DOWNLOAD_STATUS_READY
                        row.file_id = outcome.file_id
                        row.target_path = outcome.path
                        row.file_name = outcome.path.rsplit("/", 1)[-1]
                    elif outcome.status == "failed":
                        row.status = URL_DOWNLOAD_STATUS_FAILED
                        row.error_code = outcome.error_code or "ingest_failed"
                        row.error_detail = (
                            outcome.error_detail
                            or "The file was downloaded but could not be indexed."
                        )
                    else:
                        continue
                    row.finished_at = now
                    row.updated_at = now
                    events.append(to_event(row))
                await session.flush()
            for event in events:
                await _publish(self.progress_bus, event)
            changed += len(events)
        if changed:
            self._settled()
        return changed

    # ----- one download -------------------------------------------------

    async def process(self, claimed: ClaimedDownload) -> None:
        try:
            await self._run(claimed)
        except asyncio.CancelledError:
            raise
        except _LeaseLostError:
            logger.warning(
                "url download lease lost id=%s attempt=%s", claimed.download_id, claimed.attempt
            )
        except UrlDownloadCanceledError as exc:
            await self._finish(claimed, URL_DOWNLOAD_STATUS_CANCELED, exc.code, str(exc))
        except UrlDownloadError as exc:
            await self._finish(claimed, URL_DOWNLOAD_STATUS_FAILED, exc.code, str(exc))
        except FileStorageUnavailableError:
            await self._finish(
                claimed,
                URL_DOWNLOAD_STATUS_FAILED,
                UrlDownloadFailedError.code,
                "The file storage could not be reached, so nothing was saved.",
            )
        except KnowledgeError as exc:
            await self._finish(
                claimed, URL_DOWNLOAD_STATUS_FAILED, UrlDownloadFailedError.code, str(exc)
            )
        except Exception:
            logger.exception("url download failed id=%s", claimed.download_id)
            await self._finish(
                claimed,
                URL_DOWNLOAD_STATUS_FAILED,
                UrlDownloadFailedError.code,
                "The download could not complete.",
            )

    async def _start(self, claimed: ClaimedDownload) -> _Attempt:
        """Read what to download, and drop an earlier attempt's partial object."""
        max_bytes = self.max_bytes
        if self.upload_limit is not None:
            max_bytes = max(1, min(max_bytes, await self.upload_limit()))
        async with self.owner_scope(claimed.user_id, _WORKER_ROLE) as session:
            row = await self.repository(session, claimed.user_id).owned_attempt(
                claimed.download_id, claimed.token
            )
            if row is None:
                raise _LeaseLostError()
            if row.cancel_requested:
                raise UrlDownloadCanceledError()
            stale = (row.storage_key, row.storage_backend)
            row.storage_key = None
            row.storage_backend = None
            row.bytes_done = 0
            row.bytes_per_second = None
            row.error_code = None
            row.error_detail = None
            row.updated_at = utcnow()
            await session.flush()
            attempt = _Attempt(
                claimed=claimed,
                url=row.url,
                folder_path=row.folder_path,
                requested_file_name=row.requested_file_name,
                max_bytes=max_bytes,
            )
            event = to_event(row)
        await self._delete_object(*stale)
        await _publish(self.progress_bus, event)
        return attempt

    async def _run(self, claimed: ClaimedDownload) -> None:
        attempt = await self._start(claimed)
        logger.info(
            "url download started id=%s attempt=%s host=%s",
            claimed.download_id,
            claimed.attempt,
            log_url(attempt.url),
        )
        try:
            async with asyncio.timeout(self.total_timeout_seconds):
                stored = await self._fetch(attempt)
        except TimeoutError as exc:
            raise UrlDownloadTimeoutError(
                "The download took longer than the time limit, so it was stopped."
            ) from exc
        await self._hand_over(attempt, *stored)

    async def _fetch(self, attempt: _Attempt) -> tuple[str, str, str, str, int, int | None]:
        """Stream the body into storage; returns where it went and what it is."""
        claimed = attempt.claimed
        async with self.fetcher.open(attempt.url) as body:
            head = body.head
            if head.content_length is not None and head.content_length > attempt.max_bytes:
                raise UrlDownloadTooLargeError(attempt.max_bytes, head.content_length)
            name = choose_file_name(
                requested=attempt.requested_file_name,
                disposition=head.content_disposition,
                url=head.final_url,
                content_type=head.content_type,
                allowed_extensions=_ALLOWED,
            )
            path = target_path(attempt.folder_path, name)
            key = FileService.new_storage_key(claimed.user_id, name_suffix(name))
            backend = self.storage.default_backend
            mime = (
                media_type(head.content_type)
                or mimetypes.guess_type(name)[0]
                or "application/octet-stream"
            )
            async with self.owner_scope(claimed.user_id, _WORKER_ROLE) as session:
                row = await self.repository(session, claimed.user_id).owned_attempt(
                    claimed.download_id, claimed.token
                )
                if row is None:
                    raise _LeaseLostError()
                row.final_url = head.final_url
                row.file_name = name
                row.target_path = path
                row.bytes_total = head.content_length
                row.mime_type = mime
                row.storage_key = key
                row.storage_backend = backend
                row.lease_expires_at = utcnow() + self.lease
                row.updated_at = utcnow()
                await session.flush()
                event = to_event(row)
            await _publish(self.progress_bus, event)
            meter = _Meter(started=self.clock())
            meter.last_write = meter.started
            try:
                saved = await self.storage.save_stream(
                    key,
                    self._metered(body.chunks(), meter, claimed, attempt.max_bytes),
                    backend=backend,
                )
            except (UrlDownloadError, _LeaseLostError, TimeoutError, asyncio.CancelledError):
                raise
            except (StorageError, OSError) as exc:
                raise FileStorageUnavailableError() from exc
        return key, backend, name, mime, saved.size, meter.bytes_per_second

    async def _metered(
        self,
        chunks: AsyncIterator[bytes],
        meter: _Meter,
        claimed: ClaimedDownload,
        max_bytes: int,
    ) -> AsyncIterator[bytes]:
        """Count, cap, and checkpoint the body as it passes into storage."""
        async for chunk in chunks:
            meter.bytes_done += len(chunk)
            if meter.bytes_done > max_bytes:
                raise UrlDownloadTooLargeError(max_bytes)
            yield chunk
            now = self.clock()
            if now - meter.last_write >= self.progress_interval_seconds:
                await self._checkpoint(claimed, meter, now)

    async def _checkpoint(self, claimed: ClaimedDownload, meter: _Meter, now: float) -> None:
        """One short progress write: renews the lease and reads the cancel flag."""
        elapsed = now - meter.last_write
        if elapsed > 0:
            meter.bytes_per_second = int((meter.bytes_done - meter.last_write_bytes) / elapsed)
        meter.last_write = now
        meter.last_write_bytes = meter.bytes_done
        stamp = utcnow()
        async with self.owner_scope(claimed.user_id, _WORKER_ROLE) as session:
            row = await self.repository(session, claimed.user_id).record_progress(
                claimed.download_id,
                claimed.token,
                bytes_done=meter.bytes_done,
                bytes_per_second=meter.bytes_per_second,
                lease_until=stamp + self.lease,
                now=stamp,
            )
            if row is None:
                raise _LeaseLostError()
            canceled = row.cancel_requested
            event = to_event(row)
        await _publish(self.progress_bus, event)
        if canceled:
            raise UrlDownloadCanceledError()

    async def _hand_over(
        self,
        attempt: _Attempt,
        key: str,
        backend: str,
        name: str,
        mime: str,
        size: int,
        bytes_per_second: int | None,
    ) -> None:
        """Queue the stored bytes as an ordinary upload ingest job at a free path."""
        claimed = attempt.claimed
        async with self.owner_scope(claimed.user_id, _WORKER_ROLE) as session:
            repository: UrlDownloadRepositoryProtocol = self.repository(session, claimed.user_id)
            row = await repository.owned_attempt(claimed.download_id, claimed.token)
            if row is None:
                await self._delete_object(key, backend)
                raise _LeaseLostError()
            if row.cancel_requested:
                raise UrlDownloadCanceledError()
            jobs = await self.ingest_jobs(session, claimed.user_id)
            if attempt.folder_path == DEFAULT_DOWNLOAD_FOLDER:
                # The default folder is the ``downloads`` system folder,
                # found by its role and created at its canonical path.
                await SystemFolderService(file_service=jobs.file_service, ingest_jobs=jobs).ensure(
                    FOLDER_ROLE_DOWNLOADS
                )
            uploads = ChatUploadService(file_service=jobs.file_service, ingest_jobs=jobs)
            path = await uploads.free_path(attempt.folder_path, name)
            job = await jobs.enqueue_staged(
                StagedUpload(
                    path=path,
                    storage_key=key,
                    storage_backend=backend,
                    mime_type=mime,
                    size_bytes=size,
                    occurred_at=None,
                ),
                reserve_file_id=True,
            )
            now = utcnow()
            row.status = URL_DOWNLOAD_STATUS_INGESTING
            row.ingest_job_id = job.id
            row.file_id = job.target_file_id
            row.target_path = job.path
            row.file_name = job.file_name
            row.bytes_done = size
            if bytes_per_second is not None:
                row.bytes_per_second = bytes_per_second
            # The ingest job owns the object from here on.
            row.storage_key = None
            row.storage_backend = None
            row.attempt_token = None
            row.lease_expires_at = None
            row.updated_at = now
            await session.flush()
            event = to_event(row)
        await _publish(self.progress_bus, event)
        logger.info(
            "url download stored id=%s bytes=%s ingest_job_id=%s",
            claimed.download_id,
            size,
            job.id,
        )

    async def _finish(
        self,
        claimed: ClaimedDownload,
        status: str,
        code: str,
        detail: str,
    ) -> None:
        """End an attempt for good and drop whatever it had stored."""
        async with self.owner_scope(claimed.user_id, _WORKER_ROLE) as session:
            row = await self.repository(session, claimed.user_id).owned_attempt(
                claimed.download_id, claimed.token
            )
            if row is None:
                return
            stored = (row.storage_key, row.storage_backend)
            now = utcnow()
            row.status = status
            row.error_code = code
            row.error_detail = detail
            row.storage_key = None
            row.storage_backend = None
            row.attempt_token = None
            row.lease_expires_at = None
            row.bytes_per_second = None
            row.finished_at = now
            row.updated_at = now
            await session.flush()
            event = to_event(row)
        await self._delete_object(*stored)
        await _publish(self.progress_bus, event)
        self._settled()
        logger.info("url download ended id=%s status=%s code=%s", claimed.download_id, status, code)

    async def _delete_object(self, key: str | None, backend: str | None) -> None:
        if key is None:
            return
        try:
            await self.storage.delete(key, backend=backend)
        except Exception as exc:
            logger.warning("could not delete a partial download object (%s)", type(exc).__name__)


__all__ = [
    "LIST_LIMIT",
    "PROGRESS_INTERVAL_SECONDS",
    "UrlDownloadProgressService",
    "UrlDownloadService",
    "UrlDownloadWorker",
    "plan_download",
    "to_event",
    "to_schema",
]
