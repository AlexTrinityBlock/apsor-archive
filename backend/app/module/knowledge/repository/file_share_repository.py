"""SQLAlchemy persistence for read-only file and folder shares.

Two repositories, each bound to one acting account:

- ``FileShareRepository`` is the owner side. Every statement carries
  ``user_id = :owner`` and runs under the ordinary owner policy.
- ``SharedItemRepository`` is the recipient side. It reads share rows addressed
  to the recipient and, inside :func:`share_recipient_scope`, the owner's shared
  file and folder rows. Every statement repeats the share boundary in SQL
  (owner id, current/not-deleted, inside the shared root) so the explicit
  predicate stays the primary check and RLS the defense in depth.
"""

from collections.abc import Sequence

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.infrastructure.database.session import share_recipient_scope
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import (
    SHARE_KIND_FILE,
    SHARE_KIND_FOLDER,
    FileShareModel,
)
from app.module.knowledge.model.folder_model import FolderModel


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
                    func.strpos(func.substr(FileModel.raw_file_path, len(prefix) + 1), "/")
                    == 0,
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
