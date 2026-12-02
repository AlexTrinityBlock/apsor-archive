"""Retrieval over the agent's memory pool: its own memories and its story memories.

One SQL statement per lane. The pool predicate is applied in the statement,
before the ordering and the limit:

- ``agent_memory`` chunks of this owner whose memory is the owner's own
  ``subject = 'agent'`` row, and
- the global ``story_memory`` chunks (``user_id IS NULL``) whose memory is a
  ``subject = 'story'`` row in the account's ``story_locale``.

Only active, non-deleted memories and current chunks qualify. The archive
(``subject = 'user'``) is never part of the pool, and another account's rows
never match the owner predicate (RLS repeats the boundary).
"""

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.vector_recall_domain import prepare_query
from app.module.knowledge.protocol.agent_memory_protocol import PoolHit

# The pool predicate is written out in both statements (constant SQL, no
# string formatting).

_TEXT_SQL = text(
    """
    SELECT c.source_id AS memory_id,
           COUNT(*) + SUM(LN(1 + n.term_frequency)) / SQRT(GREATEST(c.token_count, 1))
               AS score
    FROM chunk_ngram n
    JOIN chunk c ON c.id = n.chunk_id
    JOIN memory m ON m.id = c.source_id
    WHERE n.gram IN :grams AND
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
    )
    GROUP BY c.source_id, c.token_count
    ORDER BY score DESC, memory_id
    LIMIT :limit
    """
).bindparams(bindparam("grams", expanding=True))

_VECTOR_SQL = text(
    """
    SELECT scored.memory_id, scored.score FROM (
        SELECT c.source_id AS memory_id,
               1 - (c.embedding <=> CAST(:query AS vector)) AS score
        FROM chunk c
        JOIN memory m ON m.id = c.source_id
        WHERE c.embedding IS NOT NULL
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
    )
    ) scored
    WHERE scored.score >= :min_similarity
    ORDER BY scored.score DESC, scored.memory_id
    LIMIT :limit
    """
)


class AgentMemorySearchRepository:
    """Text and vector lanes over one account's agent memory pool."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def text_hits(self, grams: list[str], *, limit: int) -> list[PoolHit]:
        if not grams or limit <= 0:
            return []
        rows = await self.session.execute(
            _TEXT_SQL,
            {"grams": grams, "user_id": self.user_id, "limit": limit},
        )
        return [PoolHit(int(row.memory_id), float(row.score)) for row in rows]

    async def vector_hits(
        self,
        embedding: list[float],
        *,
        limit: int,
        min_similarity: float,
    ) -> list[PoolHit]:
        query = prepare_query(embedding)
        if query is None or limit <= 0:
            return []
        rows = await self.session.execute(
            _VECTOR_SQL,
            {
                "query": query.vector,
                "dimension": query.dimension,
                "user_id": self.user_id,
                "min_similarity": min_similarity,
                "limit": limit,
            },
        )
        return [
            PoolHit(int(row.memory_id), float(row.score)) for row in rows if row.score is not None
        ]


__all__ = ["AgentMemorySearchRepository", "PoolHit"]
