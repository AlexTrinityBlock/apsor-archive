"""The worker's automatic re-index of texts cut before the windows existed.

Every indexed text is cut into the archive's one window shape
(``app.shared.text.windows``). Rows indexed before that shape keep their old
chunks until this loop re-cuts them; search keeps working throughout, because
every source is wholly old or wholly new at any moment:

- **Files** are re-cut by the durable per-account index rebuild
  (``FileIndexRebuildWorker``). This loop only queues an ``outdated`` rebuild
  with ``requested_by='system'`` for every account that still has a file not
  stamped with ``WINDOW_SHAPE``, at start and then once a day. Such a job never
  calls a model: each window keeps the context of the old chunk it overlaps
  most.
- **Memories** (the person's, the agent's, and the global story memories) are
  re-cut here, one memory per transaction: the memory row is locked, its old
  chunks are marked non-current, and its windows are written through
  ``IndexerService`` before the commit. An edit of the same memory waits for
  the lock and then replaces the windows as usual. A memory is old-shape while
  it has a current chunk longer than one window, so the work list is the data
  itself: a restart simply carries on. A re-cut is swapped in only when
  every new window has its embedding: an account whose embedding allowance is
  spent, or an embedder that is down, rolls the memory's transaction back and
  leaves its old chunk until a later cycle, so a searchable memory never
  becomes a pending one.

Account ids are found in a maintenance session (ids only); each account's
memories are re-cut in its own RLS session, and the ownerless story memories
in a root system session, the only session that may write them. Logs carry
ids and counts only.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database
from app.module.knowledge.domain.chunking_domain import chunk_text
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.service.cache_keys import user_version_scope
from app.module.knowledge.service.indexer_service import IndexerService
from app.shared.text.windows import WINDOW_CHARS
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

WINDOW_REINDEX_INTERVAL_SECONDS = 300
# Files are queued at start and then at most this often: an account whose
# remaining old file cannot be cut (too many windows) is not re-queued every
# cycle.
FILE_QUEUE_INTERVAL = timedelta(days=1)

# One account's (or, with ``user_id IS NULL``, the story memories') next live
# memory with a current chunk longer than one window, locked. The status and
# deletion tests sit on ``m`` on purpose: a deprecation that commits while
# this query waits for the lock is re-checked against the locked row, so a
# retired memory is skipped instead of getting current windows back.
# Constant SQL.
_NEXT_OWNER_MEMORY = text(
    """
    SELECT m.id, c.source_kind, m.content
    FROM memory m
    JOIN chunk c ON c.source_id = m.id
    WHERE c.user_id = :user_id
      AND m.user_id = :user_id
      AND c.source_kind IN ('memory', 'agent_memory')
      AND c.is_current
      AND c.char_count > :window_chars
      AND m.status = 'active'
      AND m.deleted_at IS NULL
      AND m.id > :after_id
    ORDER BY m.id
    LIMIT 1
    FOR UPDATE OF m
    """
)
_NEXT_STORY_MEMORY = text(
    """
    SELECT m.id, c.source_kind, m.content
    FROM memory m
    JOIN chunk c ON c.source_id = m.id
    WHERE c.user_id IS NULL
      AND m.user_id IS NULL
      AND m.subject = 'story'
      AND c.source_kind = 'story_memory'
      AND c.is_current
      AND c.char_count > :window_chars
      AND m.status = 'active'
      AND m.deleted_at IS NULL
      AND m.id > :after_id
    ORDER BY m.id
    LIMIT 1
    FOR UPDATE OF m
    """
)
# Accounts with an old-shape memory chunk; ids and roles only.
_OWNERS_WITH_OLD_MEMORIES = text(
    """
    SELECT u.id, u.role
    FROM app_user u
    WHERE EXISTS (
        SELECT 1 FROM chunk c
        WHERE c.user_id = u.id
          AND c.source_kind IN ('memory', 'agent_memory')
          AND c.is_current
          AND c.char_count > :window_chars
    )
    ORDER BY u.id
    """
)


@dataclass
class WindowReindexTools:
    """One owner's (or the story memories') collaborators, bound to one session."""

    chunk_repository: ChunkRepositoryProtocol
    indexer: IndexerService
    # The account's embedding allowance check (``None`` for the story
    # memories, which have no allowance).
    embedding_allowed: Callable[[int], Awaitable[bool]] | None = None


class _RecutDeferred(Exception):
    """The next memory cannot be embedded now; its transaction rolls back."""


# ``owner_id`` is ``None`` for the global story memories.
WindowReindexToolsFactory = Callable[[AsyncSession, int | None], WindowReindexTools]
QueueFileRebuilds = Callable[[], Awaitable[int]]


@dataclass(frozen=True)
class WindowReindexBatch:
    """One cycle's outcome: file rebuilds queued and memories re-cut."""

    files_queued: int
    memories: int


