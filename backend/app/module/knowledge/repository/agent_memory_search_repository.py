"""Retrieval over the agent's memory pool: its own memories and its story memories.

One SQL statement: exact cosine recall over the pool's memory windows of the
active embedding model, which also
returns each window's text and number so the service can rerank the
candidates with in-memory BM25. The pool predicate is
applied in the statement, before the ordering and the limit:

- ``agent_memory`` chunks of this owner whose memory is the owner's own
  ``subject = 'agent'`` row, and
- the global ``story_memory`` chunks (``user_id IS NULL``) whose memory is a
  ``subject = 'story'`` row in the account's ``story_locale``, and
- while a librarian speaks (``:companion``), the owner's ``life_story`` chunks
  whose memory is a ``subject = 'life_story'`` row she wrote and whose story
  is published (``companion_generated_story``). A NULL ``:companion`` matches
  none.

Only active, non-deleted memories and current chunks qualify. The archive
(``subject = 'user'``) is never part of the pool, and another account's rows
never match the owner predicate (RLS repeats the boundary).
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.vector_recall_domain import prepare_query
from app.module.knowledge.protocol.agent_memory_protocol import PoolHit

# The pool predicate is written out in the statement (constant SQL, no string
# formatting).

_VECTOR_SQL = text(
    """
    SELECT scored.memory_id, scored.chunk, scored.content, scored.score FROM (
        SELECT c.source_id AS memory_id,
               c.chunk_index AS chunk,
               c.content AS content,
               -(c.embedding <#> CAST(:query AS halfvec)) AS score
        FROM chunk c
        JOIN memory m ON m.id = c.source_id
        WHERE c.embedding IS NOT NULL
          AND c.embedding_model = :model
          AND vector_dims(c.embedding) = :dimension
          AND
    c.is_current
    AND m.deleted_at IS NULL
    AND m.status = 'active'
    AND (
        (c.source_kind = 'agent_memory' AND c.user_id = :user_id
         AND m.subject = 'agent' AND m.user_id = :user_id)
        OR
        (c.source_kind = 'story_memory' AND c.user_id IS NULL
         AND m.subject = 'story' AND m.user_id IS NULL
         AND m.locale = (SELECT story_locale FROM app_user WHERE id = :user_id))
        OR
        (c.source_kind = 'life_story' AND c.user_id = :user_id
         AND m.subject = 'life_story' AND m.user_id = :user_id
         AND EXISTS (
             SELECT 1 FROM companion_generated_story s
             WHERE s.memory_id = m.id AND s.user_id = :user_id
               AND s.companion_ref = CAST(:companion AS varchar)
               AND s.status = 'published'))
    )
    ) scored
    WHERE scored.score >= :min_similarity
    ORDER BY scored.score DESC, scored.memory_id, scored.chunk
    LIMIT :limit
    """
)


class AgentMemorySearchRepository:
    """The vector lane over one account's agent memory pool."""

    def __init__(
        self,
        session: AsyncSession,
        user_id: int,
        *,
        life_story_companion: str | None = None,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.life_story_companion = life_story_companion

    async def vector_hits(
        self,
        embedding: list[float],
        *,
        model: str,
        limit: int,
        min_similarity: float,
    ) -> list[PoolHit]:
        query = prepare_query(embedding, model)
        if query is None or limit <= 0:
            return []
        rows = await self.session.execute(
            _VECTOR_SQL,
            {
                "query": query.vector,
                "model": query.model,
                "dimension": query.dimension,
                "user_id": self.user_id,
                "companion": self.life_story_companion,
                "min_similarity": min_similarity,
                "limit": limit,
            },
        )
        return [
            PoolHit(int(row.memory_id), float(row.score), str(row.content), int(row.chunk))
            for row in rows
            if row.score is not None
        ]


__all__ = ["AgentMemorySearchRepository", "PoolHit"]
