"""Root's central story: the global story memories (``memory.subject = 'story'``).

Story memories are global rows (``user_id IS NULL``) in one ``locale``. Every
account reads the rows of its ``app_user.story_locale`` through its agent
memory pool; nobody but root writes them (RLS ``memory_story_root_write``).
An edit is in place: the row keeps its id, its chunk is replaced and
re-embedded, and every account sees the new text at once. Retiring a row
takes it out of every account's look-ups; retiring it again brings it back.

``seed_if_empty`` imports the shipped lore files once on a fresh install
(the migration imports the database lore of an existing install). After that
the memory table is the only source of story text.
"""

from collections.abc import Mapping, Sequence
from datetime import timedelta

from app.module.knowledge.domain.chunking_domain import ChunkDraft
from app.module.knowledge.exception.domain_error import (
    InvalidQueryError,
    MemoryNotFoundError,
    StoryMemoryTitleTakenError,
)
from app.module.knowledge.model.chunk_model import SOURCE_STORY_MEMORY
from app.module.knowledge.model.memory_model import (
    MEMORY_ACTIVE,
    MEMORY_DEPRECATED,
    MEMORY_SOURCE_IMPORT,
    MEMORY_SOURCE_MANUAL,
    STORY_LOCALES,
    MemoryModel,
)
from app.module.knowledge.protocol.agent_memory_protocol import StoryMemoryRepositoryProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.schema.memory_schema import MemorySchema
from app.module.knowledge.service.indexer_service import IndexerService
from app.module.knowledge.service.memory_service import MemoryService
from app.shared.text.ngram import term_frequencies
from app.shared.time import utcnow

STORY_TITLE_LIMIT = 120


def story_memory_title(name: str, text: str) -> str:
    """Return ``"<librarian> — <first words>"`` within the title limit."""
    compact = " ".join(text.split())
    prefix = f"{name} — " if name else ""
    room = max(1, STORY_TITLE_LIMIT - len(prefix))
    snippet = compact
    if len(compact) > room:
        snippet = compact[: max(1, room - 1)].rstrip() + "…"
    return (prefix + snippet)[:STORY_TITLE_LIMIT] or "Untitled memory"


def _unique_title(title: str, taken: set[str]) -> str:
    """Return ``title`` within the limit, suffixed `` (n)`` while it is taken."""
    candidate = title[:STORY_TITLE_LIMIT]
    suffix = 2
    while candidate in taken:
        tail = f" ({suffix})"
        candidate = title[: STORY_TITLE_LIMIT - len(tail)] + tail
        suffix += 1
    return candidate


