"""SQLAlchemy persistence for files.

Every repository instance is bound to one owner. Reads and writes always carry
``user_id = :user_id`` even though row-level security already scopes the
transaction: the SQL predicate is the primary isolation boundary and RLS is the
defense-in-depth layer.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.storage_cleanup_model import StorageCleanupTombstoneModel
from app.shared.time import utcnow

# The most supersede steps a version lookup follows.
VERSION_CHAIN_MAX_DEPTH = 10_000


class FileRepository:
    """Queries over one owner's file table; no business decisions live here."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def add(self, file: FileModel) -> FileModel:
        file.user_id = self.user_id
        self.session.add(file)
        await self.session.flush()
        return file

    async def flush(self) -> None:
        await self.session.flush()

    async def mark_not_current(self, file: FileModel) -> None:
        file.is_current = False
        file.updated_at = utcnow()
        await self.session.flush()

    async def delete(self, file: FileModel) -> None:
        """Remove an unpublished file row after a failed ingestion."""
        await self.session.delete(file)
        await self.session.flush()

    async def update_location(
        self,
        file: FileModel,
        *,
        path: str,
        file_name: str,
    ) -> None:
        """Move one current file record in place without starting a new version."""
        file.raw_file_path = path
        file.file_name = file_name
        file.updated_at = utcnow()
        await self.session.flush()

    async def get_by_id(self, file_id: int) -> FileModel | None:
        statement = select(FileModel).where(
            FileModel.id == file_id,
            FileModel.user_id == self.user_id,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def current_in_chain(self, file_id: int) -> FileModel | None:
        """The current version among the published versions that replaced ``file_id``.

        One recursive query follows ``supersedes_file_id`` forward from
        ``file_id`` (itself included) through published rows of this owner,
        at most ``VERSION_CHAIN_MAX_DEPTH`` steps, and returns the current
        row (deleted or not); ``None`` when the line has no current row.
        """
        start = (
            select(FileModel.id.label("id"), literal(0).label("depth"))
            .where(FileModel.id == file_id, FileModel.user_id == self.user_id)
            .cte("version_chain", recursive=True)
        )
        step = aliased(FileModel)
        chain = start.union_all(
            select(step.id, start.c.depth + 1).where(
                step.supersedes_file_id == start.c.id,
                step.user_id == self.user_id,
                step.staging_token.is_(None),
                start.c.depth < VERSION_CHAIN_MAX_DEPTH,
            )
        )
        statement = (
            select(FileModel)
            .join(chain, FileModel.id == chain.c.id)
            .where(FileModel.is_current.is_(True), FileModel.staging_token.is_(None))
            .order_by(chain.c.depth.desc(), FileModel.id)
            .limit(1)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def is_cleaned_up_version(self, file_id: int) -> bool:
        """Whether a storage cleanup removed this file version (owner's tombstone)."""
        statement = select(StorageCleanupTombstoneModel.file_id).where(
            StorageCleanupTombstoneModel.user_id == self.user_id,
            StorageCleanupTombstoneModel.file_id == file_id,
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def get_current_by_path(self, path: str) -> FileModel | None:
        statement = select(FileModel).where(
            FileModel.user_id == self.user_id,
            FileModel.raw_file_path == path,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_current_for_update(self, file_id: int) -> FileModel | None:
        """Lock the given file row so a versioned content update fits in one transaction."""
        statement = (
            select(FileModel)
            .where(
                FileModel.id == file_id,
                FileModel.user_id == self.user_id,
            )
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_current_by_path_for_update(self, path: str) -> FileModel | None:
        """Lock the current row at a path so re-ingest publish can re-check it."""
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.raw_file_path == path,
                FileModel.is_current.is_(True),
                FileModel.deleted_at.is_(None),
            )
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_by_ids(self, file_ids: Sequence[int]) -> list[FileModel]:
        if not file_ids:
            return []
        statement = select(FileModel).where(
            FileModel.user_id == self.user_id,
            FileModel.id.in_(file_ids),
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def list_current_for_update(
        self,
        *,
        file_ids: Sequence[int],
        folder_paths: Sequence[str],
    ) -> list[FileModel]:
        """Lock the selected current files and every current file under the selected folders."""
        conditions: list[ColumnElement[bool]] = [FileModel.id.in_(file_ids)] if file_ids else []
        conditions.extend(
            FileModel.raw_file_path.startswith(f"{folder.rstrip('/')}/", autoescape=True)
            for folder in folder_paths
        )
        if not conditions:
            return []
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.is_current.is_(True),
                FileModel.deleted_at.is_(None),
                or_(*conditions),
            )
            .with_for_update()
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def list_current_under(self, directory: str) -> list[FileModel]:
        """Every current file anywhere below ``directory``, in path order."""
        prefix = self._directory_prefix(directory)
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.is_current.is_(True),
                FileModel.deleted_at.is_(None),
                func.starts_with(FileModel.raw_file_path, prefix),
            )
            .order_by(FileModel.raw_file_path)
        )
        return list((await self.session.execute(statement)).scalars().all())

    @staticmethod
    def _directory_prefix(directory: str) -> str:
        return "/" if directory == "/" else f"{directory.rstrip('/')}/"

    async def list_files_in_directory(self, directory: str) -> list[FileModel]:
        prefix = self._directory_prefix(directory)
        statement = select(FileModel).where(
            FileModel.user_id == self.user_id,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
            FileModel.raw_file_path.startswith(prefix, autoescape=True),
            func.strpos(func.substr(FileModel.raw_file_path, len(prefix) + 1), "/") == 0,
        )
        statement = statement.order_by(FileModel.file_name)
        return list((await self.session.execute(statement)).scalars().all())

    async def search_paths(self, prefix: str, query: str, limit: int) -> list[FileModel]:
        scoped_prefix = "/" if prefix == "/" else f"{prefix.rstrip('/')}/"
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.is_current.is_(True),
                FileModel.deleted_at.is_(None),
                FileModel.raw_file_path.startswith(scoped_prefix, autoescape=True),
                or_(
                    FileModel.raw_file_path.icontains(query, autoescape=True),
                    func.similarity(FileModel.raw_file_path, query) > 0.12,
                ),
            )
            .order_by(
                func.similarity(FileModel.raw_file_path, query).desc(),
                FileModel.updated_at.desc(),
            )
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def list_updated_in_range(self, start: datetime, end: datetime) -> list[FileModel]:
        statement = (
            select(FileModel)
            .where(
                FileModel.user_id == self.user_id,
                FileModel.is_current.is_(True),
                FileModel.deleted_at.is_(None),
                FileModel.updated_at >= start,
                FileModel.updated_at < end,
            )
            .order_by(FileModel.updated_at)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def count_current(self) -> int:
        statement = select(func.count(FileModel.id)).where(
            FileModel.user_id == self.user_id,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def count_current_under(self, directory: str) -> int:
        """Current files anywhere inside ``directory``; no row is locked."""
        statement = select(func.count(FileModel.id)).where(
            FileModel.user_id == self.user_id,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
            func.starts_with(FileModel.raw_file_path, self._directory_prefix(directory)),
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def count_current_in_directory(self, directory: str) -> int:
        prefix = self._directory_prefix(directory)
        statement = select(func.count(FileModel.id)).where(
            FileModel.user_id == self.user_id,
            FileModel.is_current.is_(True),
            FileModel.deleted_at.is_(None),
            FileModel.raw_file_path.startswith(prefix, autoescape=True),
            func.strpos(func.substr(FileModel.raw_file_path, len(prefix) + 1), "/") == 0,
        )
        return int((await self.session.execute(statement)).scalar_one())
