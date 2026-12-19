"""SQLAlchemy persistence for the paper basket.

Every repository instance is bound to one owner and every statement repeats
``user_id = :user_id``; RLS (``trash_entry_owner``, ``file_owner``) is the
defense-in-depth layer. The queries here only read and delete; the decisions
(what to restore where, what may be purged) live in ``TrashService``.
"""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CTE,
    ColumnElement,
    String,
    and_,
    case,
    column,
    delete,
    func,
    literal,
    or_,
    select,
    table,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction

from app.module.knowledge.domain.trash_domain import (
    TrashKeyValue,
    TrashTableCursor,
    directory_prefix,
)
from app.module.knowledge.model.chunk_model import SOURCE_FILE, ChunkModel
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.ingest_job_model import (
    INGEST_ACTIVE_STATUSES,
    FileIngestJobModel,
)
from app.module.knowledge.model.trash_entry_model import (
    DELETED_BY_AGENT,
    TRASH_KIND_FILE,
    TRASH_KIND_FOLDER,
    TrashEntryModel,
)

# A lightweight view of the agent slice's conversation table: only the title
# of a conversation the agent deleted something in. No ORM model is imported.
_conversation = table(
    "agent_conversation",
    column("id"),
    column("user_id"),
    column("title"),
    column("deleted_at"),
)


