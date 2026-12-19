"""The paper basket: move files and folders out of the library, browse, restore, purge.

Deleting is a soft delete. The deleted file rows keep their bytes, chunks,
thumbnails, and history; they are marked ``deleted_at`` and not current, their
chunks leave search, and one ``trash_entry`` groups what the deletion removed.
A deleted folder is one entry: its folder rows are removed and the entry keeps
the relative paths of every subfolder so restore can recreate them.

Restore reverses the flags and re-marks the chunks current. A folder is never a
conflict: a restored folder merges into a folder that already exists at its
path, so restoring one file and later the rest lands everything in the same
place. Only a file whose path is taken by a current file or a folder comes back
as ``name (restored).ext`` (then ``(restored 2)`` ...) in the same folder,
shortened to fit the path limit, and the result says where. Missing parent
folders are created again. Each file lands inside a SAVEPOINT, so a concurrent
upload or restore that takes the same path moves it on to the next free name.

Permanent deletion is the person's decision only (never an agent tool). It
removes every version of every file in the entries, with their chunks,
thumbnails, shares, and finished jobs, and returns the stored objects
nobody references any more; ``TrashPurgeService`` deletes those bytes after the
transaction commits.
"""

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypeVar

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.path_domain import (
    InvalidPathValueError,
    file_name,
    normalize_directory_path,
    parent_directory,
    path_segments,
)
from app.module.knowledge.domain.system_folder_domain import refuse_system_folders
from app.module.knowledge.domain.trash_domain import (
    TRASH_PAGE_MAX,
    TRASH_PAGE_SIZE,
    TRASH_SEARCH_LIMIT,
    InvalidTrashCursorError,
    InvalidTrashRefError,
    TrashTableCursor,
    child_segment,
    decode_table_cursor,
    encode_table_cursor,
    folder_ref,
    is_under,
    join_path,
    normalize_trash_query,
    parse_trash_ref,
    rebase,
    relative_to,
    restore_candidates,
)
from app.module.knowledge.exception.domain_error import (
    FileRecordNotFoundError,
    InvalidPathError,
    InvalidTrashRequestError,
    KnowledgeError,
    PathNotFoundError,
    TrashChangedError,
    TrashEntryBusyError,
    TrashEntryNotFoundError,
    TrashFileNotFoundError,
    TrashRestoreConflictError,
)
from app.module.knowledge.model.chunk_model import SOURCE_FILE
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.model.trash_entry_model import (
    DELETED_BY_AGENT,
    TRASH_KIND_FILE,
    TRASH_KIND_FOLDER,
    TrashEntryModel,
)
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.file_repository_protocol import FileRepositoryProtocol
from app.module.knowledge.protocol.file_storage_protocol import FileStorageProtocol
from app.module.knowledge.protocol.folder_repository_protocol import FolderRepositoryProtocol
from app.module.knowledge.protocol.trash_repository_protocol import TrashRepositoryProtocol
from app.module.knowledge.schema.trash_schema import (
    TrashBatchPurgeItemSchema,
    TrashBatchPurgeResultSchema,
    TrashBatchRestoreItemSchema,
    TrashBatchRestoreResultSchema,
    TrashBrowseInsideSchema,
    TrashBrowseSchema,
    TrashEntryDetailSchema,
    TrashEntrySchema,
    TrashInsideFileSchema,
    TrashInsideFolderSchema,
    TrashListSchema,
    TrashLocationSchema,
    TrashOrder,
    TrashPurgeResultSchema,
    TrashRestoreResultSchema,
    TrashSearchHitSchema,
    TrashSearchSchema,
    TrashSort,
    TrashTotalsSchema,
    TrashView,
)
from app.module.knowledge.service.cache_keys import user_version_scope
from app.module.knowledge.service.folder_chain import ensure_folder_chain
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

# Files listed per level inside a deleted folder, and entries per browse.
INSIDE_FILE_LIMIT = 500
BROWSE_ENTRY_LIMIT = 100

DeletedBy = Literal["user", "agent"]
_T = TypeVar("_T")

# Machine codes for a batch item that did not go through (the same codes the
# single-entry routes answer with).
_BATCH_ERROR_CODES: dict[type[KnowledgeError], str] = {
    TrashEntryNotFoundError: "trash_entry_not_found",
    TrashRestoreConflictError: "trash_restore_conflict",
    TrashEntryBusyError: "trash_entry_busy",
    InvalidPathError: "invalid_path",
}
_BATCH_FAILED = "trash_item_failed"


def _batch_error_code(exc: KnowledgeError) -> str:
    for exc_type in type(exc).__mro__:
        code = _BATCH_ERROR_CODES.get(exc_type)
        if code is not None:
            return code
    return _BATCH_FAILED


@dataclass(frozen=True)
class TrashMoveOutcome:
    """What one move to the basket did."""

    entries: list[TrashEntrySchema]
    deleted_file_ids: list[int]
    deleted_folder_paths: list[str]
    deleted_folders: int
    # A digest of the rows the move covered and their newest change before it
    # (an approval compares it before the approved change runs).
    fingerprint: str = ""


