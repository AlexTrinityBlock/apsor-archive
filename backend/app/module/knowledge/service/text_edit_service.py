"""The agent's ``text_edit`` tool: write one plain-text file of the owner's library.

The write reuses the File Library's own paths end to end. The new content is
stored through the storage router (local disk or R2) and queued as an ordinary
durable ``text`` ingestion job (``IngestJobService.enqueue_text``); the worker
chunks, embeds, and publishes it as the next version of the file, creating any
missing folders on the way, exactly like a text created from the UI. Nothing
here bypasses row-level security: every transaction is the owner's
``user_session`` and every lookup goes through the owner-scoped services.

A call names an existing file by ``file_id`` (an edit; an older version is
refused with the current version's id) or a new file by ``path`` (a create; a
path that already holds a file is refused with that file's id).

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
from dataclasses import dataclass, replace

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
    FileRecordNotFoundError,
    IngestJobConflictError,
    TextEditAmbiguousMatchError,
    TextEditBusyError,
    TextEditIngestFailedError,
    TextEditNoMatchError,
    TextEditPathExistsError,
    TextEditSpan,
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

    async def edit(
        self,
        path: str | None,
        old_str: str,
        new_str: str,
        *,
        file_id: int | None = None,
        allow_existing_path: bool = False,
    ) -> TextEditResultSchema:
        """Apply one ``text_edit`` call; expected failures raise knowledge errors.

        Exactly one of ``file_id`` (edit that existing file) or ``path`` (create
        a new file) names the target. ``path`` on an existing file is refused
        with its id unless ``allow_existing_path`` (an approval made before
        file ids existed, resumed as it was approved).
        """
        normalized = await self._target_path(path, file_id)
        require_text_edit_extension(extension(normalized))
        target = _Target(normalized, file_id, allow_existing_path)
        deadline = self.clock() + self.wait_seconds
        while True:
            try:
                enqueued = await self._enqueue_once(target, old_str, new_str)
            except _TargetMovedError as moved:
                # The file was moved after its id was resolved: follow it.
                if self.clock() >= deadline:
                    raise TextEditBusyError(normalized) from None
                normalized = moved.path
                require_text_edit_extension(extension(normalized))
                target = replace(target, path=normalized)
                continue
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

    async def _target_path(self, path: str | None, file_id: int | None) -> str:
        """The normalized path the call writes: the file id's, or the given path."""
        if (path is None) == (file_id is None):
            raise ValueError("text_edit takes exactly one of file_id or path")
        if file_id is None:
            assert path is not None
            return FileService.normalize_path(path)
        async with self.session_scope() as session:
            tools = await self.tools(session)
            return await tools.files.text_edit_target(file_id)

    async def _enqueue_once(
        self,
        target: "_Target",
        old_str: str,
        new_str: str,
    ) -> _Enqueued | None:
        """Decide and enqueue the change; ``None`` while the path is still busy."""
        async with self.session_scope() as session:
            tools = await self.tools(session)
            await tools.jobs.lock_path(target.path)
            if await tools.jobs.active_job_for_path(target.path) is not None:
                return None
            current, change = await _decide(tools, target, old_str, new_str)
            try:
                job = await tools.jobs.enqueue_text(
                    path=target.path,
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
        path: str | None,
        old_str: str,
        new_str: str,
        *,
        file_id: int | None = None,
        allow_existing_path: bool = False,
        busy_check: bool = True,
    ) -> TextEditPreviewSchema:
        """Decide one ``text_edit`` call without writing anything (the approval card).

        The same rules as :meth:`edit` run on the current file in one short
        read-only transaction, so a call that would fail raises the same
        knowledge error here and never reaches the person as an approval.
        With ``busy_check`` a path whose earlier job is still queued or
        running fails at once (``text_edit_busy``) instead of asking.
        """
        normalized = await self._target_path(path, file_id)
        for _attempt in range(_MOVED_RETRIES):
            require_text_edit_extension(extension(normalized))
            target = _Target(normalized, file_id, allow_existing_path)
            try:
                current, change, missing = await self._preview_once(
                    target, old_str, new_str, busy_check
                )
            except _TargetMovedError as moved:
                normalized = moved.path  # moved after its id was resolved
                continue
            break
        else:
            raise TextEditBusyError(normalized)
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

    async def _preview_once(
        self,
        target: "_Target",
        old_str: str,
        new_str: str,
        busy_check: bool,
    ) -> tuple[FileSchema | None, TextEditChange, list[str]]:
        """Decide one preview in one short read-only transaction."""
        async with self.session_scope() as session:
            tools = await self.tools(session)
            if busy_check and await tools.jobs.active_job_for_path(target.path) is not None:
                raise TextEditBusyError(target.path)
            current, change = await _decide(tools, target, old_str, new_str)
            missing: list[str] = []
            if current is None:
                for directory in directory_chain(target.path)[1:]:
                    if not await tools.files.is_folder(directory):
                        missing.append(directory)
        return current, change, missing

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


