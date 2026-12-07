"""The dedicated worker's file-index rebuild loop.

Each cycle settles cancellations nobody holds, requeues expired leases, and
claims at most one queued job in a maintenance session (ids only). The job
then runs file by file in its owner's RLS session, never holding a session
across a model or embedding call:

1. **Plan** (owner session, short): cancel check, next target file after the
   cursor, and that file's current chunks.
2. **Cut and contextualize** (no session): rebuild the text from the old
   chunks (``reassemble_chunks``), cut it into the archive's windows
   (``chunk_with_pages``), and give each window its context. A job the owner
   or root asked for asks the account's auxiliary model, as at ingest; the
   worker's automatic re-index of files cut before the windows existed
   (``requested_by='system'``) never calls a model: each window keeps the
   context of the old chunk it overlaps most.
3. **Stage** (owner session, committed per embedding batch): write the new
   chunks through ``IndexerService`` with ``is_current=false`` and the job id;
   every search ignores them.
4. **Swap** (owner session, one short transaction): lock the file; if it is
   still current, replace its current chunks with the staged rows and stamp
   ``file.chunk_profile`` with ``WINDOW_SHAPE``; otherwise discard the staged
   rows.

Search keeps working throughout: every file is wholly old or wholly new. A
spent chat or embedding allowance pauses the job before the file is touched;
the owner resumes it later, and the worker's window re-index resumes a paused
``system`` job by itself (``queue_outdated_rebuilds``). Logs carry ids and counts only.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database, commit_and_reapply
from app.module.knowledge.domain.chunking_domain import (
    ChunkDraft,
    chunk_char_spans,
    reassemble_chunks,
)
from app.module.knowledge.domain.page_span_domain import chunk_with_pages, spans_from_chunks
from app.module.knowledge.model.chunk_model import SOURCE_FILE
from app.module.knowledge.model.file_index_model import (
    PAUSE_CHAT_ALLOWANCE,
    PAUSE_EMBEDDING_ALLOWANCE,
    REBUILD_CANCELLED,
    REBUILD_CANCELLING,
    REBUILD_COMPLETED,
    REBUILD_FAILED,
    REBUILD_PAUSED,
    REBUILD_RUNNING,
    REQUESTED_BY_SYSTEM,
)
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.file_index_protocol import (
    FileIndexJobQueueFactory,
    FileIndexRepositoryProtocol,
)
from app.module.knowledge.service.cache_keys import user_version_scope
from app.module.knowledge.service.chunk_contextualizer import ChunkContextualizer
from app.module.knowledge.service.indexer_service import IndexerService
from app.shared.text.windows import WINDOW_SHAPE
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

LEASE = timedelta(minutes=10)
HEARTBEAT_SECONDS = 60.0

FAIL_INTERNAL = "internal_error"


@dataclass
class RebuildTools:
    """One owner's collaborators, bound to one session."""

    repository: FileIndexRepositoryProtocol
    chunk_repository: ChunkRepositoryProtocol
    indexer: IndexerService
    contextualizer: ChunkContextualizer | None
    embedding_allowed: Callable[[int], Awaitable[bool]] | None = None


RebuildToolsFactory = Callable[[AsyncSession, int], Awaitable[RebuildTools]]


# ``_plan_next`` result: the cursor moved past a vanished file; plan again.
_AGAIN = object()


@dataclass(frozen=True)
class _FilePlan:
    job_id: int
    file_id: int
    path: str
    contents: tuple[str, ...]
    # Each old chunk's ``(page_start, page_end)`` and context, aligned with
    # ``contents``.
    pages: tuple[tuple[int | None, int | None], ...]
    contexts: tuple[str | None, ...]
    # Whether the old chunks are already windows (a scope ``all`` re-cut).
    windowed: bool
    # Carry the old contexts instead of asking a model (the automatic re-index).
    carry_contexts: bool


@dataclass(frozen=True)
class _Recut:
    drafts: list[ChunkDraft]
    # Each window's context carried from the old chunks (``carry_contexts``).
    carried: list[str | None]


