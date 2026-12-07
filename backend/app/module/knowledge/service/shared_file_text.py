"""The text of one file shared with the caller, read like an own file.

A recipient's ``read_file`` uses the same coordinates as an owner's: one
contiguous slice of the file's text by ``offset``, from a chunk, or from a
page, and a grep placed in that same text. The text is rebuilt from the
shared file's current chunks (``file_text_domain.build_file_text`` without
an original), so it is never ``verbatim``: the recipient never reads the
owner's stored bytes this way, and never a chunk's ``context`` or vector.

The methods take the same arguments as ``FileService.read_text``,
``locate_page``, and ``grep_text``, so one renderer serves both.
"""

from dataclasses import dataclass

from app.module.knowledge.domain.chunk_range_domain import verbatim_snippet
from app.module.knowledge.domain.file_text_domain import FileText
from app.module.knowledge.exception.domain_error import (
    FileRecordNotFoundError,
    InvalidChunkWindowError,
)
from app.module.knowledge.protocol.file_share_repository_protocol import SharedFileChunk
from app.module.knowledge.schema.file_schema import (
    ChunkGrepHitSchema,
    FileGrepSchema,
    FilePageLocationSchema,
    FileTextReadSchema,
)
from app.module.knowledge.schema.share_schema import SharedSearchOriginSchema
from app.module.knowledge.service.file_service import file_text_read
from app.shared.text_grep import GREP_SNIPPET_CHARS, grep_hit, parse_grep_terms


@dataclass(frozen=True)
class SharedFileText:
    """One shared file's text, its chunk rows, and where it is shared from.

    ``raw_file_path`` is the recipient's path (relative to the shared root);
    the owner's path never appears.
    """

    file_id: int
    raw_file_path: str
    file_name: str
    total_chunks: int
    file_text: FileText
    rows: tuple[SharedFileChunk, ...]
    shared: SharedSearchOriginSchema

    def _check(self, file_id: int) -> None:
        if file_id != self.file_id:
            raise FileRecordNotFoundError(file_id)

    async def read_text(
        self,
        file_id: int,
        *,
        offset: int | None = None,
        chunk: int | None = None,
        length: int,
    ) -> FileTextReadSchema:
        """One slice of the text, exactly as ``FileService.read_text`` places it."""
        self._check(file_id)
        if (offset is None) == (chunk is None):
            raise InvalidChunkWindowError("Pass exactly one of offset and chunk.")
        return file_text_read(
            file_id=self.file_id,
            raw_file_path=self.raw_file_path,
            file_name=self.file_name,
            file_text=self.file_text,
            total_chunks=self.total_chunks,
            indexed=True,
            offset=offset,
            chunk=chunk,
            length=length,
        )

    async def locate_page(self, file_id: int, page: int) -> FilePageLocationSchema:
        """The lowest chunk covering ``page`` and the file's page span."""
        self._check(file_id)
        if page < 1:
            raise InvalidChunkWindowError("page must be at least 1.")
        covering = [
            row.chunk_index
            for row in self.rows
            if row.page_start is not None
            and row.page_end is not None
            and row.page_start <= page <= row.page_end
        ]
        starts = [row.page_start for row in self.rows if row.page_start is not None]
        ends = [row.page_end for row in self.rows if row.page_end is not None]
        return FilePageLocationSchema(
            file_id=self.file_id,
            page=page,
            chunk=min(covering) if covering else None,
            first_page=min(starts) if starts else None,
            last_page=max(ends) if ends else None,
        )

    async def grep_text(
        self,
        file_id: int,
        *,
        query: str,
        limit: int,
        snippet_chars: int = GREP_SNIPPET_CHARS,
    ) -> FileGrepSchema:
        """The chunks containing any term, placed in the text like ``grep_text``.

        The same literal, case-insensitive rule as the owner's grep, in chunk
        order, ``limit`` matches at most with an exact ``has_more``.
        """
        self._check(file_id)
        terms = parse_grep_terms(query)
        if not terms:
            raise InvalidChunkWindowError("grep needs at least one term of two or more characters.")
        seen: set[int] = set()
        found: list[SharedFileChunk] = []
        for row in self.rows:
            if row.chunk_index in seen:
                continue
            seen.add(row.chunk_index)
            if grep_hit(row.content, terms)[1] > 0:
                found.append(row)
        return FileGrepSchema(
            file_id=self.file_id,
            raw_file_path=self.raw_file_path,
            file_name=self.file_name,
            total_chunks=self.total_chunks,
            query=query.strip(),
            terms=terms,
            matches=[self._hit(row, terms, snippet_chars) for row in found[:limit]],
            has_more=len(found) > limit,
            total_chars=len(self.file_text.text),
            indexed=True,
            verbatim=False,
        )

    def _hit(
        self, row: SharedFileChunk, terms: list[str], snippet_chars: int
    ) -> ChunkGrepHitSchema:
        snippet, count, hit_terms = grep_hit(row.content, terms, snippet_chars)
        span = self.file_text.chunk_span(row.chunk_index)
        if span is None:
            return ChunkGrepHitSchema(
                chunk=row.chunk_index,
                snippet=snippet,
                match_count=count,
                terms=hit_terms,
                page_start=row.page_start,
                page_end=row.page_end,
            )
        snippet, start, end = verbatim_snippet(
            self.file_text.text, span.start, span.end, hit_terms or terms, snippet_chars
        )
        return ChunkGrepHitSchema(
            chunk=row.chunk_index,
            snippet=snippet,
            match_count=count,
            terms=hit_terms,
            snippet_char_start=start,
            snippet_char_end=end,
            page_start=row.page_start,
            page_end=row.page_end,
            char_start=span.start,
            char_end=span.end,
        )


__all__ = ["SharedFileText"]
