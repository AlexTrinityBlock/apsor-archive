"""Reference retrieval queries, kept as a test oracle.

``ReferenceChunkRepository`` overrides the vector lane of the production
repository with a reference implementation written in plain SQL: the pgvector
dot product ``-(embedding <#> query)`` on the fp16 ``chunk.embedding`` over
every scanned row. Search
equivalence tests compare the production path against it on the same
database.
"""

from collections.abc import Sequence

from sqlalchemy import text

from app.module.knowledge.domain.vector_recall_domain import prepare_query
from app.module.knowledge.domain.vector_search_domain import EXACT_SEARCH, VectorSearchSettings
from app.module.knowledge.protocol.chunk_repository_protocol import (
    VectorCandidate,
)
from app.module.knowledge.repository.chunk_repository import (
    ChunkRepository,
)


class ReferenceChunkRepository(ChunkRepository):
    """The original, unoptimised cosine lane."""

    async def vector_candidates(
        self,
        embedding: Sequence[float],
        *,
        model: str,
        limit: int,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
        search: VectorSearchSettings = EXACT_SEARCH,
    ) -> list[VectorCandidate]:
        """Cosine over every row of the owner and model, in plain SQL (always exact)."""
        if limit <= 0:
            return []
        query = prepare_query(embedding, model)
        if query is None:
            return []
        kind_filter = "" if source_kinds is None else "AND source_kind = ANY(:kinds)"
        current_filter = "" if include_history else "AND is_current"
        rows = await self.session.execute(
            text(
                "SELECT id, source_kind, score FROM ("
                " SELECT id, source_kind, CASE WHEN vector_dims(embedding) = :dimension"
                " THEN -(embedding <#> CAST(:query AS halfvec)) END AS score"
                " FROM (SELECT id, source_kind, embedding FROM chunk"
                f" WHERE user_id = :user_id AND embedding IS NOT NULL"
                f" AND embedding_model = :model {kind_filter}"
                f" {current_filter}) AS scan"
                ") AS scored WHERE score IS NOT NULL"
                " ORDER BY score DESC, id LIMIT :limit"
            ),
            {
                "dimension": query.dimension,
                "model": query.model,
                "query": query.vector,
                "user_id": self.user_id,
                "kinds": list(source_kinds or ()),
                "limit": limit,
            },
        )
        return [
            VectorCandidate(chunk_id=int(chunk_id), source_kind=str(kind), score=float(score))
            for chunk_id, kind, score in rows.all()
        ]