def _recut(plan: _FilePlan) -> _Recut:
    """Rebuild a file's text from its chunks and cut it into windows.

    CPU-bound; the worker runs it off the event loop.
    """
    text = reassemble_chunks(plan.contents, windowed=plan.windowed)
    if not text:
        return _Recut([], [])
    # Carry the old chunks' pages over: locate them in the reassembled text
    # and give every new window the pages of the old chunks it overlaps.
    spans = spans_from_chunks(
        text,
        [
            (content, first, last)
            for content, (first, last) in zip(plan.contents, plan.pages, strict=True)
        ],
    )
    drafts = chunk_with_pages(text, spans)
    carried = _carried_contexts(text, plan, drafts) if plan.carry_contexts else []
    # Offsets into the rebuilt text are not offsets into the stored original;
    # the range backfill places the new windows in the original afterwards.
    return _Recut(
        [draft.model_copy(update={"char_start": None, "char_end": None}) for draft in drafts],
        carried,
    )


def _carried_contexts(text: str, plan: _FilePlan, drafts: list[ChunkDraft]) -> list[str | None]:
    """Give each window the context of the old chunk it overlaps most.

    Both lists run forward through ``text``, so one sweep pairs them. A
    window that overlaps no old chunk with a context keeps none.
    """
    old = [
        (span[0], span[1], context)
        for span, context in zip(
            chunk_char_spans(text, plan.contents, windowed=plan.windowed),
            plan.contexts,
            strict=True,
        )
        if span is not None and context
    ]
    carried: list[str | None] = []
    first = 0
    for draft in drafts:
        start, end = draft.char_start or 0, draft.char_end or 0
        while first < len(old) and old[first][1] <= start:
            first += 1
        best: tuple[int, str] | None = None
        index = first
        while index < len(old) and old[index][0] < end:
            overlap = min(end, old[index][1]) - max(start, old[index][0])
            if overlap > 0 and (best is None or overlap > best[0]):
                best = (overlap, old[index][2])
            index += 1
        carried.append(best[1] if best is not None else None)
    return carried


