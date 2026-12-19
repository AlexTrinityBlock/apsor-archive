"""Find or create one of the account's system folders by role.

A system folder (``folder.system_role``: ``chat_upload`` or ``downloads``) is
found by its role, never by its name, and is created on demand at the root
under its canonical path (``system_folder_domain.SYSTEM_FOLDER_PATHS``). An
ordinary folder already at that path becomes the system folder (it gains the
role and keeps its contents). Creation is serialized per role with an advisory
path lock, which also holds the owner's file-tree lock shared, so no move can
change the root while the folder is chosen. Once it exists the folder is
locked (``refuse_system_folders``), so its path never changes.
"""

from sqlalchemy.exc import IntegrityError

from app.module.knowledge.domain.path_domain import file_name
from app.module.knowledge.domain.system_folder_domain import system_folder_path
from app.module.knowledge.exception.domain_error import TreePathConflictError
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.ingest_job_service import IngestJobService


class SystemFolderService:
    """One owner's system folders, inside the caller's request or worker transaction."""

    def __init__(self, *, file_service: FileService, ingest_jobs: IngestJobService) -> None:
        self.file_service = file_service
        self.ingest_jobs = ingest_jobs
        self.folders = file_service.folder_repository
        self.files = file_service.file_repository

    async def get(self, role: str) -> FolderModel | None:
        """The folder that carries ``role``, or ``None`` before it is needed."""
        return await self.folders.get_by_system_role(role)

    async def ensure(self, role: str) -> FolderModel:
        """Return the folder that carries ``role``, creating it at its canonical path."""
        existing = await self.folders.get_by_system_role(role)
        if existing is not None:
            return existing
        await self.ingest_jobs.lock_path(f"system-folder:{role}")
        existing = await self.folders.get_by_system_role(role)
        if existing is not None:
            return existing
        path = system_folder_path(role)
        if await self.files.get_current_by_path(path) is not None:
            raise TreePathConflictError(path)
        folder = await self._adopt(path, role)
        if folder is None:
            folder = FolderModel(
                parent_id=None,
                path=path,
                name=file_name(path),
                depth=1,
                system_role=role,
            )
            try:
                async with self.ingest_jobs.repository.session.begin_nested():
                    await self.folders.add(folder)
            except IntegrityError:
                # An ordinary folder took the path in the meantime: adopt it.
                folder = await self._adopt(path, role)
                if folder is None:
                    raise TreePathConflictError(path) from None
        await self.file_service.bump_index_version()
        return folder

    async def _adopt(self, path: str, role: str) -> FolderModel | None:
        """Give ``role`` to the ordinary folder at ``path``, if there is one."""
        locked = [item for item in await self.folders.list_for_update([path]) if item.path == path]
        if not locked:
            return None
        folder = locked[0]
        folder.system_role = role
        await self.file_service.file_repository.flush()
        return folder


__all__ = ["SystemFolderService"]
