"""Read-only sharing of one file or one folder subtree with another account.

``FileShareService`` is the owner side: grant, list, and revoke shares of the
owner's own current file or folder. ``SharedWithMeService`` is the recipient
side: list what is shared with the caller, browse inside a shared folder,
download bytes (one file or a streamed ZIP), and copy a shared item into the
caller's own archive through ordinary durable ingestion jobs.

Shared files are searchable by their recipient: ``SharedFileSearch``
(``shared_search_service.py``) recalls their current chunks for Search and the
agent, and ``SharedWithMeService.read_shared_chunks`` lets the agent's
``read_file`` open such a hit. Memories, summaries, history, and chats still
have no share policy.
"""

from app.module.knowledge.domain.path_domain import (
    InvalidPathValueError,
    extension,
    normalize_directory_path,
    normalize_file_path,
)
from app.module.knowledge.domain.share_domain import (
    MAX_SHARES_PER_ITEM,
    SHARED_COPY_MAX_BYTES,
    SHARED_COPY_MAX_FILES,
    AccountRef,
    relative_depth,
    share_specificity,
    to_owner_path,
    to_relative_path,
)
from app.module.knowledge.exception.domain_error import (
    FileContentUnavailableError,
    FileRecordNotFoundError,
    InvalidChunkWindowError,
    InvalidPathError,
    PathNotFoundError,
    SharedCopyTooLargeError,
    ShareLimitReachedError,
    ShareNotFoundError,
    ShareRecipientInvalidError,
    TreePathConflictError,
)
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import (
    SHARE_KIND_FILE,
    SHARE_KIND_FOLDER,
    SHARE_PERMISSION_READ,
    FileShareModel,
)
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.protocol.account_directory_protocol import AccountDirectoryProtocol
from app.module.knowledge.protocol.file_repository_protocol import FileRepositoryProtocol
from app.module.knowledge.protocol.file_share_repository_protocol import (
    FileShareRepositoryProtocol,
    SharedItemRepositoryProtocol,
)
from app.module.knowledge.protocol.folder_repository_protocol import FolderRepositoryProtocol
from app.module.knowledge.schema.file_schema import ChunkSchema, FileChunksSchema
from app.module.knowledge.schema.share_schema import (
    ShareAccountSchema,
    SharedCopyResultSchema,
    SharedDirectorySchema,
    SharedFileChunksSchema,
    SharedFileSchema,
    SharedItemListSchema,
    SharedItemSchema,
    SharedListingSchema,
    ShareListSchema,
    ShareSchema,
)
from app.module.knowledge.service.file_service import ALLOWED_EXTENSIONS, FileService
from app.module.knowledge.service.ingest_job_service import IngestJobService, StagedUpload
from app.module.knowledge.service.shared_search_service import shared_origin
from app.module.knowledge.service.zip_stream import ZipEntry
from app.shared.byte_stream import ByteStream


def _account(ref: AccountRef) -> ShareAccountSchema:
    return ShareAccountSchema(
        user_id=ref.user_id,
        username=ref.username,
        display_name=ref.display_name,
    )


def _normalized_directory(raw: str) -> str:
    try:
        return normalize_directory_path(raw)
    except InvalidPathValueError as exc:
        raise InvalidPathError(str(exc)) from exc


def _normalized_file(raw: str) -> str:
    try:
        return normalize_file_path(raw)
    except InvalidPathValueError as exc:
        raise InvalidPathError(str(exc)) from exc