@dataclass(frozen=True)
class TrashPurgePlan:
    """Rows a purge removed and the stored objects to delete after commit."""

    deleted_entries: int
    deleted_files: int
    remaining_entries: int
    objects: list[tuple[str, str | None]] = field(default_factory=list)
    # Sum of ``size_bytes`` of the removed rows (logical size; a stored object
    # still shared with a kept row is not deleted).
    deleted_bytes: int = 0
    # The file rows a version prune removed (empty for a basket purge).
    purged_file_ids: list[int] = field(default_factory=list)
    # Rows a version prune found but left alone (busy or no longer eligible).
    skipped_files: int = 0


@dataclass(frozen=True)
class TrashBatchPurgePlan:
    """Per-entry results of a batch purge and the stored objects to delete after commit."""

    result: TrashBatchPurgeResultSchema
    objects: list[tuple[str, str | None]] = field(default_factory=list)


@dataclass
class _Restored:
    path: str
    renamed: bool
    folders_created: int


@dataclass(frozen=True)
class _Inside:
    folders: list[TrashInsideFolderSchema]
    files: list[TrashInsideFileSchema]
    files_truncated: bool


class TrashService:
    """One owner's paper basket on one transaction."""

    def __init__(
        self,
        *,
        user_id: int,
        trash_repository: TrashRepositoryProtocol,
        file_repository: FileRepositoryProtocol,
        folder_repository: FolderRepositoryProtocol,
        chunk_repository: ChunkRepositoryProtocol,
        cache: CacheProtocol,
    ) -> None:
        self.user_id = user_id
        self.trash = trash_repository
        self.files = file_repository
        self.folders = folder_repository
        self.chunks = chunk_repository
        self.cache = cache
        # True inside :meth:`dry_run`: the change is rolled back, so the
        # search cache keeps its version.
        self._dry_run = False

    async def _bump_index_version(self) -> None:
        if self._dry_run:
            return
        await self.cache.bump_version(user_version_scope(self.user_id))

    @staticmethod
    def _directory(raw: str) -> str:
        try:
            return normalize_directory_path(raw)
        except InvalidPathValueError as exc:
            raise InvalidPathError(str(exc)) from exc

    # ------------------------------------------------------------------ move

    async def move_to_trash(
        self,
        *,
        file_ids: Sequence[int],
        folder_paths: Sequence[str],
        deleted_by: DeletedBy = "user",
        conversation_id: int | None = None,
    ) -> TrashMoveOutcome:
        """Move current files and whole folders to the basket in one transaction.

        Each selected file and each top-level selected folder becomes one entry.
        A file that lies inside a selected folder goes with the folder. Folder
        rows are removed; file rows, chunks, and bytes are kept.
        """
        normalized_folders = list(dict.fromkeys(self._directory(path) for path in folder_paths))
        if "/" in normalized_folders:
            raise InvalidPathError("The archive root cannot be moved to the paper basket.")
        top_level: list[str] = []
        for path in sorted(normalized_folders, key=lambda value: len(path_segments(value))):
            if any(is_under(path, parent) for parent in top_level):
                continue
            top_level.append(path)
        unique_file_ids = list(dict.fromkeys(file_ids))
        if not unique_file_ids and not top_level:
            raise InvalidPathError("Select at least one file or folder.")
        if deleted_by != DELETED_BY_AGENT:
            conversation_id = None

        files = await self.files.list_current_for_update(
            file_ids=unique_file_ids,
            folder_paths=top_level,
        )
        files_by_id = {file.id: file for file in files}
        for file_id in unique_file_ids:
            if file_id not in files_by_id:
                raise FileRecordNotFoundError(file_id)
        # Only the selected folders and the folders strictly below them: the
        # repository prefix match is escaped, and this keeps it exact anyway.
        folders = [
            folder
            for folder in await self.folders.list_for_update(top_level)
            if any(folder.path == root or is_under(folder.path, root) for root in top_level)
        ]
        found_paths = {folder.path for folder in folders}
        for path in top_level:
            if path not in found_paths:
                raise PathNotFoundError(path)
        # A system folder is never deleted; the files inside it can be.
        refuse_system_folders((folder.path, folder.system_role) for folder in folders)

        fingerprint = _move_fingerprint(files, folders, unique_file_ids, top_level)
        now = utcnow()
        # "Date modified" as the Library shows it, read before the move below
        # overwrites each file's ``updated_at``.
        modified = {file.id: file.updated_at for file in files}
        folder_modified = {folder.path: folder.updated_at for folder in folders}
        created: list[TrashEntryModel] = []
        claimed: set[int] = set()
        for root in top_level:
            members = [file for file in files if is_under(file.raw_file_path, root)]
            subfolders = sorted(
                relative_to(root, folder.path) for folder in folders if is_under(folder.path, root)
            )
            entry = await self.trash.add(
                TrashEntryModel(
                    user_id=self.user_id,
                    kind=TRASH_KIND_FOLDER,
                    name=path_segments(root)[-1],
                    original_path=root,
                    parent_path=parent_directory(root),
                    folder_paths=subfolders,
                    file_count=len(members),
                    folder_count=len(subfolders),
                    size_bytes=sum(file.size_bytes for file in members),
                    deleted_by=deleted_by,
                    conversation_id=conversation_id,
                    deleted_at=now,
                    modified_at=max(
                        (modified[file.id] for file in members),
                        default=folder_modified.get(root, now),
                    ),
                    updated_at=now,
                )
            )
            created.append(entry)
            for file in members:
                self._mark_deleted(file, entry.id, now)
                claimed.add(file.id)
        for file_id in unique_file_ids:
            if file_id in claimed:
                continue
            file = files_by_id[file_id]
            entry = await self.trash.add(
                TrashEntryModel(
                    user_id=self.user_id,
                    kind=TRASH_KIND_FILE,
                    name=file.file_name,
                    original_path=file.raw_file_path,
                    parent_path=parent_directory(file.raw_file_path),
                    folder_paths=[],
                    file_count=1,
                    folder_count=0,
                    size_bytes=file.size_bytes,
                    deleted_by=deleted_by,
                    conversation_id=conversation_id,
                    deleted_at=now,
                    modified_at=modified[file.id],
                    updated_at=now,
                )
            )
            created.append(entry)
            self._mark_deleted(file, entry.id, now)
            claimed.add(file.id)

        deleted_file_ids = sorted(claimed)
        await self.files.flush()
        await self.chunks.mark_sources_not_current(SOURCE_FILE, deleted_file_ids)
        await self.folders.delete_many(folders)
        await self._bump_index_version()
        return TrashMoveOutcome(
            entries=await self._entry_schemas(created),
            deleted_file_ids=deleted_file_ids,
            deleted_folder_paths=top_level,
            deleted_folders=len(folders),
            fingerprint=fingerprint,
        )

    @staticmethod
    def _mark_deleted(file: FileModel, entry_id: int, now: datetime) -> None:
        file.is_current = False
        file.deleted_at = now
        file.updated_at = now
        file.trash_entry_id = entry_id

    async def move_path_to_trash(
        self,
        path: str,
        *,
        deleted_by: DeletedBy,
        conversation_id: int | None,
    ) -> TrashMoveOutcome:
        """Move the file or the folder at one library path (the agent's ``delete``)."""
        normalized = self._directory(path)
        if normalized == "/":
            raise InvalidPathError("The archive root cannot be moved to the paper basket.")
        if await self.folders.get_by_path(normalized) is not None:
            return await self.move_to_trash(
                file_ids=[],
                folder_paths=[normalized],
                deleted_by=deleted_by,
                conversation_id=conversation_id,
            )
        file = await self.files.get_current_by_path(normalized)
        if file is None:
            raise PathNotFoundError(normalized)
        return await self.move_to_trash(
            file_ids=[file.id],
            folder_paths=[],
            deleted_by=deleted_by,
            conversation_id=conversation_id,
        )

    async def file_id_at(self, path: str) -> int | None:
        """The current file's id at a library path, or ``None`` for a folder or nothing.

        The agent's ``delete`` by path is for folders: a path naming a file is
        refused with this id so the call uses ``file_id`` instead.
        """
        normalized = self._directory(path)
        if normalized == "/" or await self.folders.get_by_path(normalized) is not None:
            return None
        file = await self.files.get_current_by_path(normalized)
        return file.id if file is not None else None

    async def move_file_to_trash(
        self,
        file_id: int,
        *,
        deleted_by: DeletedBy,
        conversation_id: int | None,
    ) -> TrashMoveOutcome:
        """Move one current file by id to the basket (the agent's ``delete`` by file_id)."""
        return await self.move_to_trash(
            file_ids=[file_id],
            folder_paths=[],
            deleted_by=deleted_by,
            conversation_id=conversation_id,
        )

    async def dry_run(self, operation: Callable[[], Awaitable[_T]]) -> _T:
        """Run one basket change inside a SAVEPOINT and roll it back.

        The result says exactly what the change would do (the approval card),
        computed by the same code that will run it, and nothing is kept. A
        change that would fail raises the same error it raises for real.
        """
        self._dry_run = True
        try:
            async with self.trash.savepoint() as savepoint:
                result = await operation()
                await savepoint.rollback()
        finally:
            self._dry_run = False
        return result

    # ------------------------------------------------------------------ read

    async def totals(self) -> TrashTotalsSchema:
        entries, files, size_bytes, by_agent, newest_deleted_at = await self.trash.totals()
        return TrashTotalsSchema(
            entries=entries,
            files=files,
            size_bytes=size_bytes,
            by_agent=by_agent,
            newest_deleted_at=newest_deleted_at,
        )

    async def list_entries(
        self,
        *,
        view: TrashView,
        location: str,
        cursor: int | None,
        limit: int = TRASH_PAGE_SIZE,
        sort: TrashSort = "deleted_at",
        order: TrashOrder = "desc",
        table_cursor: str | None = None,
    ) -> TrashListSchema:
        """One page: entries at one original location (with deeper locations), newest
        first, or the sorted table (``view="table"``, paged by ``table_cursor``)."""
        if limit < 1 or limit > TRASH_PAGE_MAX:
            raise InvalidTrashRequestError(f"limit must be between 1 and {TRASH_PAGE_MAX}.")
        if view == "table":
            if cursor is not None:
                raise InvalidTrashRequestError(
                    "The table view pages with table_cursor, not cursor."
                )
            return await self._table_page(sort, order, table_cursor, limit)
        if table_cursor is not None:
            raise InvalidTrashRequestError("table_cursor belongs to the table view.")
        directory = self._directory(location)
        parent = directory if view == "location" else None
        rows = await self.trash.list_page(parent_path=parent, before_id=cursor, limit=limit + 1)
        has_more = len(rows) > limit
        rows = rows[:limit]
        locations: list[TrashLocationSchema] = []
        if view == "location":
            locations = [
                TrashLocationSchema(path=join_path(directory, name), name=name, entry_count=count)
                for name, count in await self.trash.child_locations(directory)
            ]
        return TrashListSchema(
            view=view,
            location=directory if view == "location" else "/",
            locations=locations,
            entries=await self._entry_schemas(rows),
            next_cursor=rows[-1].id if has_more and rows else None,
            totals=await self.totals(),
        )

    async def _table_page(
        self,
        sort: TrashSort,
        order: TrashOrder,
        token: str | None,
        limit: int,
    ) -> TrashListSchema:
        after: TrashTableCursor | None = None
        if token is not None:
            try:
                after = decode_table_cursor(token, sort=sort, order=order)
            except InvalidTrashCursorError as exc:
                raise InvalidTrashRequestError(str(exc)) from exc
        rows = await self.trash.table_page(sort=sort, order=order, after=after, limit=limit + 1)
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_token: str | None = None
        if has_more and rows:
            last, values = rows[-1]
            next_token = encode_table_cursor(
                TrashTableCursor(sort=sort, order=order, values=values, id=last.id)
            )
        return TrashListSchema(
            view="table",
            location="/",
            locations=[],
            entries=await self._entry_schemas([entry for entry, _values in rows]),
            next_table_cursor=next_token,
            sort=sort,
            order=order,
            totals=await self.totals(),
        )

    async def entry_detail(self, entry_id: int, path: str = "/") -> TrashEntryDetailSchema:
        """Open one entry; a folder entry at one of its levels (``path`` relative to it)."""
        entry = await self.trash.get(entry_id)
        if entry is None:
            raise TrashEntryNotFoundError(entry_id)
        relative = self._directory(path)
        schema = (await self._entry_schemas([entry]))[0]
        if entry.kind == TRASH_KIND_FILE:
            rows = await self.trash.entry_files([entry.id])
            return TrashEntryDetailSchema(
                entry=schema,
                path="/",
                folders=[],
                files=[self._inside_file(entry, file) for file in rows],
            )
        inside = await self._inside(entry, relative)
        return TrashEntryDetailSchema(
            entry=schema,
            path=relative,
            folders=inside.folders,
            files=inside.files,
            files_truncated=inside.files_truncated,
        )

    async def _inside(self, entry: TrashEntryModel, relative: str) -> _Inside:
        directory = entry.original_path if relative == "/" else entry.original_path + relative
        counts = await self.trash.subfolder_file_counts(entry.id, directory)
        names = set(counts)
        for subfolder in entry.folder_paths:
            segment = child_segment(relative, subfolder)
            if segment:
                names.add(segment)
        files = await self.trash.files_in_directory(
            entry.id, directory, limit=INSIDE_FILE_LIMIT + 1
        )
        files_truncated = len(files) > INSIDE_FILE_LIMIT
        files = files[:INSIDE_FILE_LIMIT]
        if (
            relative != "/"
            and relative not in entry.folder_paths
            and not names
            and not files
            and not any(is_under(subfolder, relative) for subfolder in entry.folder_paths)
        ):
            raise PathNotFoundError(relative)
        folders = [
            TrashInsideFolderSchema(
                name=name,
                path=join_path(relative, name),
                original_path=join_path(directory, name),
                file_count=counts.get(name, 0),
            )
            for name in sorted(names, key=str.casefold)
        ]
        return _Inside(
            folders=folders,
            files=[self._inside_file(entry, file) for file in files],
            files_truncated=files_truncated,
        )

    @staticmethod
    def _inside_file(entry: TrashEntryModel, file: FileModel) -> TrashInsideFileSchema:
        relative = (
            "/" + file.file_name
            if entry.kind == TRASH_KIND_FILE
            else relative_to(entry.original_path, file.raw_file_path)
        )
        return TrashInsideFileSchema(
            file_id=file.id,
            name=file.file_name,
            path=relative,
            original_path=file.raw_file_path,
            size_bytes=file.size_bytes,
            mime_type=file.mime_type,
            version=file.version,
        )

    async def browse(self, path: str = "/") -> TrashBrowseSchema:
        """The agent's ``list``: one level of the basket at an original path.

        Entries whose original parent is ``path`` are listed (a deleted folder as
        one item), deeper original folders as locations, and when ``path`` is a
        deleted folder (or inside one) its remaining contents at that level.
        """
        directory = self._directory(path)
        rows = await self.trash.list_page(
            parent_path=directory,
            before_id=None,
            limit=BROWSE_ENTRY_LIMIT + 1,
        )
        truncated = len(rows) > BROWSE_ENTRY_LIMIT
        rows = rows[:BROWSE_ENTRY_LIMIT]
        locations = [
            TrashLocationSchema(path=join_path(directory, name), name=name, entry_count=count)
            for name, count in await self.trash.child_locations(directory)
        ]
        inside: list[TrashBrowseInsideSchema] = []
        if directory != "/":
            for entry in await self.trash.folder_entries_covering(directory):
                relative = relative_to(entry.original_path, directory)
                try:
                    level = await self._inside(entry, relative)
                except PathNotFoundError:
                    continue
                inside.append(
                    TrashBrowseInsideSchema(
                        entry=(await self._entry_schemas([entry]))[0],
                        path=relative,
                        folders=level.folders,
                        files=level.files,
                        files_truncated=level.files_truncated,
                    )
                )
        return TrashBrowseSchema(
            path=directory,
            locations=locations,
            entries=await self._entry_schemas(rows),
            inside=inside,
            truncated=truncated,
            totals=await self.totals(),
        )

    async def search(self, query: str, path: str = "/") -> TrashSearchSchema:
        """Case-insensitive substring match on file and folder names only."""
        try:
            normalized = normalize_trash_query(query)
        except ValueError as exc:
            raise InvalidTrashRequestError(str(exc)) from exc
        under = self._directory(path)
        limit = TRASH_SEARCH_LIMIT
        # Each query reads one row past the limit, so ``truncated`` is exact.
        entries = await self.trash.search_entries(normalized, under, limit + 1)
        inner_files = await self.trash.search_inner_files(normalized, under, limit + 1)
        subfolders = await self.trash.search_subfolders(normalized, under, limit + 1)
        truncated = any(len(rows) > limit for rows in (entries, inner_files, subfolders))
        entries = entries[:limit]
        inner_files = inner_files[:limit]
        subfolders = subfolders[:limit]

        schemas = {
            schema.id: schema
            for schema in await self._entry_schemas(
                [
                    *entries,
                    *(entry for _file, entry in inner_files),
                    *(entry for entry, _sub in subfolders),
                ]
            )
        }
        hits: list[TrashSearchHitSchema] = [
            TrashSearchHitSchema(
                kind="entry",
                entry=schemas[entry.id],
                name=entry.name,
                original_path=entry.original_path,
                file_id=schemas[entry.id].file_id,
                size_bytes=entry.size_bytes,
                mime_type=schemas[entry.id].mime_type,
            )
            for entry in entries
        ]
        for entry, subfolder in subfolders:
            hits.append(
                TrashSearchHitSchema(
                    kind="folder",
                    entry=schemas[entry.id],
                    name=path_segments(subfolder)[-1],
                    original_path=entry.original_path + subfolder,
                    path=subfolder,
                )
            )
        for file, entry in inner_files:
            hits.append(
                TrashSearchHitSchema(
                    kind="file",
                    entry=schemas[entry.id],
                    name=file.file_name,
                    original_path=file.raw_file_path,
                    file_id=file.id,
                    size_bytes=file.size_bytes,
                    mime_type=file.mime_type,
                    path=relative_to(entry.original_path, file.raw_file_path),
                )
            )
        if len(hits) > limit:
            hits, truncated = hits[:limit], True
        return TrashSearchSchema(query=normalized, path=under, hits=hits, truncated=truncated)

    async def _entry_schemas(self, entries: Sequence[TrashEntryModel]) -> list[TrashEntrySchema]:
        unique = list({entry.id: entry for entry in entries}.values())
        file_entry_ids = [entry.id for entry in unique if entry.kind == TRASH_KIND_FILE]
        file_rows = {
            file.trash_entry_id: file for file in await self.trash.entry_files(file_entry_ids)
        }
        titles = await self.trash.conversation_titles(
            sorted({entry.conversation_id for entry in unique if entry.conversation_id})
        )
        by_id: dict[int, TrashEntrySchema] = {}
        for entry in unique:
            file = file_rows.get(entry.id)
            by_id[entry.id] = TrashEntrySchema(
                id=entry.id,
                ref=folder_ref(entry.id)
                if entry.kind == TRASH_KIND_FOLDER or file is None
                else str(file.id),
                kind="folder" if entry.kind == TRASH_KIND_FOLDER else "file",
                name=entry.name,
                original_path=entry.original_path,
                original_parent=entry.parent_path,
                deleted_at=entry.deleted_at,
                modified_at=entry.modified_at,
                deleted_by="agent" if entry.deleted_by == DELETED_BY_AGENT else "user",
                conversation_id=entry.conversation_id,
                conversation_title=(
                    titles.get(entry.conversation_id) if entry.conversation_id else None
                ),
                size_bytes=entry.size_bytes,
                file_count=entry.file_count,
                folder_count=entry.folder_count,
                file_id=file.id if file is not None else None,
                mime_type=file.mime_type if file is not None else None,
                version=file.version if file is not None else None,
            )
        return [by_id[entry.id] for entry in entries]

    # --------------------------------------------------------------- restore

    async def _is_occupied(self, path: str) -> bool:
        if await self.folders.get_by_path(path) is not None:
            return True
        return await self.files.get_current_by_path(path) is not None

    async def _free_path(self, path: str, *, suffix: str = "") -> str:
        for candidate in restore_candidates(path, suffix=suffix):
            if not await self._is_occupied(candidate):
                return candidate
        raise TrashRestoreConflictError(path)

    async def _ensure_directory(self, directory: str) -> int:
        _folder, created = await ensure_folder_chain(
            directory,
            user_id=self.user_id,
            folder_repository=self.folders,
            file_repository=self.files,
        )
        return created

    async def _restore_file(self, file: FileModel, target: str) -> _Restored:
        """Put one deleted file back at ``target`` or the first free "(restored)" name.

        Each attempt runs in a SAVEPOINT: when a concurrent upload or restore
        commits the same path first, the unique index rejects this one and the
        next candidate is tried instead of failing the whole restore.
        """
        file_id = file.id
        suffix = file.extension
        for candidate in restore_candidates(target, suffix=suffix):
            if await self._is_occupied(candidate):
                continue
            try:
                async with self.trash.savepoint():
                    created = await self._ensure_directory(parent_directory(candidate))
                    file.raw_file_path = candidate
                    file.file_name = file_name(candidate)
                    file.deleted_at = None
                    file.is_current = True
                    file.trash_entry_id = None
                    file.updated_at = utcnow()
                    await self.files.flush()
            except IntegrityError:
                logger.info("Restore target %s was taken concurrently; trying the next", candidate)
                continue
            await self.chunks.mark_source_current(SOURCE_FILE, file_id)
            return _Restored(path=candidate, renamed=candidate != target, folders_created=created)
        raise TrashRestoreConflictError(target)

    async def restore_entry(self, entry_id: int) -> TrashRestoreResultSchema:
        """Restore a whole entry: a file to its path, a folder with all it still holds.

        A folder merges into a folder that already exists at its path; only
        files that collide get a "(restored)" name. When a current file holds
        the folder's own path, the folder comes back under a "(restored)" name.
        """
        entry = await self.trash.get(entry_id, for_update=True)
        if entry is None:
            raise TrashEntryNotFoundError(entry_id)
        files = await self.trash.entry_files([entry.id], for_update=True)
        if entry.kind == TRASH_KIND_FILE:
            if not files:
                await self.trash.delete_entries([entry.id])
                raise TrashEntryNotFoundError(entry_id)
            file = files[0]
            file_id = file.id
            restored = await self._restore_file(file, entry.original_path)
            await self.trash.delete_entries([entry.id])
            await self._bump_index_version()
            return TrashRestoreResultSchema(
                kind="file",
                entry_id=entry.id,
                name=entry.name,
                original_path=entry.original_path,
                restored_path=restored.path,
                renamed=restored.renamed,
                renamed_files=1 if restored.renamed else 0,
                folders_recreated=restored.folders_created > 0,
                entry_removed=True,
                restored_files=1,
                file_id=file_id,
            )

        root = entry.original_path
        if await self.files.get_current_by_path(root) is not None:
            root = await self._free_path(root)
        created_parents = await self._ensure_directory(parent_directory(root))
        await self._ensure_directory(root)
        for subfolder in entry.folder_paths:
            await self._ensure_directory(root + subfolder)
        renamed_files = 0
        for file in files:
            restored = await self._restore_file(
                file, rebase(file.raw_file_path, entry.original_path, root)
            )
            renamed_files += 1 if restored.renamed else 0
        await self.trash.delete_entries([entry.id])
        await self._bump_index_version()
        return TrashRestoreResultSchema(
            kind="folder",
            entry_id=entry.id,
            name=entry.name,
            original_path=entry.original_path,
            restored_path=root,
            renamed=root != entry.original_path or renamed_files > 0,
            renamed_files=renamed_files,
            folders_recreated=created_parents > 0,
            entry_removed=True,
            restored_files=len(files),
        )

    async def restore_file(self, file_id: int) -> TrashRestoreResultSchema:
        """Restore one deleted file: a file entry, or one file out of a folder entry."""
        probe = await self.trash.get_deleted_file(file_id)
        if probe is None or probe.trash_entry_id is None:
            raise TrashFileNotFoundError(file_id)
        entry = await self.trash.get(probe.trash_entry_id, for_update=True)
        if entry is None:
            raise TrashFileNotFoundError(file_id)
        if entry.kind == TRASH_KIND_FILE:
            return await self.restore_entry(entry.id)
        file = await self.trash.get_deleted_file(file_id, for_update=True)
        if file is None or file.trash_entry_id != entry.id:
            raise TrashFileNotFoundError(file_id)
        target = file.raw_file_path
        size_bytes = file.size_bytes
        restored = await self._restore_file(file, target)
        entry.file_count = max(0, entry.file_count - 1)
        entry.size_bytes = max(0, entry.size_bytes - size_bytes)
        entry.updated_at = utcnow()
        removed = entry.file_count == 0
        if removed:
            await self.trash.delete_entries([entry.id])
        else:
            await self.trash.flush()
        await self._bump_index_version()
        return TrashRestoreResultSchema(
            kind="file",
            entry_id=entry.id,
            name=file_name(target),
            original_path=target,
            restored_path=restored.path,
            renamed=restored.renamed,
            renamed_files=1 if restored.renamed else 0,
            folders_recreated=restored.folders_created > 0,
            entry_removed=removed,
            restored_files=1,
            file_id=file_id,
        )

    async def restore_entries(self, entry_ids: Sequence[int]) -> TrashBatchRestoreResultSchema:
        """Restore several entries; each runs in its own SAVEPOINT.

        One entry that cannot be restored stays in the basket and is reported
        as ``failed`` (or ``missing``) without undoing the others.
        """
        results: list[TrashBatchRestoreItemSchema] = []
        for entry_id in dict.fromkeys(entry_ids):
            try:
                async with self.trash.savepoint():
                    restored = await self.restore_entry(entry_id)
            except TrashEntryNotFoundError as exc:
                # The savepoint undid restore_entry's own cleanup of a file
                # entry with no file left; remove it here, outside it.
                await self._drop_empty_file_entry(entry_id)
                results.append(
                    TrashBatchRestoreItemSchema(
                        id=entry_id, status="missing", error=_batch_error_code(exc)
                    )
                )
                continue
            except KnowledgeError as exc:
                logger.info("Batch restore of basket entry %s failed: %s", entry_id, exc)
                results.append(
                    TrashBatchRestoreItemSchema(
                        id=entry_id, status="failed", error=_batch_error_code(exc)
                    )
                )
                continue
            results.append(
                TrashBatchRestoreItemSchema(
                    id=entry_id,
                    status="renamed" if restored.renamed else "restored",
                    path=restored.restored_path,
                    renamed_count=restored.renamed_files,
                )
            )
        return TrashBatchRestoreResultSchema(
            results=results,
            restored=sum(1 for item in results if item.status in {"restored", "renamed"}),
        )

    async def _drop_empty_file_entry(self, entry_id: int) -> None:
        """Remove a file entry whose file row is gone, as :meth:`restore_entry` does."""
        entry = await self.trash.get(entry_id, for_update=True)
        if entry is None or entry.kind != TRASH_KIND_FILE:
            return
        if not await self.trash.entry_files([entry.id]):
            await self.trash.delete_entries([entry.id])

    async def restore_ref(self, ref: str) -> TrashRestoreResultSchema:
        """Restore by the agent's reference: ``F7`` (a folder entry) or a file id."""
        try:
            parsed = parse_trash_ref(ref)
        except InvalidTrashRefError as exc:
            raise InvalidTrashRequestError(str(exc)) from exc
        if parsed.kind == "folder":
            entry = await self.trash.get(parsed.id)
            if entry is None or entry.kind != TRASH_KIND_FOLDER:
                raise TrashEntryNotFoundError(parsed.id)
            return await self.restore_entry(parsed.id)
        return await self.restore_file(parsed.id)

    # ----------------------------------------------------------------- purge

    async def purge_entries(self, entry_ids: Sequence[int]) -> TrashPurgePlan:
        """Delete entries forever with every version of their files (human only)."""
        ids = sorted(set(entry_ids))
        entries = await self.trash.list_by_ids(ids)
        found = {entry.id for entry in entries}
        for entry_id in ids:
            if entry_id not in found:
                raise TrashEntryNotFoundError(entry_id)
        for entry_id in ids:
            await self.trash.get(entry_id, for_update=True)
        files = await self.trash.entry_files(ids, for_update=True)
        chain = await self.trash.version_chain_ids([file.id for file in files])
        if await self.trash.count_active_jobs_for(chain):
            raise TrashEntryBusyError()
        objects = await self.trash.storage_objects(chain)
        deleted_bytes = await self.trash.total_size(chain)
        deleted_files = await self.trash.purge_files(chain)
        await self.trash.delete_entries(ids)
        still_used = await self.trash.referenced_storage_keys([key for key, _ in objects])
        await self._bump_index_version()
        return TrashPurgePlan(
            deleted_entries=len(ids),
            deleted_files=deleted_files,
            remaining_entries=await self.trash.count_entries(),
            objects=sorted(
                ((key, backend) for key, backend in objects if key not in still_used),
                key=lambda item: item[0],
            ),
            deleted_bytes=deleted_bytes,
        )

    async def purge_entries_each(self, entry_ids: Sequence[int]) -> TrashBatchPurgePlan:
        """Delete several entries forever, each in its own SAVEPOINT (human only).

        Every entry runs the single permanent delete; one that is missing or
        still being indexed is reported and the others still go.
        """
        results: list[TrashBatchPurgeItemSchema] = []
        objects: set[tuple[str, str | None]] = set()
        deleted_files = 0
        for entry_id in dict.fromkeys(entry_ids):
            try:
                async with self.trash.savepoint():
                    plan = await self.purge_entries([entry_id])
            except TrashEntryNotFoundError as exc:
                results.append(
                    TrashBatchPurgeItemSchema(
                        id=entry_id, status="missing", error=_batch_error_code(exc)
                    )
                )
                continue
            except KnowledgeError as exc:
                logger.info("Batch delete of basket entry %s failed: %s", entry_id, exc)
                results.append(
                    TrashBatchPurgeItemSchema(
                        id=entry_id, status="failed", error=_batch_error_code(exc)
                    )
                )
                continue
            objects.update(plan.objects)
            deleted_files += plan.deleted_files
            results.append(
                TrashBatchPurgeItemSchema(
                    id=entry_id, status="deleted", deleted_files=plan.deleted_files
                )
            )
        return TrashBatchPurgePlan(
            result=TrashBatchPurgeResultSchema(
                results=results,
                deleted_entries=sum(1 for item in results if item.status == "deleted"),
                deleted_files=deleted_files,
                remaining_entries=await self.trash.count_entries(),
            ),
            objects=sorted(objects, key=lambda item: (item[0], item[1] or "")),
        )

    async def purge_versions(self, file_ids: Sequence[int]) -> TrashPurgePlan:
        """Delete historical versions of live files forever (root storage cleanup).

        Each row is locked and checked again: a row that became current, was
        deleted, sits in the paper basket, is no longer the history of a live
        file (its file was moved to the basket), is the history of a basket
        file (so a restore keeps it), or is used by an active ingestion job is
        skipped.
        Current versions and basket items are never touched. Uses the same
        row, chunk, derived-row, and stored-object path as a basket purge.
        """
        requested = sorted(set(file_ids))
        rows = await self.trash.lock_historical_files(requested)
        locked = [row.id for row in rows]
        live = await self.trash.live_history_ids(locked)
        busy = {file_id for file_id in locked if file_id not in live}
        busy |= await self.trash.active_job_file_ids(locked)
        busy |= await self.trash.basket_history_ids(locked)
        ids = [row.id for row in rows if row.id not in busy]
        # Rows that still exist but were left alone; a row already gone (an
        # earlier attempt removed it) is not a skip.
        skipped = len(await self.trash.existing_file_ids(requested)) - len(ids)
        if not ids:
            return TrashPurgePlan(
                deleted_entries=0,
                deleted_files=0,
                remaining_entries=0,
                skipped_files=skipped,
            )
        objects = await self.trash.storage_objects(ids)
        deleted_bytes = sum(row.size_bytes for row in rows if row.id not in busy)
        deleted_files = await self.trash.purge_files(ids)
        still_used = await self.trash.referenced_storage_keys([key for key, _ in objects])
        await self._bump_index_version()
        return TrashPurgePlan(
            deleted_entries=0,
            deleted_files=deleted_files,
            remaining_entries=0,
            objects=sorted(
                ((key, backend) for key, backend in objects if key not in still_used),
                key=lambda item: item[0],
            ),
            deleted_bytes=deleted_bytes,
            purged_file_ids=ids,
            skipped_files=skipped,
        )

    async def purge_through(
        self,
        deleted_through: datetime,
        expected_entries: int,
    ) -> TrashPurgePlan:
        """Empty the basket as the person saw it when the confirmation opened.

        Only entries deleted at or before ``deleted_through`` go; when more of
        them exist than the person confirmed (a deletion that committed after
        the totals were read), nothing is deleted and they review it again.
        """
        ids = await self.trash.entry_ids_deleted_through(deleted_through)
        if len(ids) > expected_entries:
            raise TrashChangedError()
        if not ids:
            return TrashPurgePlan(
                deleted_entries=0,
                deleted_files=0,
                remaining_entries=await self.trash.count_entries(),
            )
        return await self.purge_entries(ids)