class WindowReindexWorker:
    """Bring every pre-window index to the window shape (dedicated worker only)."""

    def __init__(
        self,
        *,
        database: Database,
        tools: WindowReindexToolsFactory,
        queue_file_rebuilds: QueueFileRebuilds,
        cache: CacheProtocol | None,
        interval_seconds: int = WINDOW_REINDEX_INTERVAL_SECONDS,
    ) -> None:
        self.database = database
        self.tools = tools
        self.queue_file_rebuilds = queue_file_rebuilds
        self.cache = cache
        self.interval_seconds = max(1, interval_seconds)
        # When this process last queued the file rebuilds (``None``: not yet).
        self._files_queued_at: datetime | None = None

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("window reindex started")
        while stop_event is None or not stop_event.is_set():
            try:
                batch = await self.run_once()
                if batch.files_queued or batch.memories:
                    logger.info(
                        "window reindex files_queued=%s memories=%s",
                        batch.files_queued,
                        batch.memories,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("window reindex cycle failed")
            if stop_event is None:
                await asyncio.sleep(self.interval_seconds)
                continue
            with suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)

    async def run_once(self) -> WindowReindexBatch:
        """Queue file rebuilds when due, then re-cut every old-shape memory."""
        files_queued = 0
        now = utcnow()
        if self._files_queued_at is None or now - self._files_queued_at >= FILE_QUEUE_INTERVAL:
            files_queued = await self.queue_file_rebuilds()
            self._files_queued_at = now
        memories = 0
        async with self.database.maintenance_session() as session:
            owners = (
                await session.execute(_OWNERS_WITH_OLD_MEMORIES, {"window_chars": WINDOW_CHARS})
            ).all()
        for owner_id, role in owners:
            done = await self._reindex_owner(int(owner_id), str(role or "user"))
            memories += done
            if done:
                await self._bump_cache(int(owner_id))
        memories += await self._reindex_stories()
        return WindowReindexBatch(files_queued=files_queued, memories=memories)

    async def _reindex_owner(self, owner_id: int, role: str) -> int:
        done = 0
        after_id = 0
        while True:
            try:
                async with self.database.user_session(owner_id, role) as session:
                    found = await self._reindex_next(
                        session, owner_id, _NEXT_OWNER_MEMORY, after_id, {"user_id": owner_id}
                    )
            except _RecutDeferred as deferred:
                logger.info("window reindex waits user_id=%s reason=%s", owner_id, deferred)
                return done
            if found is None:
                return done
            after_id = found
            done += 1

    async def _reindex_stories(self) -> int:
        done = 0
        after_id = 0
        while True:
            try:
                async with self.database.system_session() as session:
                    found = await self._reindex_next(
                        session, None, _NEXT_STORY_MEMORY, after_id, {}
                    )
            except _RecutDeferred as deferred:
                logger.info("window reindex waits for story memories reason=%s", deferred)
                return done
            if found is None:
                return done
            after_id = found
            done += 1

    async def _reindex_next(
        self,
        session: AsyncSession,
        owner_id: int | None,
        statement: TextClause,
        after_id: int,
        parameters: dict[str, object],
    ) -> int | None:
        """Re-cut the next old-shape memory after ``after_id``; return its id."""
        row = (
            await session.execute(
                statement,
                {**parameters, "after_id": after_id, "window_chars": WINDOW_CHARS},
            )
        ).first()
        if row is None:
            return None
        memory_id, source_kind, content = int(row[0]), str(row[1]), str(row[2])
        tools = self.tools(session, owner_id)
        drafts = chunk_text(content)
        if tools.embedding_allowed is not None and not await tools.embedding_allowed(
            sum(draft.char_count for draft in drafts)
        ):
            raise _RecutDeferred("embedding_allowance")
        await tools.chunk_repository.mark_source_not_current(source_kind, memory_id)
        await tools.indexer.index_chunks(
            source_kind=source_kind,
            source_id=memory_id,
            drafts=drafts,
        )
        written = await tools.chunk_repository.get_source_chunks(source_kind, memory_id)
        if any(chunk.is_current and chunk.embedding is None for chunk in written):
            raise _RecutDeferred("embedding_pending")
        return memory_id

    async def _bump_cache(self, owner_id: int) -> None:
        if self.cache is None:
            return
        try:
            await self.cache.bump_version(user_version_scope(owner_id))
        except Exception:  # pragma: no cover - the cache is disposable.
            logger.debug("could not bump the search cache after a window reindex")


__all__ = [
    "FILE_QUEUE_INTERVAL",
    "WINDOW_REINDEX_INTERVAL_SECONDS",
    "WindowReindexBatch",
    "WindowReindexTools",
    "WindowReindexToolsFactory",
    "WindowReindexWorker",
]