class TrashRepository:
    """Queries over one owner's basket entries and the deleted file rows they hold."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def add(self, entry: TrashEntryModel) -> TrashEntryModel:
        entry.user_id = self.user_id
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def flush(self) -> None:
        await self.session.flush()

    def savepoint(self) -> AbstractAsyncContextManager[AsyncSessionTransaction]:
        """A SAVEPOINT: a failed restore attempt rolls back without the transaction."""
        return self.session.begin_nested()

    async def get(self, entry_id: int, *, for_update: bool = False) -> TrashEntryModel | None:
        statement = select(TrashEntryModel).where(
            TrashEntryModel.id == entry_id,
            TrashEntryModel.user_id == self.user_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_by_ids(self, entry_ids: Sequence[int]) -> list[TrashEntryModel]:
        if not entry_ids:
            return []
        statement = select(TrashEntryModel).where(
            TrashEntryModel.user_id == self.user_id,
            TrashEntryModel.id.in_(entry_ids),
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def delete_entries(self, entry_ids: Sequence[int]) -> None:
        if not entry_ids:
            return
        await self.session.execute(
            delete(TrashEntryModel).where(
                TrashEntryModel.user_id == self.user_id,
                TrashEntryModel.id.in_(entry_ids),
            )
        )

    async def list_page(
        self,
        *,
        parent_path: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[TrashEntryModel]:
        """Entries newest first, optionally only those whose parent is ``parent_path``."""
        statement = select(TrashEntryModel).where(TrashEntryModel.user_id == self.user_id)
        if parent_path is not None:
            statement = statement.where(TrashEntryModel.parent_path == parent_path)
        if before_id is not None:
            statement = statement.where(TrashEntryModel.id < before_id)
        statement = statement.order_by(TrashEntryModel.id.desc()).limit(limit)
        return list((await self.session.execute(statement)).scalars().all())

    async def table_page(
        self,
        *,
        sort: str,
        order: str,
        after: TrashTableCursor | None,
        limit: int,
    ) -> list[tuple[TrashEntryModel, tuple[TrashKeyValue, ...]]]:
        """One keyset page of the basket table, with each row's sort key values.

        Every key, then ``id``, runs in the same direction, so one row
        comparison against the previous page's last row gives pages without
        duplicates or gaps. The key values come from SQL (``lower()`` included)
        so the next cursor compares exactly like the ORDER BY.
        """
        # A file entry's own file (mime type and extension) for the type sort.
        entry_file = (
            select(FileModel.mime_type, FileModel.extension)
            .where(
                FileModel.user_id == TrashEntryModel.user_id,
                FileModel.trash_entry_id == TrashEntryModel.id,
                TrashEntryModel.kind == TRASH_KIND_FILE,
            )
            .order_by(FileModel.id)
            .limit(1)
            .lateral("entry_file")
        )
        name = func.lower(TrashEntryModel.name)
        # SQL expressions and mapped columns alike, each with a ``.type``.
        keys: list[Any]
        if sort == "name":
            keys = [name]
        elif sort == "original_location":
            keys = [func.lower(TrashEntryModel.parent_path), name]
        elif sort == "size":
            keys = [TrashEntryModel.size_bytes]
        elif sort == "type":
            keys = [
                case((TrashEntryModel.kind == TRASH_KIND_FOLDER, 0), else_=1),
                func.coalesce(func.lower(entry_file.c.mime_type), ""),
                func.coalesce(func.lower(entry_file.c.extension), ""),
                name,
            ]
        elif sort == "modified_at":
            keys = [TrashEntryModel.modified_at]
        else:
            keys = [TrashEntryModel.deleted_at]
        labelled = [key.label(f"sort_key_{index}") for index, key in enumerate(keys)]
        statement = select(TrashEntryModel, *labelled).where(
            TrashEntryModel.user_id == self.user_id
        )
        if sort == "type":
            statement = statement.outerjoin(entry_file, true())
        ordered = [*keys, TrashEntryModel.id]
        if after is not None:
            row = tuple_(*ordered)
            bound = tuple_(
                *(
                    literal(value, key.type)
                    for key, value in zip(ordered, (*after.values, after.id), strict=True)
                )
            )
            statement = statement.where(row < bound if order == "desc" else row > bound)
        statement = statement.order_by(
            *(key.desc() if order == "desc" else key.asc() for key in ordered)
        ).limit(limit)
        rows = (await self.session.execute(statement)).all()
        return [(row[0], tuple(row[1:])) for row in rows]

    async def child_locations(self, directory: str) -> list[tuple[str, int]]:
        """Child folder names of ``directory`` that hold entries deeper down, with counts."""
        prefix = directory_prefix(directory)
        segment = func.split_part(
            func.substr(TrashEntryModel.original_path, len(prefix) + 1), "/", 1
        ).label("segment")
        statement = (
            select(segment, func.count().label("entries"))
            .where(
                TrashEntryModel.user_id == self.user_id,
                func.starts_with(TrashEntryModel.parent_path, prefix),
            )
            .group_by(segment)
            .order_by(segment)
        )
        if directory == "/":
            # Every parent starts with "/"; entries directly at the root are rows.
            statement = statement.where(TrashEntryModel.parent_path != "/")
        rows = (await self.session.execute(statement)).all()
        return [(str(row.segment), int(row.entries)) for row in rows if row.segment]

    async def totals(self) -> tuple[int, int, int, int, datetime | None]:
        """``(entries, files, size_bytes, by_agent, newest_deleted_at)`` for the basket."""
        statement = select(
            func.count(TrashEntryModel.id),
            func.coalesce(func.sum(TrashEntryModel.file_count), 0),
            func.coalesce(func.sum(TrashEntryModel.size_bytes), 0),
            func.count(TrashEntryModel.id).filter(TrashEntryModel.deleted_by == DELETED_BY_AGENT),
            func.max(TrashEntryModel.deleted_at),
        ).where(TrashEntryModel.user_id == self.user_id)
        row = (await self.session.execute(statement)).one()
        return (
            int(row[0]),
            int(row[1]),
            int(row[2]),
            int(row[3]),
            row[4],
        )

    async def conversation_titles(self, conversation_ids: Sequence[int]) -> dict[int, str]:
        """Titles of the owner's conversations that still exist (not deleted)."""
        if not conversation_ids:
            return {}
        statement = select(_conversation.c.id, _conversation.c.title).where(
            _conversation.c.user_id == self.user_id,
            _conversation.c.id.in_(list(conversation_ids)),
            _conversation.c.deleted_at.is_(None),
        )
        rows = (await self.session.execute(statement)).all()
        return {int(row.id): str(row.title) for row in rows}

    async def entry_files(
        self,
        entry_ids: Sequence[int],
        *,
        for_update: bool = False,
    ) -> list[FileModel]:
        """Deleted file rows that still belong to the given entries, in path order."""
        if not entry_ids:
            return []
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.trash_entry_id.in_(entry_ids),
            )
            .order_by(FileModel.raw_file_path, FileModel.id)
        )
        if for_update:
            statement = statement.with_for_update()
        return list((await self.session.execute(statement)).scalars().all())

    async def files_in_directory(
        self,
        entry_id: int,
        directory: str,
        *,
        limit: int,
    ) -> list[FileModel]:
        """The entry's files directly inside one original directory."""
        prefix = directory_prefix(directory)
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.trash_entry_id == entry_id,
                func.starts_with(FileModel.raw_file_path, prefix),
                func.strpos(func.substr(FileModel.raw_file_path, len(prefix) + 1), "/") == 0,
            )
            .order_by(FileModel.file_name, FileModel.id)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def subfolder_file_counts(self, entry_id: int, directory: str) -> dict[str, int]:
        """File counts of the entry below each child folder of one original directory."""
        prefix = directory_prefix(directory)
        remainder = func.substr(FileModel.raw_file_path, len(prefix) + 1)
        segment = func.split_part(remainder, "/", 1).label("segment")
        statement = (
            select(segment, func.count().label("files"))
            .where(
                FileModel.user_id == self.user_id,
                FileModel.trash_entry_id == entry_id,
                func.starts_with(FileModel.raw_file_path, prefix),
                func.strpos(remainder, "/") > 0,
            )
            .group_by(segment)
        )
        rows = (await self.session.execute(statement)).all()
        return {str(row.segment): int(row.files) for row in rows}

    async def get_deleted_file(self, file_id: int, *, for_update: bool = False) -> FileModel | None:
        """One deleted file row that is still in the basket."""
        statement = select(FileModel).where(
            FileModel.id == file_id,
            FileModel.user_id == self.user_id,
            FileModel.trash_entry_id.is_not(None),
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def search_entries(self, query: str, under: str, limit: int) -> list[TrashEntryModel]:
        """Entries whose name contains ``query`` (case-insensitive), below ``under``."""
        statement = (
            select(TrashEntryModel)
            .where(
                TrashEntryModel.user_id == self.user_id,
                TrashEntryModel.name.icontains(query, autoescape=True),
                self._entry_under(under),
            )
            .order_by(TrashEntryModel.id.desc())
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def search_inner_files(
        self,
        query: str,
        under: str,
        limit: int,
    ) -> list[tuple[FileModel, TrashEntryModel]]:
        """Files inside deleted folder entries whose name contains ``query``."""
        statement = (
            select(FileModel, TrashEntryModel)
            .join(
                TrashEntryModel,
                and_(
                    TrashEntryModel.id == FileModel.trash_entry_id,
                    TrashEntryModel.user_id == FileModel.user_id,
                ),
            )
            .where(
                FileModel.user_id == self.user_id,
                TrashEntryModel.kind == TRASH_KIND_FOLDER,
                FileModel.file_name.icontains(query, autoescape=True),
                self._file_under(under),
            )
            .order_by(TrashEntryModel.id.desc(), FileModel.raw_file_path)
            .limit(limit)
        )
        rows = (await self.session.execute(statement)).all()
        return [(row[0], row[1]) for row in rows]

    async def search_subfolders(
        self,
        query: str,
        under: str,
        limit: int,
    ) -> list[tuple[TrashEntryModel, str]]:
        """Subfolders of folder entries whose own name contains ``query``, below ``under``.

        Each row is ``(entry, relative subfolder path)``; the name and the
        ``under`` filters run in SQL before the limit.
        """
        subfolders = (
            func.unnest(TrashEntryModel.folder_paths)
            .table_valued("subfolder")
            .render_derived(name="subfolders")
            .lateral()
        )
        subfolder = subfolders.c.subfolder
        name = func.regexp_replace(subfolder, "^.*/", "")
        statement = (
            select(TrashEntryModel, subfolder)
            .select_from(TrashEntryModel)
            .join(subfolders, true())
            .where(
                TrashEntryModel.user_id == self.user_id,
                TrashEntryModel.kind == TRASH_KIND_FOLDER,
                name.icontains(query, autoescape=True),
            )
            .order_by(TrashEntryModel.id.desc(), subfolder)
            .limit(limit)
        )
        if under != "/":
            statement = statement.where(
                func.starts_with(
                    func.concat(TrashEntryModel.original_path, subfolder),
                    directory_prefix(under),
                )
            )
        rows = (await self.session.execute(statement)).all()
        return [(row[0], str(row[1])) for row in rows]

    @staticmethod
    def _entry_under(under: str) -> ColumnElement[bool]:
        if under == "/":
            return true()
        return func.starts_with(TrashEntryModel.original_path, directory_prefix(under))

    @staticmethod
    def _file_under(under: str) -> ColumnElement[bool]:
        if under == "/":
            return true()
        return func.starts_with(FileModel.raw_file_path, directory_prefix(under))

    async def folder_entries_covering(self, path: str) -> list[TrashEntryModel]:
        """Folder entries whose original folder is ``path`` or contains it."""
        statement = (
            select(TrashEntryModel)
            .where(
                TrashEntryModel.user_id == self.user_id,
                TrashEntryModel.kind == TRASH_KIND_FOLDER,
                or_(
                    TrashEntryModel.original_path == path,
                    func.starts_with(
                        literal(path, String), func.concat(TrashEntryModel.original_path, "/")
                    ),
                ),
            )
            .order_by(TrashEntryModel.id.desc())
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def entry_ids_deleted_through(self, deleted_through: datetime) -> list[int]:
        """Every entry deleted at or before ``deleted_through``, locked for a purge."""
        statement = (
            select(TrashEntryModel.id)
            .where(
                TrashEntryModel.user_id == self.user_id,
                TrashEntryModel.deleted_at <= deleted_through,
            )
            .order_by(TrashEntryModel.id)
            .with_for_update()
        )
        return [int(value) for value in (await self.session.execute(statement)).scalars().all()]

    async def count_entries(self) -> int:
        statement = select(func.count(TrashEntryModel.id)).where(
            TrashEntryModel.user_id == self.user_id
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def version_chain_ids(self, file_ids: Sequence[int]) -> list[int]:
        """The given rows and the older versions only they reach, transitively.

        An older version that is also the history of a file outside the purge
        (a live current file, or a file of another basket entry) is kept, and
        so is everything older than it.
        """
        if not file_ids:
            return []
        ids = list(file_ids)
        chain = self._ancestors(FileModel.id.in_(ids), "version_chain")
        kept = self._ancestors(
            and_(
                FileModel.id.not_in(ids),
                or_(
                    and_(FileModel.is_current.is_(True), FileModel.deleted_at.is_(None)),
                    FileModel.trash_entry_id.is_not(None),
                ),
            ),
            "kept_chain",
        )
        statement = select(chain.c.id).where(
            or_(
                chain.c.id.in_(ids),
                chain.c.id.not_in(select(kept.c.id)),
            )
        )
        rows = (await self.session.execute(statement)).scalars().all()
        return sorted({int(value) for value in rows})

    def _ancestors(self, seed_filter: ColumnElement[bool], name: str) -> CTE:
        """A recursive CTE of the seed rows and every version they supersede."""
        seed = select(
            FileModel.id.label("id"),
            FileModel.supersedes_file_id.label("supersedes_file_id"),
        ).where(FileModel.user_id == self.user_id, seed_filter)
        chain = seed.cte(name, recursive=True)
        older = select(FileModel.id, FileModel.supersedes_file_id).join(
            chain,
            and_(
                FileModel.id == chain.c.supersedes_file_id,
                FileModel.user_id == self.user_id,
            ),
        )
        return chain.union(older)

    async def storage_objects(self, file_ids: Sequence[int]) -> set[tuple[str, str | None]]:
        """Distinct ``(storage_key, storage_backend)`` pairs of the given rows."""
        if not file_ids:
            return set()
        statement = (
            select(FileModel.storage_key, FileModel.storage_backend)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.id.in_(list(file_ids)),
                FileModel.storage_key.is_not(None),
            )
            .distinct()
        )
        rows = (await self.session.execute(statement)).all()
        return {(str(row[0]), row[1]) for row in rows}

    async def referenced_storage_keys(self, keys: Sequence[str]) -> set[str]:
        """Keys still referenced by a remaining file row or a job payload."""
        if not keys:
            return set()
        files = select(FileModel.storage_key.label("key")).where(
            FileModel.user_id == self.user_id,
            FileModel.storage_key.in_(list(keys)),
        )
        jobs = select(FileIngestJobModel.storage_key.label("key")).where(
            FileIngestJobModel.user_id == self.user_id,
            FileIngestJobModel.storage_key.in_(list(keys)),
        )
        rows = (await self.session.execute(union_all(files, jobs))).scalars().all()
        return {str(value) for value in rows if value is not None}

    async def count_active_jobs_for(self, file_ids: Sequence[int]) -> int:
        """Running or queued ingestion jobs that read or write one of the rows."""
        if not file_ids:
            return 0
        statement = select(func.count(FileIngestJobModel.id)).where(
            FileIngestJobModel.user_id == self.user_id,
            FileIngestJobModel.status.in_(INGEST_ACTIVE_STATUSES),
            or_(
                FileIngestJobModel.file_id.in_(list(file_ids)),
                FileIngestJobModel.source_file_id.in_(list(file_ids)),
            ),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def total_size(self, file_ids: Sequence[int]) -> int:
        """Sum of ``size_bytes`` over the given rows."""
        if not file_ids:
            return 0
        statement = select(func.coalesce(func.sum(FileModel.size_bytes), 0)).where(
            FileModel.user_id == self.user_id,
            FileModel.id.in_(list(file_ids)),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def lock_historical_files(self, file_ids: Sequence[int]) -> list[FileModel]:
        """Lock the given rows that are still historical versions of a live file.

        A row qualifies only while it is not current, not deleted, and not in
        the paper basket; anything else is left out and never purged here.
        """
        if not file_ids:
            return []
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.id.in_(list(file_ids)),
                FileModel.is_current.is_(False),
                FileModel.deleted_at.is_(None),
                FileModel.trash_entry_id.is_(None),
            )
            .order_by(FileModel.id)
            .with_for_update()
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def existing_file_ids(self, file_ids: Sequence[int]) -> set[int]:
        """The given ids that still have a file row."""
        if not file_ids:
            return set()
        statement = select(FileModel.id).where(
            FileModel.user_id == self.user_id,
            FileModel.id.in_(list(file_ids)),
        )
        return {int(value) for value in (await self.session.execute(statement)).scalars().all()}

    async def live_history_ids(self, file_ids: Sequence[int]) -> set[int]:
        """The given rows that are still the history of a live current file."""
        if not file_ids:
            return set()
        live = self._ancestors(
            and_(FileModel.is_current.is_(True), FileModel.deleted_at.is_(None)),
            "live_history",
        )
        statement = select(live.c.id).where(live.c.id.in_(list(file_ids)))
        return {int(value) for value in (await self.session.execute(statement)).scalars().all()}

    async def basket_history_ids(self, file_ids: Sequence[int]) -> set[int]:
        """The given rows that are the history of a file in the paper basket."""
        if not file_ids:
            return set()
        basket = self._ancestors(FileModel.trash_entry_id.is_not(None), "basket_history")
        statement = select(basket.c.id).where(basket.c.id.in_(list(file_ids)))
        return {int(value) for value in (await self.session.execute(statement)).scalars().all()}

    async def active_job_file_ids(self, file_ids: Sequence[int]) -> set[int]:
        """The given rows an active ingestion job reads or writes."""
        if not file_ids:
            return set()
        ids = list(file_ids)
        statement = select(FileIngestJobModel.file_id, FileIngestJobModel.source_file_id).where(
            FileIngestJobModel.user_id == self.user_id,
            FileIngestJobModel.status.in_(INGEST_ACTIVE_STATUSES),
            or_(
                FileIngestJobModel.file_id.in_(ids),
                FileIngestJobModel.source_file_id.in_(ids),
            ),
        )
        busy: set[int] = set()
        for file_id, source_id in (await self.session.execute(statement)).all():
            busy.update(value for value in (file_id, source_id) if value is not None)
        return busy & set(ids)

    async def purge_files(self, file_ids: Sequence[int]) -> int:
        """Delete the rows and everything derived from them; return the row count.

        Chunks are matched by ``(source_kind, source_id)`` and removed.
        Thumbnails, shares, and the jobs that wrote
        a row cascade from ``file``; finished re-ingest jobs that read one are
        removed first because their source reference is RESTRICT.
        """
        if not file_ids:
            return 0
        ids = list(file_ids)
        await self.session.execute(
            delete(ChunkModel).where(
                ChunkModel.user_id == self.user_id,
                ChunkModel.source_kind == SOURCE_FILE,
                ChunkModel.source_id.in_(ids),
            )
        )
        await self.session.execute(
            delete(FileIngestJobModel).where(
                FileIngestJobModel.user_id == self.user_id,
                FileIngestJobModel.source_file_id.in_(ids),
            )
        )
        result = await self.session.execute(
            delete(FileModel).where(
                FileModel.user_id == self.user_id,
                FileModel.id.in_(ids),
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)