class TrashPurgeService:
    """Run a permanent delete in its own transaction, then delete the bytes.

    The rows are removed in one owner-scoped ``user_session`` that commits when
    its scope exits; only then are the stored originals deleted, one by one,
    and a failure there is logged quietly (the rows are already gone and an
    orphaned object is harmless).
    """

    def __init__(
        self,
        *,
        session_scope: Callable[[], AbstractAsyncContextManager[AsyncSession]],
        build_trash: Callable[[AsyncSession], Awaitable[TrashService]],
        storage: FileStorageProtocol,
    ) -> None:
        self.session_scope = session_scope
        self.build_trash = build_trash
        self.storage = storage

    async def purge_entry(self, entry_id: int) -> TrashPurgeResultSchema:
        return await self._run(lambda trash: trash.purge_entries([entry_id]))

    async def empty(
        self,
        deleted_through: datetime,
        expected_entries: int,
    ) -> TrashPurgeResultSchema:
        return await self._run(lambda trash: trash.purge_through(deleted_through, expected_entries))

    async def purge_entries(self, entry_ids: Sequence[int]) -> TrashBatchPurgeResultSchema:
        """Delete several entries forever with per-entry results, then their bytes."""
        async with self.session_scope() as session:
            trash = await self.build_trash(session)
            plan = await trash.purge_entries_each(entry_ids)
        await self._delete_objects(plan.objects)
        return plan.result

    async def _run(
        self,
        action: Callable[[TrashService], Awaitable[TrashPurgePlan]],
    ) -> TrashPurgeResultSchema:
        async with self.session_scope() as session:
            trash = await self.build_trash(session)
            plan = await action(trash)
        await self._delete_objects(plan.objects)
        return TrashPurgeResultSchema(
            deleted_entries=plan.deleted_entries,
            deleted_files=plan.deleted_files,
            remaining_entries=plan.remaining_entries,
        )

    async def _delete_objects(self, objects: Sequence[tuple[str, str | None]]) -> None:
        """Delete stored originals after the rows are gone; a failure is only logged."""
        for key, backend in objects:
            try:
                await self.storage.delete(key, backend=backend)
            except Exception:
                logger.warning("Could not delete stored object %s from %s", key, backend)


def _move_fingerprint(
    files: Sequence[FileModel],
    folders: Sequence[FolderModel],
    file_ids: Sequence[int],
    folder_paths: Sequence[str],
) -> str:
    """A digest of what one move to the basket covers: ids, counts, newest change."""
    stamps = [file.updated_at for file in files]
    stamps.extend(folder.updated_at for folder in folders)
    payload = {
        "selected_files": sorted(file_ids),
        "selected_folders": sorted(folder_paths),
        "files": sorted(file.id for file in files),
        "folders": len(folders),
        "max_folder_id": max((folder.id for folder in folders), default=None),
        "newest": max(stamps).isoformat() if stamps else None,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:32]
