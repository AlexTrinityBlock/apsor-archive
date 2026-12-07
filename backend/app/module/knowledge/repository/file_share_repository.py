"""SQLAlchemy persistence for read-only file and folder shares.

Two repositories, each bound to one acting account:

- ``FileShareRepository`` is the owner side. Every statement carries
  ``user_id = :owner`` and runs under the ordinary owner policy.
- ``SharedItemRepository`` is the recipient side. It reads share rows addressed
  to the recipient and, inside :func:`share_recipient_scope`, the owner's shared
  file and folder rows and the current chunks of shared files (shared search).
  Every statement repeats the share boundary in SQL (owner id,
  current/not-deleted, inside the shared root) so the explicit predicate stays
  the primary check and RLS the defense in depth.
"""

from collections.abc import Sequence

from sqlalchemy import ColumnElement, and_, delete, exists, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.infrastructure.database.session import share_recipient_scope
from app.module.knowledge.domain.vector_recall_domain import prepare_query
from app.module.knowledge.model.chunk_model import SOURCE_FILE, ChunkModel
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import (
    SHARE_KIND_FILE,
    SHARE_KIND_FOLDER,
    FileShareModel,
)
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.protocol.chunk_repository_protocol import VectorCandidate
from app.module.knowledge.protocol.file_share_repository_protocol import SharedFileChunk
from app.module.knowledge.repository.chunk_repository import (
    embedding_space_filters,
    ranked_vector_scores,
)

# The chunk columns a recipient may receive: text and position only. Never the
# owner's contextual-retrieval ``context`` and never the vector itself.
_SHARED_CHUNK_COLUMNS = (
    ChunkModel.id,
    ChunkModel.user_id,
    ChunkModel.source_id,
    ChunkModel.chunk_index,
    ChunkModel.content,
    ChunkModel.page_start,
    ChunkModel.page_end,
    ChunkModel.char_start,
    ChunkModel.char_end,
    ChunkModel.char_count,
    ChunkModel.token_count,
)


def _under(column: InstrumentedAttribute[str], root: str) -> ColumnElement[bool]:
    """Exact prefix test; ``LIKE`` would treat ``%`` and ``_`` in names as wildcards."""
    return func.starts_with(column, f"{root.rstrip('/')}/")


