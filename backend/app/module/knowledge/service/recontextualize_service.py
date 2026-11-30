"""Explicit re-contextualization of existing file chunks.

Contextual retrieval applies to new durable ingestions automatically. File
chunks written before the feature existed, by a request-path write (pasted
text, Markdown edits, copies), or while the auxiliary model was unavailable
keep ``context IS NULL`` and plain embeddings. Nothing rewrites them on read
or on deploy: an operator runs ``apsor-archive recontextualize`` to fill them.

Discovery enumerates owner ids and file ids only, through a maintenance
session; every chunk read and write happens in the owner's ``user_session``.
Per file, the chunks are read in one short transaction, the contexts are
generated with no transaction open, and the update re-reads the chunks and
applies a context only to a chunk that is still current, still without
context, and still has the same text. Memories, summaries, conversation
history, and companion content are never touched.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import ROLE_USER, Database
from app.module.knowledge.model.chunk_model import SOURCE_FILE
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.file_repository_protocol import FileRepositoryProtocol
from app.module.knowledge.service.cache_keys import user_version_scope
from app.module.knowledge.service.chunk_contextualizer import ChunkContextualizer
from app.module.knowledge.service.indexer_service import IndexerService

logger = logging.getLogger(__name__)

_DISCOVERY_BATCH = 50


@dataclass(frozen=True)
class FileContextPlan:
    """A snapshot of one file's current chunks, taken before generation."""

    file_id: int
    path: str
    chunk_ids: tuple[int, ...]
    contents: tuple[str, ...]
    targets: tuple[int, ...]


@dataclass(frozen=True)
class RecontextualizeSummary:
    """Counts only; never paths or content."""

    owners: int
    files: int
    chunks_updated: int
    chunks_without_context: int


class FileContextService:
    """Owner-scoped read and apply steps for one file's missing contexts."""

    def __init__(
        self,
        *,
        user_id: int,
        file_repository: FileRepositoryProtocol,
        chunk_repository: ChunkRepositoryProtocol,
        indexer: IndexerService,
        contextualizer: ChunkContextualizer,
        cache: CacheProtocol | None = None,
    ) -> None:
        self.user_id = user_id
        self.file_repository = file_repository
        self.chunk_repository = chunk_repository
        self.indexer = indexer
        self.contextualizer = contextualizer
        self.cache = cache

    async def files_missing_context(self, *, after_file_id: int, limit: int) -> list[int]:
        return await self.chunk_repository.list_files_missing_context(
            after_file_id=after_file_id,
            limit=limit,
        )

    async def plan(self, file_id: int) -> FileContextPlan | None:
        """Snapshot a current file's chunks and the positions lacking context."""
        file = await self.file_repository.get_by_id(file_id)
        if file is None or not file.is_current or file.deleted_at is not None:
            return None
        chunks = await self.chunk_repository.get_current_file_chunks(file_id)
        targets = tuple(index for index, chunk in enumerate(chunks) if chunk.context is None)
        if not targets:
            return None
        return FileContextPlan(
            file_id=file_id,
            path=file.raw_file_path,
            chunk_ids=tuple(chunk.id for chunk in chunks),
            contents=tuple(chunk.content for chunk in chunks),
            targets=targets,
        )

    async def generate(self, plan: FileContextPlan) -> list[str | None]:
        """Generate contexts for the plan's targets; call with no transaction."""
        result = await self.contextualizer.contextualize(
            plan.path,
            plan.contents,
            targets=plan.targets,
        )
        return result.contexts

    async def apply(self, plan: FileContextPlan, contexts: list[str | None]) -> int:
        """Store contexts on chunks that are unchanged since the snapshot."""
        planned = {
            plan.chunk_ids[position]: (plan.contents[position], contexts[position])
            for position in plan.targets
        }
        chunks = await self.chunk_repository.get_current_file_chunks(plan.file_id)
        eligible = []
        new_contexts: list[str | None] = []
        for chunk in chunks:
            entry = planned.get(chunk.id)
            if entry is None or chunk.context is not None:
                continue
            content, context = entry
            if context is None or chunk.content != content or chunk.source_kind != SOURCE_FILE:
                continue
            eligible.append(chunk)
            new_contexts.append(context)
        updated = await self.indexer.apply_contexts(eligible, new_contexts)
        if updated and self.cache is not None:
            try:
                await self.cache.bump_version(user_version_scope(self.user_id))
            except Exception:  # pragma: no cover - the cache is disposable.
                logger.debug("could not bump the search cache after recontextualize")
        return updated