class FileShareService:
    """The owner's grants: share, list, and revoke."""

    def __init__(
        self,
        *,
        user_id: int,
        share_repository: FileShareRepositoryProtocol,
        file_repository: FileRepositoryProtocol,
        folder_repository: FolderRepositoryProtocol,
        directory: AccountDirectoryProtocol,
    ) -> None:
        self.user_id = user_id
        self.share_repository = share_repository
        self.file_repository = file_repository
        self.folder_repository = folder_repository
        self.directory = directory

    async def _resolve_item(
        self,
        *,
        file_id: int | None,
        folder_path: str | None,
    ) -> tuple[FileModel | None, FolderModel | None]:
        if file_id is not None:
            file = await self.file_repository.get_by_id(file_id)
            if file is None or not file.is_current or file.deleted_at is not None:
                raise FileRecordNotFoundError(file_id)
            return file, None
        if folder_path is None:  # pragma: no cover - the schema requires one
            raise InvalidPathError("Provide a file or a folder to share.")
        normalized = _normalized_directory(folder_path)
        if normalized == "/":
            raise InvalidPathError("The archive root cannot be shared; share a folder.")
        folder = await self.folder_repository.get_by_path(normalized)
        if folder is None:
            raise PathNotFoundError(normalized)
        return None, folder

    def _to_schema(self, share: FileShareModel, recipient: AccountRef) -> ShareSchema:
        return ShareSchema(
            id=share.id,
            item_kind=SHARE_KIND_FILE if share.item_kind == SHARE_KIND_FILE else SHARE_KIND_FOLDER,
            file_id=share.file_id,
            folder_path=share.folder_path,
            permission=SHARE_PERMISSION_READ,
            recipient=_account(recipient),
            created_at=share.created_at,
        )

    async def list_shares(
        self,
        *,
        file_id: int | None,
        folder_path: str | None,
    ) -> ShareListSchema:
        file, folder = await self._resolve_item(file_id=file_id, folder_path=folder_path)
        shares = await self.share_repository.list_for_item(
            file_id=file.id if file is not None else None,
            folder_id=folder.id if folder is not None else None,
        )
        accounts = await self.directory.get_many([share.recipient_user_id for share in shares])
        return ShareListSchema(
            shares=[
                self._to_schema(share, accounts[share.recipient_user_id])
                for share in shares
                if share.recipient_user_id in accounts
            ]
        )

    async def create_share(
        self,
        *,
        file_id: int | None,
        folder_path: str | None,
        recipient_user_id: int,
    ) -> ShareSchema:
        """Grant read access; granting an existing share again returns it."""
        if recipient_user_id == self.user_id:
            raise ShareRecipientInvalidError()
        recipient = await self.directory.get_active(recipient_user_id)
        if recipient is None:
            raise ShareRecipientInvalidError()
        file, folder = await self._resolve_item(file_id=file_id, folder_path=folder_path)
        target_file_id = file.id if file is not None else None
        target_folder_id = folder.id if folder is not None else None

        existing = await self.share_repository.find(
            file_id=target_file_id,
            folder_id=target_folder_id,
            recipient_user_id=recipient_user_id,
        )
        if existing is not None:
            return self._to_schema(existing, recipient)
        current = await self.share_repository.list_for_item(
            file_id=target_file_id,
            folder_id=target_folder_id,
        )
        if len(current) >= MAX_SHARES_PER_ITEM:
            raise ShareLimitReachedError(MAX_SHARES_PER_ITEM)

        share = FileShareModel(
            recipient_user_id=recipient_user_id,
            item_kind=SHARE_KIND_FILE if file is not None else SHARE_KIND_FOLDER,
            file_id=target_file_id,
            folder_id=target_folder_id,
            folder_path=folder.path if folder is not None else None,
            permission=SHARE_PERMISSION_READ,
        )
        # The partial unique indexes reject a concurrent identical grant; that
        # rare race fails the request rather than creating a duplicate.
        share = await self.share_repository.add(share)
        return self._to_schema(share, recipient)

    async def delete_share(self, share_id: int) -> None:
        """Revoke one grant. Only the owner's own share rows are visible here."""
        share = await self.share_repository.get(share_id)
        if share is None:
            raise ShareNotFoundError(share_id)
        await self.share_repository.delete(share)


