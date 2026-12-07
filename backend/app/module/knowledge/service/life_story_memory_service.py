"""Life stories as memories: ``memory.subject = 'life_story'`` owner rows.

A life story a librarian wrote for one account is a memory of that account
with the story's ``locale``; its metadata (companion, weight, status, job)
stays in the companion slice's ``companion_generated_story``, which points at
the row through ``memory_id``. The companion pipeline is the only writer in
the app, always in the owner's own session:

- ``add`` stores a new story's text;
- ``sync`` brings the windows (``source_kind = 'life_story'``, the unified
  256/32 cut, embedded by the embedding model) in line with the stories:
  a published story has exactly the windows of its text, a draft or retired
  one has none, and a row no story points at any more (root deleted the
  story) is removed with its windows.

Root's companion administration reads and edits the text through its own
scope (``memory_life_story_admin_read`` / ``_update``) and never touches a
window; it queues a sync job so the worker re-cuts the text here.
Users and the agent never write a life story (``life_story_read_only``).
"""

from collections.abc import Set
from datetime import datetime

from app.module.knowledge.domain.chunking_domain import chunk_text
from app.module.knowledge.model.chunk_model import SOURCE_LIFE_STORY
from app.module.knowledge.model.memory_model import (
    MEMORY_ACTIVE,
    MEMORY_SOURCE_AI,
    MemoryModel,
)
from app.module.knowledge.protocol.agent_memory_protocol import (
    LifeStoryMemoryRepositoryProtocol,
)
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.service.indexer_service import IndexerService
from app.shared.time import utcnow

LIFE_STORY_TITLE_LIMIT = 120


class LifeStoryMemoryService:
    """Write one owner's life story memories and keep their windows in step."""

    def __init__(
        self,
        *,
        repository: LifeStoryMemoryRepositoryProtocol,
        chunk_repository: ChunkRepositoryProtocol,
        indexer: IndexerService,
    ) -> None:
        self.repository = repository
        self.chunk_repository = chunk_repository
        self.indexer = indexer

    async def add(self, *, title: str, content: str, locale: str, written_at: datetime) -> int:
        """Store a new life story's text and return its memory id (no windows yet)."""
        now = utcnow()
        memory = await self.repository.add(
            MemoryModel(
                title=title[:LIFE_STORY_TITLE_LIMIT],
                content=content,
                status=MEMORY_ACTIVE,
                supersedes_ids=[],
                memory_time=written_at,
                source=MEMORY_SOURCE_AI,
                created_at=now,
                updated_at=now,
            ),
            locale=locale,
        )
        return memory.id

    async def sync(self, *, published: Set[int], kept: Set[int]) -> int:
        """Match every life story's windows to its story; return the rows changed.

        ``kept`` holds the memory ids a story still points at, ``published``
        those of published stories. A deleted memory row keeps no window.
        """
        changed = 0
        for memory in await self.repository.list_all():
            if memory.id not in kept:
                await self.chunk_repository.delete_source(SOURCE_LIFE_STORY, memory.id)
                await self.repository.delete(memory)
                changed += 1
                continue
            visible = memory.id in published and memory.deleted_at is None
            drafts = chunk_text(memory.content) if visible else []
            have = [
                content
                for _chunk_id, _index, content in await self.chunk_repository.source_contents(
                    SOURCE_LIFE_STORY, memory.id
                )
            ]
            if have == [draft.content for draft in drafts]:
                continue
            await self.chunk_repository.delete_source(SOURCE_LIFE_STORY, memory.id)
            if drafts:
                await self.indexer.index_chunks(
                    source_kind=SOURCE_LIFE_STORY,
                    source_id=memory.id,
                    drafts=drafts,
                )
            changed += 1
        return changed


__all__ = ["LifeStoryMemoryService"]
