"""Persistence contracts for read-only shares (owner and recipient sides)."""

from collections.abc import Sequence
from typing import Protocol

from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import FileShareModel
from app.module.knowledge.model.folder_model import FolderModel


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
