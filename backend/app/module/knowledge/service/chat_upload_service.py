"""Save chat-composer uploads as ordinary archive files in the chat-upload folder.

An upload streams into storage and is queued like any Library upload (the
same extension and size limits, the same durable ingest job), except that the
job reserves its ``file.id`` at once so the chat message can name the file
while the worker is still indexing it. Each upload is a new file: a taken name
gets a `` (n)`` suffix instead of becoming a new version of an unrelated file.

The folder is the ``chat_upload`` system folder (``SystemFolderService``):
found by its role, never by name, created on the first upload at its
canonical root path ``/Chat uploads`` (the interface shows a localized label),
and locked against rename, move, and delete.
"""

from collections.abc import AsyncIterator
from dataclasses import replace

from app.module.knowledge.domain.chat_upload_domain import (
    MAX_NAME_ATTEMPTS,
    chat_upload_file_name,
    numbered_file_name,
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
from app.module.knowledge.service.file_service import (
    ALLOWED_EXTENSIONS,
    FileService,
    directory_schema,
)
from app.module.knowledge.service.ingest_job_service import IngestJobService
from app.module.knowledge.service.system_folder_service import SystemFolderService


class ChatUploadService:
    """One owner's chat uploads, inside the caller's request or worker transaction."""

    def __init__(self, *, file_service: FileService, ingest_jobs: IngestJobService) -> None:
        self.file_service = file_service
        self.ingest_jobs = ingest_jobs
        self.folders = file_service.folder_repository
        self.files = file_service.file_repository
        self.system_folders = SystemFolderService(
            file_service=file_service, ingest_jobs=ingest_jobs
        )

    async def folder(self) -> DirectorySchema | None:
        """The chat-upload folder, or ``None`` before the first upload."""
        folder = await self.system_folders.get(FOLDER_ROLE_CHAT_UPLOAD)
        return directory_schema(folder) if folder is not None else None

    async def upload(
        self,
        *,
        file_name: str | None,
        chunks: AsyncIterator[bytes],
        content_type: str | None,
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
            folder = await self.ensure_folder()
            path = await self.free_path(folder.path, name)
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
            folder=directory_schema(folder),
            path=job.path,
            file_name=job.file_name,
            mime_type=job.mime_type,
            size_bytes=job.size_bytes,
        )

    async def ensure_folder(self) -> FolderModel:
        """Return the chat-upload system folder, creating it at ``/Chat uploads``."""
        return await self.system_folders.ensure(FOLDER_ROLE_CHAT_UPLOAD)

    async def free_path(self, folder_path: str, name: str) -> str:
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
