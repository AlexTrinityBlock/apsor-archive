"""Save chat-composer uploads as ordinary archive files in the chat-upload folder.

An upload streams into storage and is queued like any Library upload (the
same extension and size limits, the same durable ingest job), except that the
job reserves its ``file.id`` at once so the chat message can name the file
while the worker is still indexing it. Each upload is a new file: a taken name
gets a `` (n)`` suffix instead of becoming a new version of an unrelated file.

The folder is found by ``folder.system_role = 'chat_upload'``, never by name.
It is created on the first upload (named in the person's interface language,
sent by the composer); a deleted one is created afresh on the next upload.
"""

from collections.abc import AsyncIterator
from dataclasses import replace

from sqlalchemy.exc import IntegrityError

from app.module.knowledge.domain.chat_upload_domain import (
    MAX_NAME_ATTEMPTS,
    chat_upload_file_name,
    chat_upload_folder_name,
    numbered_file_name,
    numbered_folder_name,
)
from app.module.knowledge.domain.path_domain import extension
from app.module.knowledge.exception.domain_error import (
    TreePathConflictError,
    UnsupportedFileTypeError,
)
from app.module.knowledge.model.folder_model import FOLDER_ROLE_CHAT_UPLOAD, FolderModel
from app.module.knowledge.schema.file_schema import (
    ChatUploadSchema,
    DirectorySchema,
)
from app.module.knowledge.service.file_service import ALLOWED_EXTENSIONS, FileService
from app.module.knowledge.service.ingest_job_service import IngestJobService

# The advisory path lock that serializes creating one owner's system folder.
_FOLDER_LOCK_KEY = "system-folder:chat_upload"


def _directory(folder: FolderModel) -> DirectorySchema:
    return DirectorySchema(id=folder.id, path=folder.path, name=folder.name, depth=folder.depth)


class ChatUploadService:
    """One owner's chat uploads, inside the caller's request or worker transaction."""

    def __init__(self, *, file_service: FileService, ingest_jobs: IngestJobService) -> None:
        self.file_service = file_service
        self.ingest_jobs = ingest_jobs
        self.folders = file_service.folder_repository
        self.files = file_service.file_repository

    async def folder(self) -> DirectorySchema | None:
        """The chat-upload folder, or ``None`` before the first upload."""
        folder = await self.folders.get_by_system_role(FOLDER_ROLE_CHAT_UPLOAD)
        return _directory(folder) if folder is not None else None

    async def upload(
        self,
        *,
        file_name: str | None,
        chunks: AsyncIterator[bytes],
        content_type: str | None,
        folder_name: str | None,
    ) -> ChatUploadSchema:
        """Store one upload and queue its ingest job under a reserved file id."""
        name = chat_upload_file_name(file_name)
        suffix = extension("/" + name)
        if suffix not in ALLOWED_EXTENSIONS:
            raise UnsupportedFileTypeError(suffix)
        # The provisional path only validates the name and picks the storage
        # suffix; the final path is chosen under the locks below.
        staged = await self.ingest_jobs.stage_upload_stream(
            path="/" + name,
            chunks=chunks,
            content_type=content_type,
            occurred_at=None,
        )
        try:
            folder = await self.ensure_folder(folder_name)
            path = await self._free_path(folder.path, name)
        except Exception:
            await self.ingest_jobs.discard_staged(staged)
            raise
        job = await self.ingest_jobs.enqueue_staged(
            replace(staged, path=path),
            reserve_file_id=True,
        )
        assert job.target_file_id is not None
        return ChatUploadSchema(
            file_id=job.target_file_id,
            job_id=job.id,
            folder=_directory(folder),
            path=job.path,
            file_name=job.file_name,
            mime_type=job.mime_type,
            size_bytes=job.size_bytes,
        )

    async def ensure_folder(self, folder_name: str | None) -> FolderModel:
        """Return the chat-upload folder, creating it at a free top-level name."""
        existing = await self.folders.get_by_system_role(FOLDER_ROLE_CHAT_UPLOAD)
        if existing is not None:
            return existing
        await self.ingest_jobs.lock_path(_FOLDER_LOCK_KEY)
        existing = await self.folders.get_by_system_role(FOLDER_ROLE_CHAT_UPLOAD)
        if existing is not None:
            return existing
        base = chat_upload_folder_name(folder_name)
        for number in range(1, MAX_NAME_ATTEMPTS + 1):
            name = numbered_folder_name(base, number)
            path = "/" + name
            if await self.folders.get_by_path(path) is not None:
                continue
            if await self.files.get_current_by_path(path) is not None:
                continue
            folder = FolderModel(
                parent_id=None,
                path=path,
                name=name,
                depth=1,
                system_role=FOLDER_ROLE_CHAT_UPLOAD,
            )
            try:
                async with self.ingest_jobs.repository.session.begin_nested():
                    await self.folders.add(folder)
            except IntegrityError:
                # A normal folder took the path in the meantime: try the next.
                continue
            await self.file_service.bump_index_version()
            return folder
        raise TreePathConflictError("/" + base)

    async def _free_path(self, folder_path: str, name: str) -> str:
        """The first ``name`` variant in the folder that no file, folder, or job holds.

        Each candidate's path lock is held until the transaction ends, so two
        uploads of the same name pick different paths.
        """
        for number in range(1, MAX_NAME_ATTEMPTS + 1):
            candidate = self.file_service.normalize_path(
                f"{folder_path}/{numbered_file_name(name, number)}"
            )
            await self.ingest_jobs.lock_path(candidate)
            if await self.files.get_current_by_path(candidate) is not None:
                continue
            if await self.folders.get_by_path(candidate) is not None:
                continue
            if await self.ingest_jobs.active_job_for_path(candidate) is not None:
                continue
            return candidate
        raise TreePathConflictError(f"{folder_path}/{name}")


__all__ = ["ChatUploadService"]
