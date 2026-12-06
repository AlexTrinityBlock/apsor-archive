"""SQLAlchemy persistence for chunks and vector recall.

The repository is bound to one owner. Every chunk predicate includes that owner
*before* limits or scans, so a shared table never mixes two private archives.
Lexical scoring happens in memory over the recalled candidates
(``domain/candidate_bm25_domain.py``); no inverted index is stored.
"""

import math
from collections.abc import Mapping, Sequence

from pgvector.sqlalchemy import HALFVEC, VECTOR
from sqlalchemy import (
    Float,
    String,
    and_,
    bindparam,
    case,
    cast,
    delete,
    func,
    literal,
    null,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Select

from app.module.knowledge.domain.candidate_bm25_domain import (
    MIN_VECTOR_SIMILARITY,
)
from app.module.knowledge.domain.grep_domain import LIKE_ESCAPE, escape_like
from app.module.knowledge.domain.vector_recall_domain import (
    VectorQuery,
    prepare_query,
    recall_margin,
)
from app.module.knowledge.model.chunk_model import (
    AGENT_POOL_SOURCE_KINDS,
    SOURCE_FILE,
    ChunkModel,
)
from app.module.knowledge.protocol.chunk_repository_protocol import (
    PageLocation,
    VectorCandidate,
)


def _visibility(include_history: bool) -> list[ColumnElement[bool]]:
    """Rows a search may see: current rows, or every row that is not staged.

    ``include_history`` widens a search to superseded versions, but a row a
    file-index rebuild is still staging (``rebuild_job_id`` set) is never
    history and must never be returned.
    """
    if include_history:
        return [ChunkModel.rebuild_job_id.is_(None)]
    return [ChunkModel.is_current.is_(True)]


class ChunkRepository:
    """One inverted index and one vector table, scoped to one owner.

    ``user_id=None`` scopes the repository to the global story-memory chunks
    (``user_id IS NULL``; SQLAlchemy renders ``== None`` as ``IS NULL``). Only a
    root system session may write them; the archive never builds one.
    """

    def __init__(self, session: AsyncSession, user_id: int | None) -> None:
        self.session = session
        self.user_id = user_id

    async def add(self, chunk: ChunkModel) -> ChunkModel:
        chunk.user_id = self.user_id
        self.session.add(chunk)
        await self.session.flush()
        return chunk

    async def mark_source_not_current(self, source_kind: str, source_id: int) -> None:
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.is_current.is_(True),
            )
            .values(is_current=False)
        )

    async def mark_sources_not_current(
        self,
        source_kind: str,
        source_ids: Sequence[int],
    ) -> None:
        if not source_ids:
            return
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id.in_(source_ids),
                ChunkModel.is_current.is_(True),
            )
            .values(is_current=False)
        )

    async def mark_source_current(self, source_kind: str, source_id: int) -> None:
        """Publish the chunks of a staged file after its job succeeds."""
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .values(is_current=True, updated_at=func.now())
        )

    async def mark_latest_source_current(self, source_kind: str, source_id: int) -> None:
        """Make only the newest chunk of each ordinal of one source current again.

        A restore must not revive the chunks earlier edits replaced: an edit
        inserts a new chunk set and retires the old one, so the newest row per
        ``chunk_index`` is the indexed form of the source's current text.
        """
        newest = (
            select(func.max(ChunkModel.id))
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .group_by(ChunkModel.chunk_index)
        )
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.is_current.is_(False),
                ChunkModel.id.in_(newest),
            )
            .values(is_current=True, updated_at=func.now())
        )

    async def delete_source(self, source_kind: str, source_id: int) -> None:
        """Delete staged chunks after a failed ingestion."""
        await self.session.execute(
            delete(ChunkModel).where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
            )
        )

    async def delete_staged(self, job_id: int, file_id: int | None = None) -> int:
        """Delete rows a rebuild job staged (for one file, or all of them)."""
        staged = [
            ChunkModel.user_id == self.user_id,
            ChunkModel.rebuild_job_id == job_id,
            ChunkModel.source_kind == SOURCE_FILE,
        ]
        if file_id is not None:
            staged.append(ChunkModel.source_id == file_id)
        result = await self.session.execute(delete(ChunkModel).where(*staged))
        return int(getattr(result, "rowcount", 0) or 0)

    async def swap_staged_file_chunks(
        self,
        file_id: int,
        job_id: int,
        *,
        expected: int,
    ) -> int | None:
        """Replace a file's current chunks with the rows a rebuild staged.

        The old current rows are deleted rather than kept as
        history: they belong to the same file version, so keeping them would
        duplicate that version in superseded searches. The caller holds the
        file row lock and commits this together with the file's new profile.

        The swap runs only when exactly ``expected`` staged rows with the
        distinct indexes ``1..expected`` exist. Otherwise (a second worker that
        took over an expired lease deleted or duplicated rows) nothing is
        changed and ``None`` is returned: the old chunks hold the file's text,
        so they are never replaced by an incomplete set.
        """
        staged = [
            ChunkModel.user_id == self.user_id,
            ChunkModel.source_kind == SOURCE_FILE,
            ChunkModel.source_id == file_id,
            ChunkModel.rebuild_job_id == job_id,
        ]
        shape = (
            await self.session.execute(
                select(
                    func.count(ChunkModel.id),
                    func.count(func.distinct(ChunkModel.chunk_index)),
                    func.min(ChunkModel.chunk_index),
                    func.max(ChunkModel.chunk_index),
                ).where(*staged)
            )
        ).one()
        if expected <= 0 or tuple(shape) != (expected, expected, 1, expected):
            return None
        current = [
            ChunkModel.user_id == self.user_id,
            ChunkModel.source_kind == SOURCE_FILE,
            ChunkModel.source_id == file_id,
            ChunkModel.is_current.is_(True),
        ]
        await self.session.execute(delete(ChunkModel).where(*current))
        result = await self.session.execute(
            update(ChunkModel)
            .where(*staged)
            .values(is_current=True, rebuild_job_id=None, updated_at=func.now())
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def source_ids_present(
        self,
        source_kind: str,
        source_ids: Sequence[int],
    ) -> set[int]:
        """Return which source ids already have at least one chunk row.

        Both current and non-current rows count: a deleted conversation is
        marked non-current instead of being re-indexed on the next pass.
        """
        unique_ids = list(dict.fromkeys(int(source_id) for source_id in source_ids))
        if not unique_ids:
            return set()
        statement = select(ChunkModel.source_id).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.source_kind == source_kind,
            ChunkModel.source_id.in_(unique_ids),
        )
        return {int(source_id) for source_id in (await self.session.execute(statement)).scalars()}

    async def get_source_chunks(self, source_kind: str, source_id: int) -> list[ChunkModel]:
        statement = (
            select(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .order_by(ChunkModel.chunk_index)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def clone_current_source(
        self,
        *,
        source_id: int,
        target_id: int,
    ) -> int:
        """Clone current file chunks and embeddings to a new file id.

        A folder copy reuses this path so identical content never calls the
        embedding provider again. Historical chunks stay on the source only.
        """
        source_chunks = await self.get_source_chunks(SOURCE_FILE, source_id)
        cloned = 0
        for chunk in source_chunks:
            if not chunk.is_current:
                continue
            await self.add(
                ChunkModel(
                    user_id=self.user_id,
                    source_kind=SOURCE_FILE,
                    source_id=target_id,
                    chunk_index=chunk.chunk_index,
                    content=chunk.content,
                    context=chunk.context,
                    char_count=chunk.char_count,
                    token_count=chunk.token_count,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    embedding=list(chunk.embedding) if chunk.embedding is not None else None,
                    embedding_model=chunk.embedding_model,
                    is_current=True,
                )
            )
            cloned += 1
        return cloned

    async def get_current_file_chunks(self, file_id: int) -> list[ChunkModel]:
        """Return a file's current chunks in order, without loading vectors."""
        statement = (
            select(ChunkModel)
            .options(defer(ChunkModel.embedding, raiseload=True))
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == SOURCE_FILE,
                ChunkModel.source_id == file_id,
                ChunkModel.is_current.is_(True),
            )
            .order_by(ChunkModel.chunk_index)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def list_files_missing_context(
        self,
        *,
        after_file_id: int,
        limit: int,
    ) -> list[int]:
        """List this owner's file ids with a current chunk lacking context."""
        statement = (
            select(ChunkModel.source_id)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == SOURCE_FILE,
                ChunkModel.is_current.is_(True),
                ChunkModel.context.is_(None),
                ChunkModel.source_id > after_file_id,
            )
            .group_by(ChunkModel.source_id)
            .order_by(ChunkModel.source_id)
            .limit(limit)
        )
        return [int(value) for value in (await self.session.execute(statement)).scalars()]

    async def replace_contextual_index(
        self,
        chunk_id: int,
        *,
        context: str,
        token_count: int,
        embedding: list[float] | None,
        embedding_model: str | None,
    ) -> None:
        """Store a file chunk's context and its new vector.

        ``content`` is left untouched. A ``None`` embedding marks the chunk
        pending so the embedding backfill re-embeds it with the context; the
        previous plain-text vector is never kept beside a new context.
        """
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id == chunk_id,
                ChunkModel.source_kind == SOURCE_FILE,
            )
            .values(
                context=context,
                token_count=token_count,
                embedding=embedding,
                embedding_model=embedding_model,
                embedding_failures=0,
                updated_at=func.now(),
            )
        )

    async def get_chunk_window(
        self,
        source_kind: str,
        source_id: int,
        start_index: int,
        end_index: int,
    ) -> list[ChunkModel]:
        statement = (
            select(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.chunk_index >= start_index,
                ChunkModel.chunk_index <= end_index,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .order_by(ChunkModel.chunk_index)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def source_contents(
        self,
        source_kind: str,
        source_id: int,
    ) -> list[tuple[int, int, str]]:
        """Return one source's ``(chunk_id, chunk_index, content)`` rows in order.

        Only those columns are read (never a vector), and a staged rebuild
        row is never one of them, like a chunk window. Used to derive the
        character ranges of chunks stored before ranges were recorded.
        """
        statement = (
            select(ChunkModel.id, ChunkModel.chunk_index, ChunkModel.content)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .order_by(ChunkModel.chunk_index, ChunkModel.id)
        )
        rows = (await self.session.execute(statement)).all()
        return [(int(chunk_id), int(index), str(content)) for chunk_id, index, content in rows]

    async def fill_char_ranges(
        self,
        source_kind: str,
        source_id: int,
        ranges: Mapping[int, tuple[int, int]],
    ) -> int:
        """Write ``{chunk_id: (start, end)}`` into those rows if they have no range yet.

        Rows are matched by id, the rows the ranges were derived from: an
        index rebuild that re-cut the source meanwhile inserted new rows, so
        a range is never written onto a chunk it was not computed for. A row
        that already records a range, and a staged rebuild row, is never
        changed, so a repeated or concurrent backfill is harmless.
        """
        filled = 0
        for chunk_id, (start, end) in ranges.items():
            result = await self.session.execute(
                update(ChunkModel)
                .where(
                    ChunkModel.id == chunk_id,
                    ChunkModel.user_id == self.user_id,
                    ChunkModel.source_kind == source_kind,
                    ChunkModel.source_id == source_id,
                    ChunkModel.char_start.is_(None),
                    ChunkModel.rebuild_job_id.is_(None),
                )
                .values(char_start=start, char_end=end)
                .execution_options(synchronize_session=False)
            )
            filled += int(getattr(result, "rowcount", 0) or 0)
        return filled

    async def char_ranges(
        self,
        source_kind: str,
        source_id: int,
    ) -> list[tuple[int, int | None, int | None, str]]:
        """One source's ``(chunk_index, char_start, char_end, content)`` rows in order.

        The content lets a caller check a range against the text it names
        (``verbatim_slice``); a staged rebuild row is never one of them, like
        a chunk window.
        """
        statement = (
            select(
                ChunkModel.chunk_index,
                ChunkModel.char_start,
                ChunkModel.char_end,
                ChunkModel.content,
            )
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .order_by(ChunkModel.chunk_index)
        )
        rows = (await self.session.execute(statement)).all()
        return [(int(index), start, end, content) for index, start, end, content in rows]

    async def max_char_end(self, source_kind: str, source_id: int) -> int | None:
        """The largest stored ``char_end`` of one source: its text's length."""
        statement = select(func.max(ChunkModel.char_end)).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.source_kind == source_kind,
            ChunkModel.source_id == source_id,
            ChunkModel.rebuild_job_id.is_(None),
        )
        value = (await self.session.execute(statement)).scalar_one_or_none()
        return int(value) if value is not None else None

    async def locate_page(
        self,
        source_kind: str,
        source_id: int,
        page: int,
    ) -> PageLocation:
        """Find the first chunk of one source that covers ``page``.

        One aggregate over the same rows a chunk window reads (this owner,
        never a staged rebuild row) returns the lowest covering chunk index and
        the source's known page span, so a miss can say which pages exist.
        """
        covers = and_(ChunkModel.page_start <= page, ChunkModel.page_end >= page)
        statement = select(
            func.min(ChunkModel.chunk_index).filter(covers),
            func.min(ChunkModel.page_start),
            func.max(ChunkModel.page_end),
        ).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.source_kind == source_kind,
            ChunkModel.source_id == source_id,
            ChunkModel.rebuild_job_id.is_(None),
        )
        chunk_index, first_page, last_page = (await self.session.execute(statement)).one()
        return PageLocation(
            chunk_index=chunk_index,
            first_page=first_page,
            last_page=last_page,
        )

    async def grep_source(
        self,
        source_kind: str,
        source_id: int,
        needles: Sequence[str],
        *,
        limit: int,
    ) -> list[ChunkModel]:
        """Return one source's chunks containing any of ``needles``.

        Each needle is a literal, case-insensitive substring: ``%``, ``_``, and
        the escape character are escaped, and every pattern is a bound
        parameter of one ``ILIKE ... OR ILIKE ...`` predicate, so a model can
        neither inject SQL nor turn a term into a wildcard. The
        ``(user_id, source_kind, source_id)`` index narrows the scan to one
        file's chunks; RLS still applies. At most ``limit`` rows come back, in
        chunk order.
        """
        if not needles:
            return []
        matches = or_(
            *(
                ChunkModel.content.ilike("%" + escape_like(needle) + "%", escape=LIKE_ESCAPE)
                for needle in needles
            )
        )
        statement = (
            select(ChunkModel)
            .options(defer(ChunkModel.embedding, raiseload=True))
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == source_kind,
                ChunkModel.source_id == source_id,
                ChunkModel.rebuild_job_id.is_(None),
                matches,
            )
            .order_by(ChunkModel.chunk_index)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def get_by_ids(self, chunk_ids: Sequence[int]) -> list[ChunkModel]:
        if not chunk_ids:
            return []
        # Hydration needs text and source fields only. Leaving the vector out
        # avoids printing and parsing every number of every hit.
        statement = (
            select(ChunkModel)
            .options(defer(ChunkModel.embedding, raiseload=True))
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id.in_(chunk_ids),
            )
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def count_current(self) -> int:
        """Count this owner's current archive chunks (never the agent pool)."""
        statement = select(func.count(ChunkModel.id)).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.is_current.is_(True),
            ChunkModel.source_kind.not_in(AGENT_POOL_SOURCE_KINDS),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def count_chunks(self) -> int:
        """Count every chunk owned by this account, including history."""
        return await self._count_chunks(include_history=True)

    async def embedding_model_counts(
        self,
        *,
        include_history: bool = False,
    ) -> dict[str, int]:
        statement = select(ChunkModel.embedding_model, func.count(ChunkModel.id)).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.embedding.is_not(None),
        )
        statement = statement.where(*_visibility(include_history))
        statement = statement.group_by(ChunkModel.embedding_model)
        return {
            str(model or "unknown"): int(count)
            for model, count in (await self.session.execute(statement)).all()
        }

    async def list_chunks_after(
        self,
        *,
        after_id: int,
        limit: int,
    ) -> list[ChunkModel]:
        """List one owner's chunks after an id, current and historical.

        Keyset pagination is used by embedding reindex so concurrent
        soft-deletes or version changes cannot shift an offset and skip rows.
        The owner predicate is part of the statement; another account's chunks
        can never enter the batch.
        """
        statement = (
            select(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id > after_id,
            )
            .order_by(ChunkModel.id)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def update_embedding(
        self,
        chunk_id: int,
        embedding: list[float],
        model: str,
    ) -> None:
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id == chunk_id,
            )
            .values(embedding=embedding, embedding_model=model, updated_at=func.now())
        )

    async def list_pending_embeddings(
        self,
        *,
        after_id: int,
        limit: int,
        max_failures: int,
    ) -> list[ChunkModel]:
        """List this owner's chunks still waiting for a vector, by id.

        Pending means ``embedding IS NULL`` with fewer than ``max_failures``
        text-specific failures. Current and historical rows both qualify because
        ``include_history`` searches reach both. Keyset pagination keeps a
        concurrent insert or soft-delete from shifting the batch.
        """
        statement = (
            select(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id > after_id,
                ChunkModel.embedding.is_(None),
                ChunkModel.embedding_failures < max_failures,
                ChunkModel.rebuild_job_id.is_(None),
            )
            .order_by(ChunkModel.id)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def count_pending_embeddings(self, *, max_failures: int) -> int:
        """Count this owner's chunks still waiting for a vector."""
        statement = select(func.count(ChunkModel.id)).where(
            ChunkModel.user_id == self.user_id,
            ChunkModel.embedding.is_(None),
            ChunkModel.embedding_failures < max_failures,
            ChunkModel.rebuild_job_id.is_(None),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def record_embedding_failure(self, chunk_ids: Sequence[int]) -> None:
        """Count one text-specific embedding failure on each given chunk."""
        if not chunk_ids:
            return
        await self.session.execute(
            update(ChunkModel)
            .where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.id.in_(tuple(chunk_ids)),
                ChunkModel.embedding.is_(None),
            )
            .values(
                embedding_failures=ChunkModel.embedding_failures + 1,
                updated_at=func.now(),
            )
        )

    @staticmethod
    def _source_filters(
        source_kinds: Sequence[str] | None,
    ) -> list[ColumnElement[bool]]:
        """Return the optional source-kind predicate for one retrieval lane."""
        if not source_kinds:
            return []
        return [ChunkModel.source_kind.in_(tuple(source_kinds))]

    async def _count_chunks(
        self,
        include_history: bool,
        source_kinds: Sequence[str] | None = None,
    ) -> int:
        statement = select(func.count(ChunkModel.id)).where(
            ChunkModel.user_id == self.user_id,
            *self._source_filters(source_kinds),
        )
        statement = statement.where(*_visibility(include_history))
        return int((await self.session.execute(statement)).scalar_one())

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
        """Return the exact top float32 cosine candidates of one owner's vectors.

        A candidate must score strictly above ``min_similarity``. Vector-first
        search passes ``NO_SIMILARITY_FLOOR`` so its in-memory BM25 can still
        rescue a weak cosine match that contains the query words.

        One statement, on this session (so the owner's RLS context applies)
        and without an approximate index. The scan covers the owner's
        matching rows in ``id`` order up to ``scan_limit`` and scores each
        one on its fp16 ``embedding_half`` copy. A provably lossless shortlist
        (proof in ``vector_recall_domain``) is then scored exactly on the
        float32 ``embedding`` and ranked by score, then ``id``. The result
        equals scoring the whole scan exactly (``_ranked_vector_scores`` is
        the scoring rule of record).
        """
        if limit <= 0:
            return []
        query = prepare_query(embedding)
        if query is None:
            return []
        scan_filters = self._vector_scan_filters(include_history, source_kinds)
        if query.probe is None:
            # No safe approximation of this query: score the whole scan exactly.
            whole_scan = (
                select(ChunkModel.id).where(*scan_filters).order_by(ChunkModel.id).limit(scan_limit)
            )
            return await self._vector_results(
                self._ranked_vector_scores(whole_scan, query, limit, min_similarity)
            )
        probe = select(cast(bindparam("probe", query.probe, type_=String), HALFVEC()))
        unsafe = ChunkModel.embedding_half.is_(None)
        approximate = case(
            (
                func.vector_dims(ChunkModel.embedding_half) == query.dimension,
                1.0
                - ChunkModel.embedding_half.op("<=>", return_type=Float)(probe.scalar_subquery()),
            ),
            else_=null(),
        )
        scan = (
            select(
                ChunkModel.id.label("id"),
                unsafe.label("unsafe"),
                approximate.label("approximate"),
            )
            .where(*scan_filters)
            .order_by(ChunkModel.id)
            .limit(scan_limit)
            .cte("vector_scan")
        )
        margin = recall_margin(query.dimension)
        lower = min_similarity - margin
        kth = (
            select(scan.c.approximate)
            .where(scan.c.unsafe.is_(False), scan.c.approximate > lower)
            .order_by(scan.c.approximate.desc())
            .offset(limit - 1)
            .limit(1)
            .scalar_subquery()
        )
        threshold = func.coalesce(kth - 2.0 * margin, lower)
        shortlisted = (
            select(scan.c.id)
            .where(
                or_(
                    scan.c.unsafe,
                    and_(scan.c.approximate > lower, scan.c.approximate >= threshold),
                )
            )
            .cte("vector_shortlist")
        )
        return await self._vector_results(
            self._ranked_vector_scores(select(shortlisted.c.id), query, limit, min_similarity)
        )

    async def _vector_results(self, statement: Select[int, str, float]) -> list[VectorCandidate]:
        rows = await self.session.execute(statement)
        return [
            VectorCandidate(chunk_id=int(chunk_id), source_kind=str(kind), score=float(score))
            for chunk_id, kind, score in rows.all()
        ]

    def _vector_scan_filters(
        self,
        include_history: bool,
        source_kinds: Sequence[str] | None,
    ) -> list[ColumnElement[bool]]:
        """The predicates of one recall scan; the owner filter comes first."""
        filters: list[ColumnElement[bool]] = [
            ChunkModel.user_id == self.user_id,
            ChunkModel.embedding.is_not(None),
            *self._source_filters(source_kinds),
        ]
        filters.extend(_visibility(include_history))
        return filters

    def _ranked_vector_scores(
        self,
        rows: Select[int],
        query: VectorQuery,
        limit: int,
        min_similarity: float = MIN_VECTOR_SIMILARITY,
    ) -> Select[int, str, float]:
        """Score ``rows`` exactly on ``embedding`` and rank them.

        The scoring rule of record: ``1 - (embedding <=> query)`` in float32,
        rows of another dimension and NaN scores (zero vectors) never score, a
        score must exceed the floor, and ties keep ``id`` order.
        """
        vector = select(cast(bindparam("query", query.vector, type_=String), VECTOR()))
        score = case(
            (
                func.vector_dims(ChunkModel.embedding) == query.dimension,
                1.0 - ChunkModel.embedding.cosine_distance(vector.scalar_subquery()),
            ),
            else_=null(),
        )
        candidates = rows.subquery("vector_rows")
        # MATERIALIZED fences the score: the floor filter below cannot be
        # pushed into a scan of the whole table, so ``<=>`` runs on the given
        # rows only.
        scored = (
            select(ChunkModel.id, ChunkModel.source_kind, score.label("score"))
            .select_from(candidates.join(ChunkModel, ChunkModel.id == candidates.c.id))
            .where(ChunkModel.user_id == self.user_id)
            .cte("vector_scored")
            .prefix_with("MATERIALIZED")
        )
        return (
            select(scored.c.id, scored.c.source_kind, scored.c.score)
            .where(
                scored.c.score > min_similarity,
                scored.c.score != literal(math.nan, Float),
            )
            .order_by(scored.c.score.desc(), scored.c.id)
            .limit(limit)
        )
