"""HTTP and progress-bus contracts of URL downloads."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

UrlDownloadStatus = Literal["queued", "downloading", "ingesting", "ready", "failed", "canceled"]


UrlDownloadIngestStage = Literal[
    "queued", "chunking", "contextualizing", "embedding", "finishing", "done", "failed"
]


class UrlDownloadIngestSchema(BaseModel):
    """Where the linked ingest job stands, read from its durable row.

    ``chunks_total`` is ``null`` until the text is split; ``contextualized`` and
    ``embedded`` count chunks and are ``null`` until that step reports.
    ``context_skipped`` is true once ingestion moved past contextual retrieval
    without running it (no auxiliary model, or too many chunks).
    """

    model_config = ConfigDict(frozen=True)

    stage: UrlDownloadIngestStage
    chunks_total: int | None
    contextualized: int | None
    embedded: int | None
    context_skipped: bool


class UrlDownloadSchema(BaseModel):
    """One download of a public URL into the owner's File Library.

    ``bytes_total`` is ``null`` while the server has not said how large the
    file is; ``progress_pct`` is then ``null`` too (an indeterminate bar),
    while ``bytes_done`` keeps counting. ``file_id`` is the file the download
    becomes; it opens once ``status`` is ``ready``.
    """

    model_config = ConfigDict(frozen=True)

    id: int
    status: UrlDownloadStatus
    url: str
    final_url: str | None = Field(description="The URL after redirects, once known.")
    host: str = Field(description="The URL's host, for display.")
    conversation_id: int | None
    folder_path: str
    file_name: str
    target_path: str = Field(
        description="Where the file is saved; settled when the download finishes."
    )
    bytes_done: int
    bytes_total: int | None
    progress_pct: int | None = Field(
        description="Whole percent done; null while the size is unknown.",
    )
    bytes_per_second: int | None
    mime_type: str | None
    file_id: int | None
    ingest_job_id: int | None
    ingest: UrlDownloadIngestSchema | None = Field(
        description="Ingestion progress once the file is stored; null before that.",
    )
    error_code: str | None
    error_detail: str | None
    cancel_requested: bool
    attempts: int
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class UrlDownloadListSchema(BaseModel):
    """The account's downloads, newest first."""

    model_config = ConfigDict(frozen=True)

    downloads: list[UrlDownloadSchema]


class UrlDownloadPlanSchema(BaseModel):
    """What a download would do, decided before anything is queued."""

    model_config = ConfigDict(frozen=True)

    url: str
    host: str
    folder_path: str
    # ``None`` lets the server's name win when the download starts.
    requested_file_name: str | None
    file_name: str
    target_path: str
    max_bytes: int


class UrlDownloadProgressEventSchema(BaseModel):
    """Compact, pub/sub-safe progress of one download.

    It carries no URL, name, or path: a subscriber that sees a new ``status``
    re-reads the full row in the owner's session.
    """

    model_config = ConfigDict(frozen=True)

    id: int
    status: UrlDownloadStatus
    bytes_done: int
    bytes_total: int | None
    bytes_per_second: int | None
    file_id: int | None
    updated_at: datetime


__all__ = [
    "UrlDownloadIngestSchema",
    "UrlDownloadIngestStage",
    "UrlDownloadListSchema",
    "UrlDownloadPlanSchema",
    "UrlDownloadProgressEventSchema",
    "UrlDownloadSchema",
    "UrlDownloadStatus",
]
