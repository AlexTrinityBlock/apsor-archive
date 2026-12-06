"""Consumer-owned contracts for the search result counts and rebuild jobs."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.domain.file_index_domain import SearchLimits
from app.module.knowledge.model.file_index_model import (
    FileIndexConfigModel,
    FileIndexRebuildJobModel,
)
from app.module.knowledge.model.file_model import FileModel


@dataclass(frozen=True)
class EstimateCounts:
    """Aggregate sizes of the files a rebuild would visit; never content."""

    files: int
    source_chars: int
    large_files: int
    large_file_chars: int


@dataclass(frozen=True)
class AccountIndexStatus:
    """One account's file counts and active job; never paths or text."""

    user_id: int
    username: str
    files_total: int
    files_outdated: int
    job_status: str | None
    files_done: int
    job_files_total: int


class FileIndexConfigRepositoryProtocol(Protocol):
    async def get_singleton(self) -> FileIndexConfigModel | None: ...

    async def get_limits(self) -> SearchLimits: ...

    async def save(self, config: FileIndexConfigModel) -> FileIndexConfigModel: ...


class FileIndexRepositoryProtocol(Protocol):
    """One owner's status queries and rebuild jobs."""

    async def count_files(self) -> int: ...

    async def count_outdated(self) -> int: ...

    async def count_target_files(self, scope: str, after_id: int) -> int: ...

    async def next_target_file_ids(
        self,
        *,
        scope: str,
        after_id: int,
        limit: int,
    ) -> list[int]: ...

    async def estimate_counts(
        self,
        *,
        scope: str,
        large_file_chars: int,
    ) -> EstimateCounts: ...

    async def lock_current_file(self, file_id: int) -> FileModel | None: ...

    async def get_file(self, file_id: int) -> FileModel | None: ...

    async def add_job(self, job: FileIndexRebuildJobModel) -> FileIndexRebuildJobModel | None: ...

    async def get_job(
        self,
        job_id: int,
        *,
        for_update: bool = False,
    ) -> FileIndexRebuildJobModel | None: ...

    async def get_active_job(self) -> FileIndexRebuildJobModel | None: ...

    async def get_last_finished_job(self) -> FileIndexRebuildJobModel | None: ...

    async def extend_lease(self, job_id: int, until: datetime) -> None: ...

    async def flush(self) -> None: ...


class FileIndexJobQueueProtocol(Protocol):
    """Cross-account job bookkeeping in a maintenance session."""

    async def cancelling_jobs(self, now: datetime) -> list[tuple[int, int, str]]: ...

    async def recover_stale(self, now: datetime) -> int: ...

    async def claim(self, now: datetime, lease: timedelta) -> tuple[int, int, str] | None: ...

    async def account_ids(self) -> list[tuple[int, str]]: ...

    async def account_statuses(self) -> list[AccountIndexStatus]: ...


FileIndexRepositoryFactory = Callable[[AsyncSession, int], FileIndexRepositoryProtocol]
FileIndexJobQueueFactory = Callable[[AsyncSession], FileIndexJobQueueProtocol]


__all__ = [
    "AccountIndexStatus",
    "EstimateCounts",
    "FileIndexConfigRepositoryProtocol",
    "FileIndexJobQueueFactory",
    "FileIndexJobQueueProtocol",
    "FileIndexRepositoryFactory",
    "FileIndexRepositoryProtocol",
]