# How often one preview follows a file moved while it was being decided.
_MOVED_RETRIES = 3


class _TargetMovedError(Exception):
    """The file named by id now lives at ``path``; decide again there."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


@dataclass(frozen=True)
class _Target:
    """The normalized path one call writes and how it was named."""

    path: str
    # Set when the call names an existing file by id (an edit).
    file_id: int | None
    # A resumed approval made before file ids: path may name an existing file.
    allow_existing_path: bool


async def _decide(
    tools: TextEditTools,
    target: _Target,
    old_str: str,
    new_str: str,
) -> tuple[FileSchema | None, TextEditChange]:
    """Read the current file at the target and decide the change (edit and preview)."""
    path = target.path
    if await tools.files.is_folder(path):
        raise TreePathConflictError(path)
    current = await tools.files.current_file_at(path)
    if target.file_id is not None:
        if current is None or current.id != target.file_id:
            # Another write replaced it, removed it, or moved it since the id
            # was resolved: name the current version, or follow the move.
            file = await tools.files.require_current_file(target.file_id)
            if file.raw_file_path != path:
                raise _TargetMovedError(file.raw_file_path)
            raise FileRecordNotFoundError(target.file_id)
    elif current is not None and not target.allow_existing_path:
        raise TextEditPathExistsError(path, current.id)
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
    try:
        # A failed match runs bounded diagnostics; off the event loop either way.
        change = await asyncio.to_thread(
            apply_text_edit,
            current_text,
            old_str,
            new_str,
            path=path,
            similar=similar,
        )
    except (TextEditAmbiguousMatchError, TextEditNoMatchError) as exc:
        assert current is not None and current_text is not None
        await _locate(tools, exc, current, current_text)
        raise
    return current, change


async def _locate(
    tools: TextEditTools,
    exc: TextEditAmbiguousMatchError | TextEditNoMatchError,
    current: FileSchema,
    text: str,
) -> None:
    """Name the version a match error's offsets belong to, and each span's chunk.

    The chunk is a waypoint for one read_file call. Only ranges whose slice
    of ``text`` is the chunk's own text are used; a failure to find them, or
    a span outside every valid range, only leaves the chunk out.
    """
    exc.location.file_id = current.id
    exc.location.version = current.version
    exc.location.total_chars = len(text)
    try:
        ranges = await tools.files.chunk_char_ranges(current.id, text)
    except Exception as error:  # a waypoint only; never fail the error for it
        logger.warning("text_edit chunk ranges unavailable (%s)", type(error).__name__)
        return
    if not ranges:
        return
    if isinstance(exc, TextEditAmbiguousMatchError):
        exc.occurrences = _with_chunks(exc.occurrences, ranges)
    else:
        exc.matches = _with_chunks(exc.matches, ranges)
        exc.candidates = _with_chunks(exc.candidates, ranges)


def _with_chunks(
    spans: tuple[TextEditSpan, ...],
    ranges: list[tuple[int, int, int]],
) -> tuple[TextEditSpan, ...]:
    """Each span with the first chunk whose range holds its start."""
    located: list[TextEditSpan] = []
    for span in spans:
        chunk = next(
            (index for index, start, end in ranges if start <= span.start < end),
            None,
        )
        located.append(replace(span, chunk=chunk))
    return tuple(located)


async def _card_preview(files: FileService, file_id: int) -> FileCardPreviewSchema | None:
    """The chat card's live text; a failure keeps the card without it."""
    try:
        return await files.card_preview(file_id)
    except Exception as exc:  # the card is UI-only; never fail the write for it
        logger.warning("text_edit card preview unavailable (%s)", type(exc).__name__)
        return None
