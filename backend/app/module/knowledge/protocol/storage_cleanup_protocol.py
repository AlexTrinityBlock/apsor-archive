"""Persistence contracts for root storage cleanup."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.storage_cleanup_domain import CleanupCounts
from app.module.knowledge.model.storage_cleanup_model import (
    StorageCleanupNoticeModel,
    StorageCleanupRunModel,
)


@dataclass(frozen=True)
class CleanupAccount:
    """An account identity from ``app_user``: never archive content."""

    user_id: int
    username: str
    display_name: str
    role: str
    is_active: bool


class StorageCleanupRepositoryProtocol(Protocol):
    async def basket_summary(self, cutoff: datetime) -> CleanupCounts: ...

    async def basket_entry_ids(self, cutoff: datetime) -> list[int]: ...

    async def version_summary(self, keep: int, cutoff: datetime) -> CleanupCounts: ...

    async def version_ids(self, keep: int, cutoff: datetime) -> list[int]: ...

    async def record_removed(
        self,
        *,
        run_id: int,
        action: str,
        counts: CleanupCounts,
        now: datetime,
    ) -> None: ...

    async def removed_by_run(self, run_id: int) -> CleanupCounts: ...

    async def add_tombstones(self, *, run_id: int, file_ids: list[int], now: datetime) -> None: ...

    async def list_notices(self, limit: int) -> list[StorageCleanupNoticeModel]: ...

    async def dismiss_notice(self, notice_id: int, now: datetime) -> bool: ...


class StorageCleanupRunRepositoryProtocol(Protocol):
    async def accounts(self) -> list[CleanupAccount]: ...

    async def add(self, run: StorageCleanupRunModel) -> StorageCleanupRunModel | None: ...

    async def get(
        self, run_id: int, *, for_update: bool = False
    ) -> StorageCleanupRunModel | None: ...

    async def list_recent(self, limit: int) -> list[StorageCleanupRunModel]: ...

    async def active(self) -> StorageCleanupRunModel | None: ...

    async def recover_stale(self, now: datetime, *, max_attempts: int, error_code: str) -> int: ...

    async def claim(self, now: datetime, lease: timedelta) -> tuple[int, int] | None: ...


StorageCleanupRepositoryFactory = Callable[[AsyncSession, int], StorageCleanupRepositoryProtocol]
StorageCleanupRunRepositoryFactory = Callable[[AsyncSession], StorageCleanupRunRepositoryProtocol]