class SharedWithMeService:
    """A recipient's read-only view of items other accounts shared with them."""

    def __init__(
        self,
        *,
        user_id: int,
        shared_repository: SharedItemRepositoryProtocol,
        directory: AccountDirectoryProtocol,
        file_service: FileService,
        ingest_job_service: IngestJobService | None = None,
    ) -> None:
        self.user_id = user_id
        self.shared_repository = shared_repository
        self.directory = directory
        # ``file_service`` is the caller's own file service: it reads stored
        # bytes for rows already authorized by the share policies and creates
        # folders in the caller's own archive when copying.
        self.file_service = file_service
        self.ingest_job_service = ingest_job_service

    async def _share(self, share_id: int) -> tuple[FileShareModel, AccountRef]:
        share = await self.shared_repository.get_received(share_id)
        if share is None:
            raise ShareNotFoundError(share_id)
        owner = await self.directory.get_active(share.user_id)
        if owner is None:
            # A disabled owner's shares are hidden, not deleted.
            raise ShareNotFoundError(share_id)
        return share, owner

    async def _root_folder(self, share: FileShareModel) -> FolderModel:
        roots = await self.shared_repository.shared_root_folders([share])
        root = roots.get(share.id)
        if root is None:
            raise ShareNotFoundError(share.id)
        return root

    @staticmethod
    def _file_schema(file: FileModel, path: str) -> SharedFileSchema:
        return SharedFileSchema(
            file_id=file.id,
            file_name=file.file_name,
            path=path,
            mime_type=file.mime_type,
            size_bytes=file.size_bytes,
            has_original=bool(file.storage_key),
            update_time=file.updated_at,
        )

    async def list_shared_with_me(self) -> SharedItemListSchema:
        shares = await self.shared_repository.list_received()
        owners = await self.directory.get_many(sorted({share.user_id for share in shares}))
        visible = [share for share in shares if share.user_id in owners]
        files = await self.shared_repository.shared_files_by_ids(visible)
        folders = await self.shared_repository.shared_root_folders(visible)
        items: list[SharedItemSchema] = []
        for share in visible:
            owner = _account(owners[share.user_id])
            if share.item_kind == SHARE_KIND_FILE:
                file = files.get(share.id)
                if file is None:
                    continue
                items.append(
                    SharedItemSchema(
                        share_id=share.id,
                        item_kind=SHARE_KIND_FILE,
                        name=file.file_name,
                        permission=SHARE_PERMISSION_READ,
                        owner=owner,
                        file=self._file_schema(file, f"/{file.file_name}"),
                        shared_at=share.created_at,
                    )
                )
                continue
            folder = folders.get(share.id)
            if folder is None:
                continue
            items.append(
                SharedItemSchema(
                    share_id=share.id,
                    item_kind=SHARE_KIND_FOLDER,
                    name=folder.name,
                    permission=SHARE_PERMISSION_READ,
                    owner=owner,
                    file=None,
                    shared_at=share.created_at,
                )
            )
        return SharedItemListSchema(items=items)

    async def _shared_file(self, share: FileShareModel, file_id: int) -> FileModel:
        file = await self.shared_repository.get_file(share, file_id)
        if file is None:
            raise FileRecordNotFoundError(file_id)
        return file

    async def browse(self, share_id: int, *, path: str) -> SharedListingSchema:
        share, owner_ref = await self._share(share_id)
        owner = _account(owner_ref)
        relative = _normalized_directory(path)
        if share.item_kind == SHARE_KIND_FILE:
            if relative != "/" or share.file_id is None:
                raise PathNotFoundError(relative)
            file = await self._shared_file(share, share.file_id)
            return SharedListingSchema(
                share_id=share.id,
                item_kind=SHARE_KIND_FILE,
                name=file.file_name,
                owner=owner,
                path="/",
                directories=[],
                files=[self._file_schema(file, f"/{file.file_name}")],
            )

        root = await self._root_folder(share)
        owner_path = to_owner_path(root.path, relative)
        folder = await self.shared_repository.get_folder(share, owner_path)
        if folder is None:
            raise PathNotFoundError(relative)
        children = await self.shared_repository.list_child_folders(share, folder)
        files = await self.shared_repository.list_files_in_folder(share, folder.path)
        return SharedListingSchema(
            share_id=share.id,
            item_kind=SHARE_KIND_FOLDER,
            name=root.name,
            owner=owner,
            path=relative,
            directories=[
                SharedDirectorySchema(
                    path=to_relative_path(root.path, child.path),
                    name=child.name,
                    depth=relative_depth(root.path, child.path),
                )
                for child in children
            ],
            files=[
                self._file_schema(file, to_relative_path(root.path, file.raw_file_path))
                for file in files
            ],
        )

    async def read_shared_chunks(
        self,
        file_id: int,
        *,
        chunk: int,
        chunk_range: int,
    ) -> SharedFileChunksSchema | None:
        """Read a chunk window of a file shared with the caller, or ``None``.

        The agent's ``read_file`` falls back to this when ``file_id`` is not
        the caller's own file, so a shared search hit can be opened. It reads
        only the indexed chunk text of the current version through the share
        policies (never the original bytes, other versions, or chunk context),
        and returns ``None`` when no visible share covers the id.
        """
        if chunk < 1:
            raise InvalidChunkWindowError("chunk must be at least 1.")
        if chunk_range < 0 or chunk_range > 25:
            raise InvalidChunkWindowError("chunk_range must be between 0 and 25.")
        shares = await self.shared_repository.list_received()
        owners = await self.directory.get_many(sorted({share.user_id for share in shares}))
        visible = sorted(
            (share for share in shares if share.user_id in owners),
            key=lambda share: share_specificity(share.item_kind, share.folder_path, share.id),
        )
        for share in visible:
            file = await self.shared_repository.get_file(share, file_id)
            if file is not None:
                break
        else:
            return None
        total, rows = await self.shared_repository.shared_file_window(
            share, file.id, first=max(1, chunk - chunk_range), last=chunk + chunk_range
        )
        if total == 0:
            raise InvalidChunkWindowError("This file has no chunks.")
        if chunk > total or not rows:
            raise InvalidChunkWindowError(f"chunk {chunk} exceeds the file's {total} chunks.")
        display_path, origin = shared_origin(share, owners[share.user_id], file)
        return SharedFileChunksSchema(
            window=FileChunksSchema(
                file_id=file.id,
                raw_file_path=display_path,
                file_name=file.file_name,
                update_time=file.updated_at,
                total_chunks=total,
                chunk_start=rows[0].chunk_index,
                chunk_end=rows[-1].chunk_index,
                chunks=[
                    ChunkSchema(
                        chunk=row.chunk_index,
                        content=row.content,
                        char_count=row.char_count,
                        token_count=row.token_count,
                        is_current=True,
                        page_start=row.page_start,
                        page_end=row.page_end,
                        char_start=row.char_start,
                        char_end=row.char_end,
                    )
                    for row in rows
                ],
            ),
            shared=origin,
        )

    async def download_file(self, share_id: int, file_id: int) -> tuple[ByteStream, str, str]:
        share, _owner = await self._share(share_id)
        file = await self._shared_file(share, file_id)
        stream = await self.file_service.open_stored_original(file)
        return stream, file.file_name, file.mime_type

    async def _shared_subtree(
        self,
        share: FileShareModel,
        relative: str,
    ) -> tuple[FolderModel, FolderModel, list[FolderModel], list[FileModel]]:
        if share.item_kind != SHARE_KIND_FOLDER:
            raise PathNotFoundError(relative)
        root = await self._root_folder(share)
        owner_path = to_owner_path(root.path, relative)
        folder = await self.shared_repository.get_folder(share, owner_path)
        if folder is None:
            raise PathNotFoundError(relative)
        folders, files = await self.shared_repository.list_subtree(share, folder.path)
        return root, folder, folders, files

    async def download_folder(self, share_id: int, *, path: str) -> tuple[str, list[ZipEntry]]:
        share, _owner = await self._share(share_id)
        relative = _normalized_directory(path)
        _root, folder, folders, files = await self._shared_subtree(share, relative)
        entries, _skipped = self.file_service.zip_entries(
            root=folder.path,
            root_name=folder.name,
            folders=folders,
            files=files,
        )
        return folder.name, entries

    def _require_ingest(self) -> IngestJobService:
        if self.ingest_job_service is None:  # pragma: no cover - wired by dependencies
            raise RuntimeError("SharedWithMeService was built without an ingest service.")
        return self.ingest_job_service

    @staticmethod
    def _copyable(file: FileModel, max_bytes: int) -> bool:
        return (
            bool(file.storage_key)
            and file.extension in ALLOWED_EXTENSIONS
            and file.size_bytes <= max_bytes
        )

    async def _stage_copy(self, file: FileModel, target: str) -> StagedUpload:
        ingest = self._require_ingest()
        # Stream the owner's original straight into the caller's new payload;
        # neither copy is ever held in memory as a whole.
        source = await self.file_service.open_stored_original(file)
        try:
            return await ingest.stage_upload_stream(
                path=target,
                chunks=source,
                content_type=file.mime_type,
                occurred_at=None,
            )
        finally:
            await source.aclose()

    async def _enqueue_copies(self, copies: list[tuple[FileModel, str]]) -> list[int]:
        """Store every copy first, then queue their jobs together.

        The bytes stream before any job is queued, so the file-tree lock an
        enqueue holds (until the request commits) is never held while a large
        copy streams, and a move waits for it only briefly.
        """
        ingest = self._require_ingest()
        staged: list[StagedUpload] = []
        try:
            for file, target in copies:
                staged.append(await self._stage_copy(file, target))
        except BaseException:
            for item in staged:
                await ingest.discard_staged(item)
            raise
        job_ids: list[int] = []
        for index, item in enumerate(staged):
            try:
                job_ids.append((await ingest.enqueue_staged(item)).id)
            except BaseException:
                # enqueue_staged dropped this payload; drop the ones not queued.
                for rest in staged[index + 1 :]:
                    await ingest.discard_staged(rest)
                raise
        return job_ids

    async def copy_to_archive(
        self,
        share_id: int,
        *,
        file_id: int | None,
        path: str | None,
        target_path: str,
    ) -> SharedCopyResultSchema:
        """Copy shared bytes into the caller's own archive as new ingest jobs.

        The copy is the caller's own data from then on: it is re-extracted and
        indexed in the caller's archive, and later changes by the owner (or a
        revoked share) do not touch it.
        """
        share, _owner = await self._share(share_id)
        max_bytes = self.file_service.max_upload_bytes

        if file_id is not None:
            file = await self._shared_file(share, file_id)
            target = _normalized_file(target_path)
            if extension(target) != file.extension:
                raise InvalidPathError("A copied file must keep its original extension.")
            if not file.storage_key:
                raise FileContentUnavailableError(file.id)
            if await self.file_service.is_path_occupied(target):
                raise TreePathConflictError(target)
            job_ids = await self._enqueue_copies([(file, target)])
            return SharedCopyResultSchema(
                target_path=target,
                folders_created=0,
                job_ids=job_ids,
                skipped_files=0,
            )

        relative = _normalized_directory(path or "/")
        _root, folder, folders, files = await self._shared_subtree(share, relative)
        target_root = _normalized_directory(target_path)
        if target_root == "/":
            raise InvalidPathError("Choose a folder name for the copy.")
        copyable = [file for file in files if self._copyable(file, max_bytes)]
        total_bytes = sum(file.size_bytes for file in copyable)
        if len(copyable) > SHARED_COPY_MAX_FILES or total_bytes > SHARED_COPY_MAX_BYTES:
            raise SharedCopyTooLargeError(len(copyable), total_bytes)
        if await self.file_service.is_path_occupied(target_root):
            raise TreePathConflictError(target_root)

        def remap(owner_path: str) -> str:
            if owner_path == folder.path:
                return target_root
            return f"{target_root}{owner_path[len(folder.path) :]}"

        created = 0
        for source_folder in sorted(folders, key=lambda item: item.depth):
            await self.file_service.create_folder(remap(source_folder.path))
            created += 1
        job_ids = await self._enqueue_copies(
            [(file, remap(file.raw_file_path)) for file in copyable]
        )
        return SharedCopyResultSchema(
            target_path=target_root,
            folders_created=created,
            job_ids=job_ids,
            skipped_files=len(files) - len(copyable),
        )


def zip_file_name(name: str) -> str:
    """The attachment name for a folder ZIP."""
    return f"{name or 'archive'}.zip"
