"""The agent's ``text_edit`` tool: write one plain-text file of the owner's library.

The write reuses the File Library's own paths end to end. The new content is
stored through the storage router (local disk or R2) and queued as an ordinary
durable ``text`` ingestion job (``IngestJobService.enqueue_text``); the worker
chunks, embeds, and publishes it as the next version of the file, creating any
missing folders on the way, exactly like a text created from the UI. Nothing
here bypasses row-level security: every transaction is the owner's
``user_session`` and every lookup goes through the owner-scoped services.

One call runs in short transactions, never one long one:

1. Under a per-path advisory lock, check that no earlier job for the path is
   still running, read the current file (if any), decide the change with the
   pure rules of ``text_edit_domain``, and enqueue the job. If an earlier job
   is still active, release everything and retry until ``wait_seconds``.
2. Poll the job until the worker has published it, it failed, or
   ``wait_seconds`` passed, so the tool can return the new file and the next
   edit of the same file sees this one.
3. Read the published version and its chat-card preview.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.path_domain import directory_chain, extension
from app.module.knowledge.domain.text_edit_domain import (
    TEXT_EDIT_MAX_BYTES,
    TEXT_EDIT_SIMILAR_LIMIT,
    TextEditChange,
    apply_text_edit,
    decode_text_original,
    require_text_edit_extension,
)
from app.module.knowledge.exception.domain_error import (
    IngestJobConflictError,
    TextEditBusyError,
    TextEditIngestFailedError,
    TextEditTooLargeError,
    TreePathConflictError,
)
from app.module.knowledge.schema.file_schema import (
    FileCardPreviewSchema,
    FileSchema,
    IngestJobSchema,
    TextEditPreviewSchema,
    TextEditResultSchema,
)
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.ingest_job_service import IngestJobService

logger = logging.getLogger(__name__)

# How long one call waits for an earlier job on the same path, and then for
# its own job, before it reports "busy" or "indexing".
TEXT_EDIT_WAIT_SECONDS = 60.0
TEXT_EDIT_POLL_SECONDS = 0.5

_TERMINAL_STATUSES = frozenset({"ready", "failed"})


@dataclass(frozen=True)
class TextEditTools:
    """The owner's file and ingestion-queue services bound to one session."""

    files: FileService
    jobs: IngestJobService


SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
TextEditToolsFactory = Callable[[AsyncSession], Awaitable[TextEditTools]]


@dataclass(frozen=True)
class _Enqueued:
    change: TextEditChange
    job: IngestJobSchema
    previous_file_id: int | None


