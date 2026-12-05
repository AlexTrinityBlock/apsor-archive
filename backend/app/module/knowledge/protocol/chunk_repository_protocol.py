"""Persistence contract for chunks, n-grams, and retrieval candidates."""

from collections.abc import Mapping, Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from app.module.knowledge.model.chunk_model import ChunkModel


class TextCandidate(BaseModel):
    """A BM25 candidate before hydration."""

    model_config = ConfigDict(frozen=True)

    chunk_id: int
    source_kind: str
    score: float


class VectorCandidate(BaseModel):
    """A cosine candidate before hydration."""

    model_config = ConfigDict(frozen=True)

    chunk_id: int
    source_kind: str
    score: float


class PageLocation(BaseModel):
    """Where one page of a source starts among its chunks.

    ``chunk_index`` is the lowest chunk whose page range covers the page, or
    ``None``; ``first_page`` / ``last_page`` are the source's known page span,
    both ``None`` when no chunk records a page.
    """

    model_config = ConfigDict(frozen=True)

    chunk_index: int | None
    first_page: int | None
    last_page: int | None


class ChunkRepositoryProtocol(Protocol):
    async def add(self, chunk: ChunkModel) -> ChunkModel: ...

    async def add_ngrams(self, chunk_id: int, frequencies: dict[str, int]) -> None: ...

    async def mark_source_not_current(self, source_kind: str, source_id: int) -> None: ...

    async def mark_sources_not_current(
        self,
        source_kind: str,
        source_ids: Sequence[int],
    ) -> None: ...

    async def mark_source_current(self, source_kind: str, source_id: int) -> None: ...

    async def mark_latest_source_current(self, source_kind: str, source_id: int) -> None: ...

    async def delete_source(self, source_kind: str, source_id: int) -> None: ...

    async def delete_staged(self, job_id: int, file_id: int | None = None) -> int: ...

    async def swap_staged_file_chunks(
        self,
        file_id: int,
        job_id: int,
        *,
        expected: int,
    ) -> int | None: ...

    async def source_ids_present(
        self,
        source_kind: str,
        source_ids: Sequence[int],
    ) -> set[int]: ...

    async def get_source_chunks(self, source_kind: str, source_id: int) -> list[ChunkModel]: ...

    async def clone_current_source(
        self,
        *,
        source_id: int,
        target_id: int,
    ) -> int: ...

    async def get_current_file_chunks(self, file_id: int) -> list[ChunkModel]: ...

    async def list_files_missing_context(
        self,
        *,
        after_file_id: int,
        limit: int,
    ) -> list[int]: ...

    async def replace_contextual_index(
        self,
        chunk_id: int,
        *,
        context: str,
        token_count: int,
        frequencies: dict[str, int],
        embedding: list[float] | None,
        embedding_model: str | None,
    ) -> None: ...

    async def get_ngram_frequencies(self, chunk_id: int) -> dict[str, int]: ...

    async def source_contents(
        self, source_kind: str, source_id: int
    ) -> list[tuple[int, int, str]]: ...

    async def char_ranges(
        self,
        source_kind: str,
        source_id: int,
    ) -> list[tuple[int, int | None, int | None, str]]: ...

    async def max_char_end(self, source_kind: str, source_id: int) -> int | None: ...

    async def fill_char_ranges(
        self,
        source_kind: str,
        source_id: int,
        ranges: Mapping[int, tuple[int, int]],
    ) -> int: ...

    async def get_chunk_window(
        self,
        source_kind: str,
        source_id: int,
        start_index: int,
        end_index: int,
    ) -> list[ChunkModel]: ...

    async def locate_page(
        self,
        source_kind: str,
        source_id: int,
        page: int,
    ) -> PageLocation: ...

    async def grep_source(
        self,
        source_kind: str,
        source_id: int,
        needles: Sequence[str],
        *,
        limit: int,
    ) -> list[ChunkModel]: ...

    async def get_by_ids(self, chunk_ids: Sequence[int]) -> list[ChunkModel]: ...

    async def text_candidates(
        self,
        terms: Sequence[str],
        *,
        candidate_limit: int,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
    ) -> list[TextCandidate]: ...

    async def bm25_for_chunk_ids(
        self,
        chunk_ids: Sequence[int],
        terms: Sequence[str],
        *,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
    ) -> list[TextCandidate]: ...

    async def vector_candidates(
        self,
        embedding: Sequence[float],
        *,
        limit: int,
        scan_limit: int,
        include_history: bool = False,
        source_kinds: Sequence[str] | None = None,
    ) -> list[VectorCandidate]: ...

    async def count_current(self) -> int: ...

    async def count_chunks(self) -> int: ...

    async def embedding_model_counts(
        self,
        *,
        include_history: bool = False,
    ) -> dict[str, int]: ...

    async def list_chunks_after(
        self,
        *,
        after_id: int,
        limit: int,
    ) -> list[ChunkModel]: ...

    async def list_pending_embeddings(
        self,
        *,
        after_id: int,
        limit: int,
        max_failures: int,
    ) -> list[ChunkModel]: ...

    async def count_pending_embeddings(self, *, max_failures: int) -> int: ...

    async def record_embedding_failure(self, chunk_ids: Sequence[int]) -> None: ...

    async def update_embedding(
        self,
        chunk_id: int,
        embedding: list[float],
        model: str,
    ) -> None: ...