class StoryMemoryService:
    """Root's reads and writes of the global story memories."""

    def __init__(
        self,
        *,
        repository: StoryMemoryRepositoryProtocol,
        chunk_repository: ChunkRepositoryProtocol,
        indexer: IndexerService,
    ) -> None:
        self.repository = repository
        self.chunk_repository = chunk_repository
        self.indexer = indexer

    @staticmethod
    def _locale(locale: str) -> str:
        if locale not in STORY_LOCALES:
            raise InvalidQueryError(f"Unsupported story locale {locale!r}.")
        return locale

    async def _require(self, memory_id: int) -> MemoryModel:
        memory = await self.repository.get(memory_id)
        if memory is None or memory.deleted_at is not None:
            raise MemoryNotFoundError(memory_id)
        return memory

    async def list(
        self,
        *,
        locale: str,
        title_prefix: str | None = None,
        include_retired: bool = False,
    ) -> list[MemorySchema]:
        rows = await self.repository.list(
            locale=self._locale(locale),
            title_prefix=title_prefix,
            include_retired=include_retired,
        )
        return [MemoryService._to_schema(row) for row in rows]

    async def count(self, *, locale: str, title_prefix: str | None = None) -> int:
        if title_prefix is None:
            return await self.repository.count(self._locale(locale))
        return len(
            await self.repository.list(locale=self._locale(locale), title_prefix=title_prefix)
        )

    async def _require_free_title(
        self,
        locale: str,
        title: str,
        memory_id: int | None = None,
    ) -> None:
        existing = await self.repository.find_title(locale, title)
        if existing is not None and existing.id != memory_id:
            raise StoryMemoryTitleTakenError(title)

    async def create(self, *, locale: str, title: str, content: str) -> MemorySchema:
        title = title[:STORY_TITLE_LIMIT]
        await self._require_free_title(self._locale(locale), title)
        last = await self.repository.last_time(self._locale(locale))
        now = utcnow()
        memory = await self.repository.add(
            MemoryModel(
                title=title[:STORY_TITLE_LIMIT],
                content=content,
                status=MEMORY_ACTIVE,
                supersedes_ids=[],
                memory_time=max(now, last + timedelta(milliseconds=1)) if last else now,
                source=MEMORY_SOURCE_MANUAL,
                created_at=now,
                updated_at=now,
            ),
            locale=locale,
        )
        await self.indexer.index_single(
            source_kind=SOURCE_STORY_MEMORY,
            source_id=memory.id,
            content=content,
        )
        return MemoryService._to_schema(memory)

    async def update(
        self,
        memory_id: int,
        *,
        title: str | None,
        content: str | None,
    ) -> MemorySchema:
        memory = await self._require(memory_id)
        if title is not None:
            assert memory.locale is not None
            await self._require_free_title(memory.locale, title[:STORY_TITLE_LIMIT], memory.id)
            memory.title = title[:STORY_TITLE_LIMIT]
        if content is not None and content != memory.content:
            memory.content = content
            await self.repository.save(memory)
            await self.chunk_repository.mark_source_not_current(SOURCE_STORY_MEMORY, memory.id)
            await self.indexer.index_single(
                source_kind=SOURCE_STORY_MEMORY,
                source_id=memory.id,
                content=content,
            )
            if memory.status != MEMORY_ACTIVE:
                await self.chunk_repository.mark_source_not_current(SOURCE_STORY_MEMORY, memory.id)
        else:
            await self.repository.save(memory)
        return MemoryService._to_schema(memory)

    async def toggle_retired(self, memory_id: int) -> MemorySchema:
        memory = await self._require(memory_id)
        now = utcnow()
        if memory.status == MEMORY_ACTIVE:
            memory.status = MEMORY_DEPRECATED
            memory.deprecated_at = now
            memory.deprecated_reason = "Retired from the central story by root."
            await self.chunk_repository.mark_source_not_current(SOURCE_STORY_MEMORY, memory.id)
        else:
            memory.status = MEMORY_ACTIVE
            memory.deprecated_at = None
            memory.deprecated_reason = None
            memory.superseded_by_id = None
            # Only the newest chunk set is the current text; reviving every old
            # chunk would bring back the texts earlier edits replaced.
            await self.chunk_repository.mark_latest_source_current(SOURCE_STORY_MEMORY, memory.id)
        await self.repository.save(memory)
        return MemoryService._to_schema(memory)

    async def seed_if_empty(self, stories: Mapping[str, Sequence[tuple[str, str]]]) -> int:
        """Import ``{locale: [(title, content), ...]}`` once, when no story row exists.

        Rows keep the given order on the timeline. Their text and n-grams are
        indexed now; the embedding backfill fills the vectors.
        """
        # API and worker may both start at once: the transaction-scoped lock
        # makes the second one wait, then see the first one's rows.
        await self.repository.lock_seed()
        if await self.repository.count() > 0:
            return 0
        now = utcnow()
        sources: list[tuple[str, int, list[ChunkDraft]]] = []
        for locale, items in stories.items():
            self._locale(locale)
            titles: set[str] = set()
            for index, (raw_title, content) in enumerate(items):
                # Titles are unique per locale; a repeat gets a numeric suffix
                # (as in the migration) so no passage is lost.
                title = _unique_title(raw_title, titles)
                titles.add(title)
                memory = await self.repository.add(
                    MemoryModel(
                        title=title,
                        content=content,
                        status=MEMORY_ACTIVE,
                        supersedes_ids=[],
                        memory_time=now + timedelta(milliseconds=index),
                        source=MEMORY_SOURCE_IMPORT,
                        created_at=now,
                        updated_at=now,
                    ),
                    locale=locale,
                )
                sources.append(
                    (
                        SOURCE_STORY_MEMORY,
                        memory.id,
                        [
                            ChunkDraft(
                                index=1,
                                content=content,
                                char_count=len(content),
                                token_count=sum(term_frequencies(content).values()),
                            )
                        ],
                    )
                )
        if sources:
            await self.indexer.index_many_sources(sources, defer_embeddings=True)
        return len(sources)


__all__ = ["StoryMemoryService", "story_memory_title"]