class TextEditService:
    """Create or edit one plain-text file of one account and wait for its index."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        tools: TextEditToolsFactory,
        wait_seconds: float = TEXT_EDIT_WAIT_SECONDS,
        poll_seconds: float = TEXT_EDIT_POLL_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # ``session_scope`` must open the owner's RLS-scoped transaction
        # (``Database.user_session``); it is the only way this service reaches
        # PostgreSQL.
        self.session_scope = session_scope
        self.tools = tools
        self.wait_seconds = max(0.0, wait_seconds)
        self.poll_seconds = max(0.0, poll_seconds)
        self.sleep = sleep
        self.clock = clock

    async def edit(self, path: str, old_str: str, new_str: str) -> TextEditResultSchema:
        """Apply one ``text_edit`` call; expected failures raise knowledge errors."""
        normalized = FileService.normalize_path(path)
        require_text_edit_extension(extension(normalized))
        deadline = self.clock() + self.wait_seconds
        while True:
            enqueued = await self._enqueue_once(normalized, old_str, new_str)
            if enqueued is not None:
                break
            if self.clock() >= deadline:
                raise TextEditBusyError(normalized)
            await self.sleep(self.poll_seconds)
        job = await self._await_job(enqueued.job.id, self.clock() + self.wait_seconds)
        if job.status == "failed":
            raise TextEditIngestFailedError(normalized, job.error_code)
        result = TextEditResultSchema(
            action=enqueued.change.action,
            status="indexing",
            path=normalized,
            size_bytes=enqueued.change.size_bytes,
            job_id=job.id,
            previous_file_id=enqueued.previous_file_id,
            # The id the job reserved for the new version: read_file opens it
            # at once, and the published version keeps it.
            file_id=job.target_file_id,
            snippet=enqueued.change.snippet,
        )
        if job.status != "ready" or job.file_id is None:
            return result
        async with self.session_scope() as session:
            tools = await self.tools(session)
            file = await tools.files.get_file(job.file_id)
            preview = await _card_preview(tools.files, file.id)
        return result.model_copy(
            update={"status": "ready", "file": file, "file_id": file.id, "preview": preview}
        )

    async def _enqueue_once(
        self,
        path: str,
        old_str: str,
        new_str: str,
    ) -> _Enqueued | None:
        """Decide and enqueue the change; ``None`` while the path is still busy."""
        async with self.session_scope() as session:
            tools = await self.tools(session)
            await tools.jobs.lock_path(path)
            if await tools.jobs.active_job_for_path(path) is not None:
                return None
            current, change = await _decide(tools, path, old_str, new_str)
            try:
                job = await tools.jobs.enqueue_text(
                    path=path,
                    content=change.content,
                    occurred_at=None,
                )
            except IngestJobConflictError:
                # An upload of the same path won the race; wait for it.
                return None
            return _Enqueued(
                change=change,
                job=job,
                previous_file_id=current.id if current is not None else None,
            )

    async def preview(
        self,
        path: str,
        old_str: str,
        new_str: str,
        *,
        busy_check: bool = True,
    ) -> TextEditPreviewSchema:
        """Decide one ``text_edit`` call without writing anything (the approval card).

        The same rules as :meth:`edit` run on the current file in one short
        read-only transaction, so a call that would fail raises the same
        knowledge error here and never reaches the person as an approval.
        With ``busy_check`` a path whose earlier job is still queued or
        running fails at once (``text_edit_busy``) instead of asking.
        """
        normalized = FileService.normalize_path(path)
        require_text_edit_extension(extension(normalized))
        async with self.session_scope() as session:
            tools = await self.tools(session)
            if busy_check and await tools.jobs.active_job_for_path(normalized) is not None:
                raise TextEditBusyError(normalized)
            current, change = await _decide(tools, normalized, old_str, new_str)
            missing: list[str] = []
            if current is None:
                for directory in directory_chain(normalized)[1:]:
                    if not await tools.files.is_folder(directory):
                        missing.append(directory)
        return TextEditPreviewSchema(
            action=change.action,
            path=normalized,
            file_id=current.id if current is not None else None,
            current_version=current.version if current is not None else None,
            size_bytes=change.size_bytes,
            lines_removed=_line_count(old_str),
            lines_added=_line_count(new_str),
            folders_to_create=missing,
        )

    async def _await_job(self, job_id: int, deadline: float) -> IngestJobSchema:
        """Poll the job in short transactions until it ends or the deadline passes."""
        while True:
            async with self.session_scope() as session:
                job = await (await self.tools(session)).jobs.get_job(job_id)
            if job.status in _TERMINAL_STATUSES or self.clock() >= deadline:
                return job
            await self.sleep(self.poll_seconds)


def _line_count(text: str) -> int:
    """Lines a replaced or inserted text spans (0 for an empty string)."""
    return len(text.splitlines()) if text else 0


async def _decide(
    tools: TextEditTools,
    path: str,
    old_str: str,
    new_str: str,
) -> tuple[FileSchema | None, TextEditChange]:
    """Read the current file at ``path`` and decide the change (shared by edit and preview)."""
    if await tools.files.is_folder(path):
        raise TreePathConflictError(path)
    current = await tools.files.current_file_at(path)
    current_text: str | None = None
    similar: tuple[str, ...] = ()
    if current is not None:
        head, _more = await tools.files.read_original_head(
            current.id,
            TEXT_EDIT_MAX_BYTES + 1,
        )
        if len(head) > TEXT_EDIT_MAX_BYTES:
            raise TextEditTooLargeError(current.size_bytes, TEXT_EDIT_MAX_BYTES)
        current_text = decode_text_original(head, path=path)
    elif old_str:
        similar = tuple(await tools.files.similar_file_paths(path, limit=TEXT_EDIT_SIMILAR_LIMIT))
    change = apply_text_edit(
        current_text,
        old_str,
        new_str,
        path=path,
        similar=similar,
    )
    return current, change


async def _card_preview(files: FileService, file_id: int) -> FileCardPreviewSchema | None:
    """The chat card's live text; a failure keeps the card without it."""
    try:
        return await files.card_preview(file_id)
    except Exception as exc:  # the card is UI-only; never fail the write for it
        logger.warning("text_edit card preview unavailable (%s)", type(exc).__name__)
        return None
