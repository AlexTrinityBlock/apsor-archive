"""The pre-optimisation retrieval queries, kept verbatim as a test oracle.

``ReferenceChunkRepository`` overrides the BM25 and vector lanes of the
production repository with the original implementations: separate count,
average, document-frequency, candidate, term, and length queries, and a Python
cosine over every scanned JSONB vector. Search equivalence tests compare the
optimised path against it on the same database.
"""

import math
from collections.abc import Sequence

from sqlalchemy import func, select

from app.module.knowledge.model.chunk_model import ChunkModel
from app.module.knowledge.model.ngram_model import ChunkNgramModel
from app.module.knowledge.protocol.chunk_repository_protocol import (
    TextCandidate,
    VectorCandidate,
)
from app.module.knowledge.repository.chunk_repository import (
    MIN_VECTOR_SIMILARITY,
    ChunkRepository,
)


class ReferenceChunkRepository(ChunkRepository):
    """The original, unoptimised BM25 and cosine lanes."""

    async def _reference_corpus_stats(
        self,
        unique_terms: Sequence[str],
        *,
        include_history: bool,
        source_kinds: Sequence[str] | None,
    ) -> tuple[int, float, dict[str, int]]:
        total_chunks = await self._count_chunks(include_history, source_kinds)
        if total_chunks == 0:
            return 0, 1.0, {}

        current_filter = [] if include_history else [ChunkModel.is_current.is_(True)]
        source_filter = self._source_filters(source_kinds)
        average_length_row = await self.session.execute(
            select(func.coalesce(func.avg(ChunkModel.token_count), 0.0)).where(
                ChunkModel.user_id == self.user_id,
                *current_filter,
                *source_filter,
            )
        )
        average_length = float(average_length_row.scalar_one()) or 1.0

        frequency_rows = await self.session.execute(
            select(
                ChunkNgramModel.gram,
                func.count(func.distinct(ChunkNgramModel.chunk_id)),
            )
            .join(ChunkModel, ChunkNgramModel.chunk_id == ChunkModel.id)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkNgramModel.user_id == self.user_id,
                *current_filter,
                *source_filter,
                ChunkNgramModel.gram.in_(unique_terms),
            )
            .group_by(ChunkNgramModel.gram)
        )
        document_frequency = {str(gram): int(count) for gram, count in frequency_rows.all()}
        return total_chunks, average_length, document_frequency

    async def _reference_terms(
        self,
        candidate_ids: Sequence[int],
        unique_terms: Sequence[str],
    ) -> dict[int, dict[str, int]]:
        term_rows = await self.session.execute(
            select(
                ChunkNgramModel.chunk_id,
                ChunkNgramModel.gram,
                ChunkNgramModel.term_frequency,
            ).where(
                ChunkNgramModel.user_id == self.user_id,
                ChunkNgramModel.chunk_id.in_(candidate_ids),
                ChunkNgramModel.gram.in_(unique_terms),
            )
        )
        terms_by_chunk: dict[int, dict[str, int]] = {}
        for chunk_id, gram, frequency in term_rows.all():
            terms_by_chunk.setdefault(int(chunk_id), {})[str(gram)] = int(frequency)
        return terms_by_chunk

    async def _reference_lengths(self, candidate_ids: Sequence[int]) -> dict[int, int]:
        length_rows = await self.session.execute(
            select(ChunkModel.id, ChunkModel.token_count).where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id.in_(candidate_ids),
            )
        )
        return {int(chunk_id): int(length) for chunk_id, length in length_rows.all()}

    async def text_candidates(
        self,
        terms: Sequence[str],
        *,
        candidate_limit: int,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
    ) -> list[TextCandidate]:
        unique_terms = list(dict.fromkeys(terms))
        if not unique_terms or candidate_limit <= 0:
            return []

        total_chunks, average_length, document_frequency = await self._reference_corpus_stats(
            unique_terms,
            include_history=include_history,
            source_kinds=source_kinds,
        )
        if total_chunks == 0:
            return []

        current_filter = [] if include_history else [ChunkModel.is_current.is_(True)]
        candidate_rows = await self.session.execute(
            select(ChunkNgramModel.chunk_id, ChunkModel.source_kind)
            .join(ChunkModel, ChunkNgramModel.chunk_id == ChunkModel.id)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkNgramModel.user_id == self.user_id,
                *current_filter,
                *self._source_filters(source_kinds),
                ChunkNgramModel.gram.in_(unique_terms),
            )
            .group_by(ChunkNgramModel.chunk_id, ChunkModel.source_kind)
            .order_by(func.sum(ChunkNgramModel.term_frequency).desc())
            .limit(candidate_limit)
        )
        candidate_kinds: dict[int, str] = {}
        for chunk_id, source_kind in candidate_rows.all():
            candidate_kinds[int(chunk_id)] = str(source_kind)
        candidate_ids = list(candidate_kinds)
        if not candidate_ids:
            return []

        terms_by_chunk = await self._reference_terms(candidate_ids, unique_terms)
        lengths = await self._reference_lengths(candidate_ids)
        return self._bm25_scores(
            total_chunks=total_chunks,
            average_length=average_length,
            document_frequency=document_frequency,
            terms_by_chunk=terms_by_chunk,
            lengths=lengths,
            candidate_kinds=candidate_kinds,
            include_zero=False,
        )[:candidate_limit]

    async def bm25_for_chunk_ids(
        self,
        chunk_ids: Sequence[int],
        terms: Sequence[str],
        *,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
    ) -> list[TextCandidate]:
        unique_ids = list(dict.fromkeys(int(chunk_id) for chunk_id in chunk_ids))
        unique_terms = list(dict.fromkeys(terms))
        if not unique_ids or not unique_terms:
            return []

        total_chunks, average_length, document_frequency = await self._reference_corpus_stats(
            unique_terms,
            include_history=include_history,
            source_kinds=source_kinds,
        )
        if total_chunks == 0:
            return []

        current_filter = [] if include_history else [ChunkModel.is_current.is_(True)]
        candidate_rows = await self.session.execute(
            select(ChunkModel.id, ChunkModel.source_kind).where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id.in_(unique_ids),
                *current_filter,
                *self._source_filters(source_kinds),
            )
        )
        candidate_kinds = {
            int(chunk_id): str(source_kind) for chunk_id, source_kind in candidate_rows.all()
        }
        if not candidate_kinds:
            return []

        terms_by_chunk = await self._reference_terms(list(candidate_kinds), unique_terms)
        lengths = await self._reference_lengths(list(candidate_kinds))
        return self._bm25_scores(
            total_chunks=total_chunks,
            average_length=average_length,
            document_frequency=document_frequency,
            terms_by_chunk=terms_by_chunk,
            lengths=lengths,
            candidate_kinds=candidate_kinds,
            include_zero=True,
        )

    async def vector_candidates(
        self,
        embedding: Sequence[float],
        *,
        limit: int,
        scan_limit: int,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
    ) -> list[VectorCandidate]:
        if not embedding or limit <= 0:
            return []
        statement = select(
            ChunkModel.id,
            ChunkModel.source_kind,
            ChunkModel.embedding,
        ).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.embedding.is_not(None),
            *self._source_filters(source_kinds),
        )
        if not include_history:
            statement = statement.where(ChunkModel.is_current.is_(True))
        rows = await self.session.execute(statement.limit(scan_limit))
        query = [float(value) for value in embedding]
        query_norm = math.sqrt(sum(value * value for value in query))
        if query_norm == 0:
            return []

        scored: list[VectorCandidate] = []
        for chunk_id, source_kind, raw in rows.all():
            if not isinstance(raw, list) or len(raw) != len(query):
                continue
            vector = [float(value) for value in raw]
            vector_norm = math.sqrt(sum(value * value for value in vector))
            if vector_norm == 0:
                continue
            dot = sum(left * right for left, right in zip(query, vector, strict=True))
            score = dot / (query_norm * vector_norm)
            if score <= MIN_VECTOR_SIMILARITY:
                continue
            scored.append(
                VectorCandidate(
                    chunk_id=int(chunk_id),
                    source_kind=str(source_kind),
                    score=score,
                )
            )
        scored.sort(key=lambda candidate: candidate.score, reverse=True)
        return scored[:limit]
