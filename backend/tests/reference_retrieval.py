"""Reference retrieval queries, kept as a test oracle.

``ReferenceChunkRepository`` overrides the vector lane of the production
repository with a reference implementation: an exact float32 cosine (pgvector
``<=>`` on ``chunk.embedding``) over every scanned row with no halfvec copy
and no shortlist. Search equivalence tests compare the optimised path against
it on the same database.
"""

from collections.abc import Sequence

from sqlalchemy import text

from app.module.knowledge.domain.vector_recall_domain import prepare_query
from app.module.knowledge.protocol.chunk_repository_protocol import (
    VectorCandidate,
)
from app.module.knowledge.repository.chunk_repository import (
    MIN_VECTOR_SIMILARITY,
    ChunkRepository,
)


class ReferenceChunkRepository(ChunkRepository):
    """The original, unoptimised cosine lane."""

    async def vector_candidates(
        self,
        embedding: Sequence[float],
        *,
        limit: int,
        scan_limit: int,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
        min_similarity: float = MIN_VECTOR_SIMILARITY,
    ) -> list[VectorCandidate]:
        """Exact float32 cosine over every scanned row: no copy, no shortlist."""
        if limit <= 0:
            return []
        query = prepare_query(embedding)
        if query is None:
            return []
        kind_filter = "" if source_kinds is None else "AND source_kind = ANY(:kinds)"
        current_filter = "" if include_history else "AND is_current"
        rows = await self.session.execute(
            text(
                "SELECT id, source_kind, score FROM ("
                " SELECT id, source_kind, CASE WHEN vector_dims(embedding) = :dimension"
                " THEN 1 - (embedding <=> CAST(:query AS vector)) END AS score"
                " FROM (SELECT id, source_kind, embedding FROM chunk"
                f" WHERE user_id = :user_id AND embedding IS NOT NULL {kind_filter}"
                f" {current_filter} ORDER BY id LIMIT :scan_limit) AS scan"
                ") AS scored WHERE score > :floor AND score <> 'NaN'::float8"
                " ORDER BY score DESC, id LIMIT :limit"
            ),
            {
                "dimension": query.dimension,
                "query": query.vector,
                "user_id": self.user_id,
                "kinds": list(source_kinds or ()),
                "scan_limit": scan_limit,
                "floor": min_similarity,
                "limit": limit,
            },
        )
        return [
            VectorCandidate(chunk_id=int(chunk_id), source_kind=str(kind), score=float(score))
            for chunk_id, kind, score in rows.all()
        ]