class FileShareRepository:
    """Queries over one owner's outgoing shares; no business decisions live here."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def add(self, share: FileShareModel) -> FileShareModel:
        share.user_id = self.user_id
        self.session.add(share)
        await self.session.flush()
        return share

    async def get(self, share_id: int) -> FileShareModel | None:
        statement = select(FileShareModel).where(
            FileShareModel.id == share_id,
            FileShareModel.user_id == self.user_id,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def find(
        self,
        *,
        file_id: int | None,
        folder_id: int | None,
        recipient_user_id: int,
    ) -> FileShareModel | None:
        statement = select(FileShareModel).where(
            FileShareModel.user_id == self.user_id,
            FileShareModel.recipient_user_id == recipient_user_id,
            FileShareModel.file_id == file_id
            if file_id is not None
            else FileShareModel.folder_id == folder_id,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_for_item(
        self,
        *,
        file_id: int | None,
        folder_id: int | None,
    ) -> list[FileShareModel]:
        statement = (
            select(FileShareModel)
            .where(
                FileShareModel.user_id == self.user_id,
                FileShareModel.file_id == file_id
                if file_id is not None
                else FileShareModel.folder_id == folder_id,
            )
            .order_by(FileShareModel.created_at, FileShareModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def list_folder_shares(self) -> list[FileShareModel]:
        """Every folder share this owner granted (a move checks who gains or loses access)."""
        statement = (
            select(FileShareModel)
            .where(
                FileShareModel.user_id == self.user_id,
                FileShareModel.item_kind == SHARE_KIND_FOLDER,
            )
            .order_by(FileShareModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def delete(self, share: FileShareModel) -> None:
        await self.session.execute(
            delete(FileShareModel).where(
                FileShareModel.id == share.id,
                FileShareModel.user_id == self.user_id,
            )
        )


class SharedItemRepository:
    """Recipient-side reads; bound to the recipient account."""

    def __init__(self, session: AsyncSession, recipient_user_id: int) -> None:
        self.session = session
        self.recipient_user_id = recipient_user_id

    async def list_received(self) -> list[FileShareModel]:
        statement = (
            select(FileShareModel)
            .where(FileShareModel.recipient_user_id == self.recipient_user_id)
            .order_by(FileShareModel.created_at.desc(), FileShareModel.id.desc())
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def get_received(self, share_id: int) -> FileShareModel | None:
        statement = select(FileShareModel).where(
            FileShareModel.id == share_id,
            FileShareModel.recipient_user_id == self.recipient_user_id,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    @staticmethod
    def _file_boundary(share: FileShareModel) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = [
            FileModel.user_id == share.user_id,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
        ]
        if share.item_kind == SHARE_KIND_FILE:
            conditions.append(FileModel.id == share.file_id)
        elif share.folder_path is not None:
            conditions.append(_under(FileModel.raw_file_path, share.folder_path))
        else:  # pragma: no cover - the CHECK constraint makes this impossible
            conditions.append(FileModel.id.is_(None))
        return conditions

    @staticmethod
    def _folder_boundary(share: FileShareModel) -> list[ColumnElement[bool]]:
        if share.item_kind != SHARE_KIND_FOLDER or share.folder_path is None:
            return [FolderModel.id.is_(None)]
        return [
            FolderModel.user_id == share.user_id,
            or_(
                FolderModel.path == share.folder_path,
                _under(FolderModel.path, share.folder_path),
            ),
        ]

    async def shared_files_by_ids(
        self,
        shares: Sequence[FileShareModel],
    ) -> dict[int, FileModel]:
        """Resolve file shares to their current rows, keyed by share id."""
        result: dict[int, FileModel] = {}
        async with share_recipient_scope(self.session):
            for share in shares:
                if share.item_kind != SHARE_KIND_FILE:
                    continue
                statement = select(FileModel).where(*self._file_boundary(share))
                row = (await self.session.execute(statement)).scalar_one_or_none()
                if row is not None:
                    result[share.id] = row
        return result

    async def shared_root_folders(
        self,
        shares: Sequence[FileShareModel],
    ) -> dict[int, FolderModel]:
        """Resolve folder shares to their root folder rows, keyed by share id."""
        result: dict[int, FolderModel] = {}
        async with share_recipient_scope(self.session):
            for share in shares:
                if share.item_kind != SHARE_KIND_FOLDER or share.folder_id is None:
                    continue
                statement = select(FolderModel).where(
                    *self._folder_boundary(share),
                    FolderModel.id == share.folder_id,
                )
                row = (await self.session.execute(statement)).scalar_one_or_none()
                if row is not None:
                    result[share.id] = row
        return result

    async def get_file(self, share: FileShareModel, file_id: int) -> FileModel | None:
        async with share_recipient_scope(self.session):
            statement = select(FileModel).where(
                *self._file_boundary(share),
                FileModel.id == file_id,
            )
            return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_folder(self, share: FileShareModel, path: str) -> FolderModel | None:
        async with share_recipient_scope(self.session):
            statement = select(FolderModel).where(
                *self._folder_boundary(share),
                FolderModel.path == path,
            )
            return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_child_folders(
        self,
        share: FileShareModel,
        parent: FolderModel,
    ) -> list[FolderModel]:
        async with share_recipient_scope(self.session):
            statement = (
                select(FolderModel)
                .where(*self._folder_boundary(share), FolderModel.parent_id == parent.id)
                .order_by(FolderModel.name)
            )
            return list((await self.session.execute(statement)).scalars().all())

    async def list_files_in_folder(
        self,
        share: FileShareModel,
        directory: str,
    ) -> list[FileModel]:
        prefix = f"{directory.rstrip('/')}/"
        async with share_recipient_scope(self.session):
            statement = (
                select(FileModel)
                .where(
                    *self._file_boundary(share),
                    func.starts_with(FileModel.raw_file_path, prefix),
                    func.strpos(func.substr(FileModel.raw_file_path, len(prefix) + 1), "/") == 0,
                )
                .order_by(FileModel.file_name)
            )
            return list((await self.session.execute(statement)).scalars().all())

    async def list_subtree(
        self,
        share: FileShareModel,
        directory: str,
    ) -> tuple[list[FolderModel], list[FileModel]]:
        """Every folder at or below ``directory`` and every current file under it."""
        async with share_recipient_scope(self.session):
            folders = (
                await self.session.execute(
                    select(FolderModel)
                    .where(
                        *self._folder_boundary(share),
                        or_(FolderModel.path == directory, _under(FolderModel.path, directory)),
                    )
                    .order_by(FolderModel.depth, FolderModel.path)
                )
            ).scalars()
            folder_rows = list(folders.all())
            files = (
                await self.session.execute(
                    select(FileModel)
                    .where(
                        *self._file_boundary(share),
                        _under(FileModel.raw_file_path, directory),
                    )
                    .order_by(FileModel.raw_file_path)
                )
            ).scalars()
            return folder_rows, list(files.all())

    # -- shared search ------------------------------------------------------

    @classmethod
    def _shared_chunk_filters(
        cls,
        shares: Sequence[FileShareModel],
    ) -> list[ColumnElement[bool]]:
        """Current, non-staged file chunks of a file some share covers.

        Mirrors ``chunk_share_read``: the parent file must be current, not
        deleted (nor in the paper basket), owned by the share's owner, and the
        shared file itself or inside the shared folder subtree.
        """
        covered = [and_(*cls._file_boundary(share)) for share in shares]
        return [
            ChunkModel.source_kind == SOURCE_FILE,
            ChunkModel.is_current.is_(True),
            ChunkModel.rebuild_job_id.is_(None),
            ChunkModel.user_id.in_(sorted({share.user_id for share in shares})),
            exists(
                select(FileModel.id).where(
                    FileModel.id == ChunkModel.source_id,
                    FileModel.user_id == ChunkModel.user_id,
                    or_(*covered) if covered else false(),
                )
            ),
        ]

    @staticmethod
    def _shared_chunk(row: object) -> SharedFileChunk:
        values = row._mapping  # type: ignore[attr-defined]
        return SharedFileChunk(
            id=int(values["id"]),
            user_id=int(values["user_id"]),
            source_id=int(values["source_id"]),
            chunk_index=int(values["chunk_index"]),
            content=str(values["content"]),
            page_start=values["page_start"],
            page_end=values["page_end"],
            char_start=values["char_start"],
            char_end=values["char_end"],
            char_count=int(values["char_count"]),
            token_count=int(values["token_count"]),
        )

    async def shared_file_vector_candidates(
        self,
        shares: Sequence[FileShareModel],
        embedding: Sequence[float],
        *,
        model: str,
        limit: int,
    ) -> list[VectorCandidate]:
        """The exact top ``limit`` shared file chunks by the same dot product.

        The scoring statement is the owner's exact one (``ranked_vector_scores``)
        over the same embedding space (``embedding_space_filters``: the active
        model at the query's dimension); only the share predicate differs, so
        a shared chunk and an own chunk of the same text score the same. A
        sharing owner's chunk of another model or dimension is left out. No
        threshold: the top ``limit`` return. Always exact, never HNSW.
        """
        if not shares or limit <= 0:
            return []
        query = prepare_query(embedding, model)
        if query is None:
            return []
        statement = ranked_vector_scores(
            [
                ChunkModel.embedding.is_not(None),
                *embedding_space_filters(query.model, query.dimension),
                *self._shared_chunk_filters(shares),
            ],
            query,
            limit,
        )
        async with share_recipient_scope(self.session):
            rows = (await self.session.execute(statement)).all()
        return [
            VectorCandidate(chunk_id=int(chunk_id), source_kind=str(kind), score=float(score))
            for chunk_id, kind, score in rows
        ]

    async def shared_file_chunks(
        self,
        shares: Sequence[FileShareModel],
        chunk_ids: Sequence[int],
    ) -> list[SharedFileChunk]:
        """Hydrate recalled shared chunks: text and position, nothing else."""
        if not shares or not chunk_ids:
            return []
        statement = select(*_SHARED_CHUNK_COLUMNS).where(
            ChunkModel.id.in_(tuple(chunk_ids)),
            *self._shared_chunk_filters(shares),
        )
        async with share_recipient_scope(self.session):
            rows = (await self.session.execute(statement)).all()
        return [self._shared_chunk(row) for row in rows]

    async def shared_files_for_search(
        self,
        shares: Sequence[FileShareModel],
        file_ids: Sequence[int],
    ) -> list[FileModel]:
        """The current shared file rows behind shared hits."""
        if not shares or not file_ids:
            return []
        covered = [and_(*self._file_boundary(share)) for share in shares]
        statement = select(FileModel).where(FileModel.id.in_(tuple(file_ids)), or_(*covered))
        async with share_recipient_scope(self.session):
            return list((await self.session.execute(statement)).scalars().all())

    async def shared_file_rows(
        self,
        share: FileShareModel,
        file_id: int,
    ) -> list[SharedFileChunk]:
        """Every current chunk of one shared file, in order (text and position only).

        What a reader needs to rebuild the file's text, as ``page_rows`` gives
        an owner: never a staged rebuild row, never ``context`` or the vector.
        """
        filters = [ChunkModel.source_id == file_id, *self._shared_chunk_filters([share])]
        async with share_recipient_scope(self.session):
            rows = (
                await self.session.execute(
                    select(*_SHARED_CHUNK_COLUMNS)
                    .where(*filters)
                    .order_by(ChunkModel.chunk_index, ChunkModel.id)
                )
            ).all()
        return [self._shared_chunk(row) for row in rows]
