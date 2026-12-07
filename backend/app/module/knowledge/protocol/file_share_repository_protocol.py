"""Persistence contracts for read-only shares (owner and recipient sides)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import FileShareModel
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.protocol.chunk_repository_protocol import VectorCandidate


@dataclass(frozen=True)
class SharedFileChunk:
    """One current chunk of a shared file, as shared search may see it.

    A plain record, never an ORM row of the owner's: it carries the chunk text
    and position only. ``context`` (contextual retrieval) is always ``None``:
    the model-written context may name the owner's folders, so it never leaves
    the database for a recipient.
    """

    id: int
    user_id: int
    source_id: int
    chunk_index: int
    content: str
    page_start: int | None
    page_end: int | None
    char_start: int | None = None
    char_end: int | None = None
    char_count: int = 0
    token_count: int = 0
    source_kind: str = "file"
    context: None = None


class FileShareRepositoryProtocol(Protocol):
    """The owner's outgoing shares."""

    async def add(self, share: FileShareModel) -> FileShareModel: ...

    async def get(self, share_id: int) -> FileShareModel | None: ...

    async def find(
        self,
        *,
        file_id: int | None,
        folder_id: int | None,
        recipient_user_id: int,
    ) -> FileShareModel | None: ...

    async def list_for_item(
        self,
        *,
        file_id: int | None,
        folder_id: int | None,
    ) -> list[FileShareModel]: ...

    async def list_folder_shares(self) -> list[FileShareModel]: ...

    async def delete(self, share: FileShareModel) -> None: ...


class SharedItemRepositoryProtocol(Protocol):
    """A recipient's view of the shares addressed to them."""

    async def list_received(self) -> list[FileShareModel]: ...

    async def get_received(self, share_id: int) -> FileShareModel | None: ...

    async def shared_files_by_ids(
        self,
        shares: Sequence[FileShareModel],
    ) -> dict[int, FileModel]: ...

    async def shared_root_folders(
        self,
        shares: Sequence[FileShareModel],
    ) -> dict[int, FolderModel]: ...

    async def get_file(self, share: FileShareModel, file_id: int) -> FileModel | None: ...

    async def get_folder(self, share: FileShareModel, path: str) -> FolderModel | None: ...

    async def list_child_folders(
        self,
        share: FileShareModel,
        parent: FolderModel,
    ) -> list[FolderModel]: ...

    async def list_files_in_folder(
        self,
        share: FileShareModel,
        directory: str,
    ) -> list[FileModel]: ...

    async def list_subtree(
        self,
        share: FileShareModel,
        directory: str,
    ) -> tuple[list[FolderModel], list[FileModel]]: ...

    async def shared_file_vector_candidates(
        self,
        shares: Sequence[FileShareModel],
        embedding: Sequence[float],
        *,
        limit: int,
    ) -> list[VectorCandidate]: ...

    async def shared_file_chunks(
        self,
        shares: Sequence[FileShareModel],
        chunk_ids: Sequence[int],
    ) -> list[SharedFileChunk]: ...

    async def shared_files_for_search(
        self,
        shares: Sequence[FileShareModel],
        file_ids: Sequence[int],
    ) -> list[FileModel]: ...

    async def shared_file_window(
        self,
        share: FileShareModel,
        file_id: int,
        *,
        first: int,
        last: int,
    ) -> tuple[int, list[SharedFileChunk]]: ...
