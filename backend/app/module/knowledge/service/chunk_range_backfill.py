"""Background backfill for the character ranges of chunks indexed before them.

Chunks written before ``chunk.char_start`` / ``chunk.char_end`` existed (and
chunks re-cut from rebuilt text by an index rebuild or a copy) keep NULL;
``read_file`` then shows only the chunk number and the stored chunk text,
never a range rebuilt on the request path. This loop fills them, a file at a
time: candidate file ids are discovered across owners in a maintenance
session that returns ids only (never names or content), and each file is
processed in its owner's RLS session through
``FileService.backfill_chunk_ranges``. A plain-text file's chunks are located
in its stored original, so its ranges index the original exactly like new
chunks; other files' chunks are placed in the text rebuilt from them. Only
rows that are still NULL are written, so the backfill is idempotent.

A file in the paper basket is not a candidate: its original is not read
while it is deleted, so it waits there instead of joining the skip set, and
a restore makes it a candidate again on the next scan.

The cursor lives in memory. A file whose chunks cannot be placed is
remembered and skipped until the process restarts, so a scan always ends and
a broken file is not re-read every cycle; a restart is always safe because a
NULL range is the to-do list.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database

logger = logging.getLogger(__name__)

CHUNK_RANGE_BACKFILL_BATCH_SIZE = 20
CHUNK_RANGE_BACKFILL_INTERVAL_SECONDS = 300


class ChunkRangeBackfillTarget(Protocol):
    async def backfill_chunk_ranges(self, file_id: int) -> int: ...


ChunkRangeServiceFactory = Callable[[AsyncSession, int], Awaitable[ChunkRangeBackfillTarget]]


@dataclass(frozen=True)
class ChunkRangeBackfillBatch:
    """Outcome of one discovery batch."""

    examined: int
    filled: int


class ChunkRangeBackfill:
    """Record the character ranges of every account's older file chunks."""

    def __init__(
        self,
        *,
        database: Database,
        service_factory: ChunkRangeServiceFactory,
        batch_size: int = CHUNK_RANGE_BACKFILL_BATCH_SIZE,
        interval_seconds: int = CHUNK_RANGE_BACKFILL_INTERVAL_SECONDS,
    ) -> None:
        self.database = database
        self.service_factory = service_factory
        self.batch_size = max(1, batch_size)
        self.interval_seconds = max(1, interval_seconds)
        self._after_id = 0
        self._skipped: set[int] = set()

    async def drain(self) -> int:
        """Process batches until one full scan finds nothing to do."""
        self._after_id = 0
        filled = 0
        while True:
            batch = await self.run_once()
            filled += batch.filled
            if batch.examined == 0:
                return filled

    async def run_once(self) -> ChunkRangeBackfillBatch:
        """Process one batch of files after the in-memory cursor."""
        refs = await self.candidates(limit=self.batch_size)
        if not refs:
            self._after_id = 0
            return ChunkRangeBackfillBatch(examined=0, filled=0)
        filled = 0
        for file_id, user_id in refs:
            count = await self._process(file_id, user_id)
            if count == 0:
                self._skipped.add(file_id)
            filled += count
        self._after_id = max(file_id for file_id, _ in refs)
        return ChunkRangeBackfillBatch(examined=len(refs), filled=filled)

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Backfill until every older file is done, then look again rarely."""
        logger.info("chunk range backfill started")
        while stop_event is None or not stop_event.is_set():
            try:
                batch = await self.run_once()
            except Exception:
                logger.exception("chunk range backfill failed")
                batch = ChunkRangeBackfillBatch(examined=0, filled=0)
            if batch.filled:
                logger.info("chunk range backfill filled=%s", batch.filled)
            if batch.examined > 0:
                await asyncio.sleep(0)
                continue
            if stop_event is None:
                await asyncio.sleep(self.interval_seconds)
                continue
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass

    async def candidates(self, *, limit: int) -> list[tuple[int, int]]:
        """The next file ids with a chunk still missing its range, ids only."""
        statement = text(
            """
            SELECT c.source_id, c.user_id
            FROM chunk c
            WHERE c.source_kind = 'file'
              AND c.char_start IS NULL
              AND c.rebuild_job_id IS NULL
              AND c.user_id IS NOT NULL
              AND c.source_id > :after_id
              AND NOT (c.source_id = ANY(:skipped))
              AND EXISTS (
                SELECT 1 FROM file f
                WHERE f.id = c.source_id
                  AND f.user_id = c.user_id
                  AND f.deleted_at IS NULL
              )
            GROUP BY c.source_id, c.user_id
            ORDER BY c.source_id
            LIMIT :limit
            """
        )
        parameters = {
            "after_id": self._after_id,
            "skipped": sorted(self._skipped),
            "limit": limit,
        }
        async with self.database.maintenance_session() as session:
            rows = (await session.execute(statement, parameters)).all()
        return [(int(row[0]), int(row[1])) for row in rows]

    async def _process(self, file_id: int, user_id: int) -> int:
        """Fill one file's missing ranges in its owner's session; return the count."""
        try:
            async with self.database.user_session(user_id, "user") as session:
                service = await self.service_factory(session, user_id)
                return await service.backfill_chunk_ranges(file_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # One bad file never stalls the rest: it joins the skip set (the
            # caller adds every file that filled nothing) and the scan goes
            # on. Only the id and the error type are logged, never content.
            logger.warning(
                "chunk range backfill skipped file_id=%s reason=%s",
                file_id,
                type(exc).__name__,
            )
            return 0


__all__ = ["ChunkRangeBackfill", "ChunkRangeBackfillBatch"]
