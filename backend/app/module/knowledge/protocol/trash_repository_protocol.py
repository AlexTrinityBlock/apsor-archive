"""Persistence contract for the paper basket."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Protocol

from app.module.knowledge.domain.trash_domain import TrashKeyValue, TrashTableCursor
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.trash_entry_model import TrashEntryModel


class TrashRepositoryProtocol(Protocol):
    async def add(self, entry: TrashEntryModel) -> TrashEntryModel: ...

    async def flush(self) -> None: ...

    def savepoint(self) -> AbstractAsyncContextManager[Any]: ...

    async def get(self, entry_id: int, *, for_update: bool = False) -> TrashEntryModel | None: ...

    async def list_by_ids(self, entry_ids: Sequence[int]) -> list[TrashEntryModel]: ...

    async def delete_entries(self, entry_ids: Sequence[int]) -> None: ...

    async def list_page(
        self,
        *,
        parent_path: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[TrashEntryModel]: ...

    async def table_page(
        self,
        *,
        sort: str,
        order: str,
        after: TrashTableCursor | None,
        limit: int,
    ) -> list[tuple[TrashEntryModel, tuple[TrashKeyValue, ...]]]: ...

    async def child_locations(self, directory: str) -> list[tuple[str, int]]: ...

    async def totals(self) -> tuple[int, int, int, int, datetime | None]: ...

    async def conversation_titles(self, conversation_ids: Sequence[int]) -> dict[int, str]: ...

    async def entry_files(
        self,
        entry_ids: Sequence[int],
        *,
        for_update: bool = False,
    ) -> list[FileModel]: ...

    async def files_in_directory(
        self,
        entry_id: int,
        directory: str,
        *,
        limit: int,
    ) -> list[FileModel]: ...

    async def subfolder_file_counts(self, entry_id: int, directory: str) -> dict[str, int]: ...

    async def get_deleted_file(
        self, file_id: int, *, for_update: bool = False
    ) -> FileModel | None: ...

    async def search_entries(self, query: str, under: str, limit: int) -> list[TrashEntryModel]: ...

    async def search_inner_files(
        self,
        query: str,
        under: str,
        limit: int,
    ) -> list[tuple[FileModel, TrashEntryModel]]: ...

    async def search_subfolders(
        self,
        query: str,
        under: str,
        limit: int,
    ) -> list[tuple[TrashEntryModel, str]]: ...

    async def folder_entries_covering(self, path: str) -> list[TrashEntryModel]: ...

    async def entry_ids_deleted_through(self, deleted_through: datetime) -> list[int]: ...

    async def count_entries(self) -> int: ...

    async def version_chain_ids(self, file_ids: Sequence[int]) -> list[int]: ...

    async def storage_objects(self, file_ids: Sequence[int]) -> set[tuple[str, str | None]]: ...

    async def referenced_storage_keys(self, keys: Sequence[str]) -> set[str]: ...

    async def count_active_jobs_for(self, file_ids: Sequence[int]) -> int: ...

    async def total_size(self, file_ids: Sequence[int]) -> int: ...

    async def lock_historical_files(self, file_ids: Sequence[int]) -> list[FileModel]: ...

    async def existing_file_ids(self, file_ids: Sequence[int]) -> set[int]: ...

    async def live_history_ids(self, file_ids: Sequence[int]) -> set[int]: ...

    async def basket_history_ids(self, file_ids: Sequence[int]) -> set[int]: ...

    async def active_job_file_ids(self, file_ids: Sequence[int]) -> set[int]: ...

    async def purge_files(self, file_ids: Sequence[int]) -> int: ...
