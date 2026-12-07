"""Persistence contract for explicit File Library folders."""

from collections.abc import Sequence
from typing import Protocol

from app.module.knowledge.model.folder_model import FolderModel


class FolderRepositoryProtocol(Protocol):
    async def add(self, folder: FolderModel) -> FolderModel: ...

    async def add_if_absent(self, folder: FolderModel) -> FolderModel: ...

    async def get_by_path(self, path: str) -> FolderModel | None: ...

    async def get_by_system_role(self, role: str) -> FolderModel | None: ...

    async def get_children(self, parent_id: int | None) -> list[FolderModel]: ...

    async def list_for_update(self, paths: Sequence[str]) -> list[FolderModel]: ...

    async def delete_many(self, folders: Sequence[FolderModel]) -> None: ...

    async def list_descendants(
        self,
        *,
        root_path: str,
        root_depth: int,
        max_depth: int,
        limit: int,
    ) -> list[FolderModel]: ...
