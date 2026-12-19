"""Persistence contracts of URL downloads."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.knowledge.model.url_download_model import UrlDownloadModel


@dataclass(frozen=True)
class ClaimedDownload:
    """A claimed download: ids and the attempt's fence token, never content."""

    download_id: int
    user_id: int
    token: str
    attempt: int


@dataclass(frozen=True)
class IngestOutcome:
    """Where the ingest job a download was handed to stands."""

    status: str
    file_id: int | None
    path: str
    error_code: str | None
    error_detail: str | None


@dataclass(frozen=True)
class IngestProgress:
    """The durable progress counters of an ingest job (no names, paths, or content)."""

    job_id: int
    status: str
    chunks_total: int | None
    chunks_contextualized: int | None
    chunks_embedded: int | None


class UrlDownloadRepositoryProtocol(Protocol):
    async def add(self, download: UrlDownloadModel) -> UrlDownloadModel: ...

    async def get(
        self, download_id: int, *, for_update: bool = False
    ) -> UrlDownloadModel | None: ...

    async def list_recent(
        self, *, conversation_id: int | None, limit: int
    ) -> list[UrlDownloadModel]: ...

    async def unfinished_for_run(self, origin_run_id: int) -> list[UrlDownloadModel]: ...

    async def owned_attempt(self, download_id: int, token: str) -> UrlDownloadModel | None: ...

    async def record_progress(
        self,
        download_id: int,
        token: str,
        *,
        bytes_done: int,
        bytes_per_second: int | None,
        lease_until: datetime,
        now: datetime,
    ) -> UrlDownloadModel | None: ...

    async def ingesting(self) -> list[UrlDownloadModel]: ...

    async def ingest_outcome(self, job_id: int) -> IngestOutcome | None: ...

    async def ingest_progress(self, job_ids: Sequence[int]) -> dict[int, IngestProgress]: ...


class UrlDownloadQueueProtocol(Protocol):
    async def claim(self, now: datetime, lease: timedelta) -> ClaimedDownload | None: ...

    async def recover_stale(
        self, now: datetime, *, max_attempts: int
    ) -> list[tuple[int, int, str]]: ...

    async def ingesting_owners(self, limit: int) -> list[int]: ...


UrlDownloadRepositoryFactory = Callable[[AsyncSession, int], UrlDownloadRepositoryProtocol]
UrlDownloadQueueFactory = Callable[[AsyncSession], UrlDownloadQueueProtocol]

__all__ = [
    "ClaimedDownload",
    "IngestOutcome",
    "IngestProgress",
    "UrlDownloadQueueFactory",
    "UrlDownloadQueueProtocol",
    "UrlDownloadRepositoryFactory",
    "UrlDownloadRepositoryProtocol",
]