FileContextServiceFactory = Callable[[AsyncSession, int], Awaitable[FileContextService]]


class Recontextualizer:
    """Fill missing file-chunk contexts across accounts, explicitly."""

    def __init__(
        self,
        *,
        database: Database,
        service_factory: FileContextServiceFactory,
        user_id: int | None = None,
        limit: int | None = None,
    ) -> None:
        self.database = database
        self.service_factory = service_factory
        self.user_id = user_id
        self.limit = limit if limit is None else max(0, limit)

    async def owners(self) -> list[int]:
        """Owner ids with a current file chunk lacking context (ids only)."""
        async with self.database.maintenance_session() as session:
            rows = await session.execute(
                text(
                    """
                    SELECT DISTINCT user_id
                    FROM chunk
                    WHERE source_kind = 'file'
                      AND is_current
                      AND context IS NULL
                      AND (CAST(:user_id AS bigint) IS NULL
                           OR user_id = CAST(:user_id AS bigint))
                    ORDER BY user_id
                    """
                ),
                {"user_id": self.user_id},
            )
            return [int(row[0]) for row in rows.all()]

    async def count_files(self) -> int:
        """Count the files a full run would visit (dry run)."""
        total = 0
        for owner_id in await self.owners():
            after = 0
            while True:
                async with self.database.user_session(owner_id, ROLE_USER) as session:
                    service = await self.service_factory(session, owner_id)
                    ids = await service.files_missing_context(
                        after_file_id=after,
                        limit=_DISCOVERY_BATCH,
                    )
                if not ids:
                    break
                total += len(ids)
                after = ids[-1]
        return total if self.limit is None else min(total, self.limit)

    async def run(self) -> RecontextualizeSummary:
        owners = await self.owners()
        files = 0
        updated = 0
        missing = 0
        for owner_id in owners:
            after = 0
            while self.limit is None or files < self.limit:
                async with self.database.user_session(owner_id, ROLE_USER) as session:
                    service = await self.service_factory(session, owner_id)
                    ids = await service.files_missing_context(
                        after_file_id=after,
                        limit=_DISCOVERY_BATCH,
                    )
                if not ids:
                    break
                for file_id in ids:
                    if self.limit is not None and files >= self.limit:
                        break
                    after = file_id
                    changed, left = await self._process_file(owner_id, file_id)
                    files += 1
                    updated += changed
                    missing += left
            logger.info(
                "recontextualize owner done user_id=%s files=%s chunks_updated=%s",
                owner_id,
                files,
                updated,
            )
        return RecontextualizeSummary(
            owners=len(owners),
            files=files,
            chunks_updated=updated,
            chunks_without_context=missing,
        )

    async def _process_file(self, owner_id: int, file_id: int) -> tuple[int, int]:
        async with self.database.user_session(owner_id, ROLE_USER) as session:
            service = await self.service_factory(session, owner_id)
            plan = await service.plan(file_id)
        if plan is None:
            return 0, 0
        contexts = await service.generate(plan)
        generated = sum(1 for position in plan.targets if contexts[position] is not None)
        if generated == 0:
            return 0, len(plan.targets)
        async with self.database.user_session(owner_id, ROLE_USER) as session:
            writer = await self.service_factory(session, owner_id)
            changed = await writer.apply(plan, contexts)
        return changed, len(plan.targets) - changed


__all__ = [
    "FileContextPlan",
    "FileContextService",
    "RecontextualizeSummary",
    "Recontextualizer",
]