class FileIndexRebuildWorker:
    """Claim queued rebuilds and run them one file at a time."""

    def __init__(
        self,
        *,
        database: Database,
        tools: RebuildToolsFactory,
        queue: FileIndexJobQueueFactory,
        cache: CacheProtocol | None,
        max_chunks_per_file: int,
        poll_seconds: float = 5.0,
        lease: timedelta = LEASE,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        self.database = database
        self.tools = tools
        self.queue = queue
        self.cache = cache
        self.max_chunks_per_file = max(1, max_chunks_per_file)
        self.poll_seconds = max(0.1, poll_seconds)
        self.lease = lease
        self.heartbeat_seconds = heartbeat_seconds

    # --- loop ----------------------------------------------------------------

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("file index rebuild worker started")
        while stop_event is None or not stop_event.is_set():
            processed = False
            try:
                processed = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("file index rebuild cycle failed")
            if processed:
                await asyncio.sleep(0)
                continue
            if stop_event is None:
                await asyncio.sleep(self.poll_seconds)
                continue
            with suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)

    async def run_once(self) -> bool:
        """Settle, recover, and process at most one job; return whether one ran."""
        now = utcnow()
        async with self.database.maintenance_session() as session:
            queue = self.queue(session)
            cancelling = await queue.cancelling_jobs(now)
            await queue.recover_stale(now)
        for job_id, user_id, role in cancelling:
            await self._settle_cancel(job_id, user_id, role)
        async with self.database.maintenance_session() as session:
            claimed = await self.queue(session).claim(utcnow(), self.lease)
        if claimed is None:
            return False
        job_id, user_id, role = claimed
        heartbeat = asyncio.create_task(self._heartbeat(job_id, user_id, role))
        try:
            await self.process(job_id, user_id, role)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("file index rebuild failed job_id=%s user_id=%s", job_id, user_id)
            await self._finish(job_id, user_id, role, REBUILD_FAILED, FAIL_INTERNAL)
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        return True

    async def drain(self, max_jobs: int = 20) -> int:
        """Run queued jobs until none is left (tests and one-off runs)."""
        ran = 0
        for _ in range(max(1, max_jobs)):
            if not await self.run_once():
                break
            ran += 1
        return ran

    async def _heartbeat(self, job_id: int, user_id: int, role: str) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            try:
                async with self.database.user_session(user_id, role) as session:
                    tools = await self.tools(session, user_id)
                    await tools.repository.extend_lease(job_id, utcnow() + self.lease)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("file index rebuild lease refresh failed job_id=%s", job_id)

    # --- one job -------------------------------------------------------------

    async def process(self, job_id: int, user_id: int, role: str) -> None:
        while True:
            plan = await self._plan_next(job_id, user_id, role)
            if plan is _AGAIN:
                continue
            if not isinstance(plan, _FilePlan):
                return
            if not await self._rebuild_file(plan, user_id, role):
                return

    async def _plan_next(
        self,
        job_id: int,
        user_id: int,
        role: str,
    ) -> "_FilePlan | object | None":
        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
            job = await tools.repository.get_job(job_id, for_update=True)
            if job is None:
                return None
            now = utcnow()
            if job.cancel_requested or job.status == REBUILD_CANCELLING:
                await tools.chunk_repository.delete_staged(job_id)
                job.status = REBUILD_CANCELLED
                job.lease_until = None
                job.finished_at = now
                job.updated_at = now
                return None
            if job.status != REBUILD_RUNNING:
                return None
            ids = await tools.repository.next_target_file_ids(
                scope=job.scope,
                after_id=job.cursor_file_id,
                limit=1,
            )
            if not ids:
                # A crash after staging a file that was then deleted or
                # replaced leaves rows no later step visits; drop them.
                await tools.chunk_repository.delete_staged(job_id)
                job.status = REBUILD_COMPLETED
                job.lease_until = None
                job.finished_at = now
                job.updated_at = now
                logger.info(
                    "file index rebuild completed job_id=%s user_id=%s files=%s skipped=%s",
                    job_id,
                    user_id,
                    job.files_done,
                    job.files_skipped,
                )
                return None
            file = await tools.repository.get_file(ids[0])
            if file is None:
                job.cursor_file_id = ids[0]
                job.updated_at = now
                return _AGAIN
            chunks = await tools.chunk_repository.get_current_file_chunks(file.id)
            await tools.repository.extend_lease(job_id, now + self.lease)
            return _FilePlan(
                job_id=job_id,
                file_id=file.id,
                path=file.raw_file_path,
                contents=tuple(chunk.content for chunk in chunks),
                pages=tuple((chunk.page_start, chunk.page_end) for chunk in chunks),
                contexts=tuple(chunk.context for chunk in chunks),
                windowed=file.chunk_profile == WINDOW_SHAPE,
                carry_contexts=job.requested_by == REQUESTED_BY_SYSTEM,
            )

    async def _rebuild_file(self, plan: _FilePlan, user_id: int, role: str) -> bool:
        """Rebuild one file; return ``False`` when the job must stop here."""
        recut = await asyncio.to_thread(_recut, plan)
        drafts = recut.drafts
        if not drafts or len(drafts) > self.max_chunks_per_file:
            # Keep the old chunks: a file the windows cannot index stays
            # searchable exactly as before.
            await self._skip_file(plan, user_id, role)
            return True

        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
        contexts: list[str | None] | None = None
        # ``generated`` counts model calls only; a carried context is neither
        # generated nor missing.
        generated = 0
        missing = len(drafts)
        if plan.carry_contexts:
            contexts = recut.carried
            missing = sum(1 for context in contexts if not context)
        elif tools.contextualizer is not None and tools.contextualizer.configured:
            result = await tools.contextualizer.contextualize(
                plan.path,
                [draft.content for draft in drafts],
            )
            if result.aborted_reason == "allowance":
                await self._pause(plan, user_id, role, PAUSE_CHAT_ALLOWANCE)
                return False
            contexts = result.contexts
            generated = result.generated
            missing = len(drafts) - generated
        if tools.embedding_allowed is not None:
            characters = sum(len(draft.content) for draft in drafts)
            if not await tools.embedding_allowed(characters):
                await self._pause(plan, user_id, role, PAUSE_EMBEDDING_ALLOWANCE)
                return False

        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
            await tools.chunk_repository.delete_staged(plan.job_id, plan.file_id)

            async def checkpoint() -> None:
                await tools.repository.extend_lease(plan.job_id, utcnow() + self.lease)
                await commit_and_reapply(session, user_id, role)

            await tools.indexer.index_chunks(
                source_kind=SOURCE_FILE,
                source_id=plan.file_id,
                drafts=drafts,
                is_current=False,
                checkpoint=checkpoint,
                contexts=contexts,
                rebuild_job_id=plan.job_id,
            )

        swapped = False
        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
            job = await tools.repository.get_job(plan.job_id, for_update=True)
            if job is None or job.status != REBUILD_RUNNING or job.cancel_requested:
                # The next plan step settles the cancellation and its rows.
                return job is not None
            file = await tools.repository.lock_current_file(plan.file_id)
            now = utcnow()
            if file is None:
                await tools.chunk_repository.delete_staged(plan.job_id, plan.file_id)
                job.files_skipped += 1
            else:
                count = await tools.chunk_repository.swap_staged_file_chunks(
                    plan.file_id,
                    plan.job_id,
                    expected=len(drafts),
                )
                if count is None:
                    # Another worker that took over an expired lease touched
                    # this file's staged rows. Keep the old chunks, drop the
                    # staged set, and plan the same file again.
                    await tools.chunk_repository.delete_staged(plan.job_id, plan.file_id)
                    job.updated_at = now
                    logger.warning(
                        "file index rebuild staged set incomplete job_id=%s file_id=%s",
                        plan.job_id,
                        plan.file_id,
                    )
                    return True
                file.total_chunks = count
                file.chunk_profile = WINDOW_SHAPE
                job.files_done += 1
                job.chunks_written += count
                job.contexts_generated += generated
                job.contexts_missing += missing
                swapped = True
            job.cursor_file_id = plan.file_id
            job.updated_at = now
        if swapped:
            await self._bump_cache(user_id)
        return True

    async def _skip_file(self, plan: _FilePlan, user_id: int, role: str) -> None:
        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
            job = await tools.repository.get_job(plan.job_id, for_update=True)
            if job is None:
                return
            job.files_skipped += 1
            job.cursor_file_id = plan.file_id
            job.updated_at = utcnow()

    async def _pause(self, plan: _FilePlan, user_id: int, role: str, code: str) -> None:
        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
            await tools.chunk_repository.delete_staged(plan.job_id, plan.file_id)
            job = await tools.repository.get_job(plan.job_id, for_update=True)
            if job is None or job.status != REBUILD_RUNNING:
                return
            job.status = REBUILD_PAUSED
            job.error_code = code
            job.lease_until = None
            job.updated_at = utcnow()
        logger.info(
            "file index rebuild paused job_id=%s user_id=%s code=%s",
            plan.job_id,
            user_id,
            code,
        )

    async def _settle_cancel(self, job_id: int, user_id: int, role: str) -> None:
        async with self.database.user_session(user_id, role) as session:
            tools = await self.tools(session, user_id)
            job = await tools.repository.get_job(job_id, for_update=True)
            if job is None or job.status != REBUILD_CANCELLING:
                return
            await tools.chunk_repository.delete_staged(job_id)
            now = utcnow()
            job.status = REBUILD_CANCELLED
            job.lease_until = None
            job.finished_at = now
            job.updated_at = now

    async def _finish(
        self,
        job_id: int,
        user_id: int,
        role: str,
        status: str,
        error: str | None,
    ) -> None:
        try:
            async with self.database.user_session(user_id, role) as session:
                tools = await self.tools(session, user_id)
                await tools.chunk_repository.delete_staged(job_id)
                job = await tools.repository.get_job(job_id, for_update=True)
                if job is None:
                    return
                now = utcnow()
                job.status = status
                job.error_code = error
                job.lease_until = None
                job.finished_at = now
                job.updated_at = now
        except Exception:
            logger.exception("could not record the rebuild outcome job_id=%s", job_id)

    async def _bump_cache(self, user_id: int) -> None:
        if self.cache is None:
            return
        try:
            await self.cache.bump_version(user_version_scope(user_id))
        except Exception:  # pragma: no cover - the cache is disposable.
            logger.debug("could not bump the search cache after a rebuild step")


__all__ = [
    "FAIL_INTERNAL",
    "FileIndexRebuildWorker",
    "RebuildTools",
    "RebuildToolsFactory",
]
