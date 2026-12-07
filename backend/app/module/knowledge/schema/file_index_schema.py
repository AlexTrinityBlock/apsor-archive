"""Request and response contracts for the search result counts and rebuilds."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.module.knowledge.domain.file_index_domain import (
    DEFAULT_FILE_TOP_K,
    DEFAULT_MEMORY_TOP_K,
    DEFAULT_SUMMARY_TOP_K,
    SearchLimits,
)

FileIndexScope = Literal["outdated", "all"]
FileIndexJobStatus = Literal[
    "queued", "running", "paused", "cancelling", "cancelled", "completed", "failed"
]
FileIndexRequestedBy = Literal["self", "root", "system"]


class FileIndexSettingsValuesSchema(BaseModel):
    """How many results of each kind a search keeps from the top of the RRF order.

    Each count runs from 1 up to the search candidate pool
    (``limits.top_k_max``). Chunking is not configurable: every text is cut
    into 256-character windows with a 32-character overlap.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    file_search_top_k: int = Field(default=DEFAULT_FILE_TOP_K, ge=1)
    memory_search_top_k: int = Field(default=DEFAULT_MEMORY_TOP_K, ge=1)
    summary_search_top_k: int = Field(default=DEFAULT_SUMMARY_TOP_K, ge=1)

    def to_limits(self) -> SearchLimits:
        return SearchLimits(
            file_search_top_k=self.file_search_top_k,
            memory_search_top_k=self.memory_search_top_k,
            summary_search_top_k=self.summary_search_top_k,
        )

    @classmethod
    def from_limits(cls, limits: SearchLimits) -> "FileIndexSettingsValuesSchema":
        return cls(
            file_search_top_k=limits.file_search_top_k,
            memory_search_top_k=limits.memory_search_top_k,
            summary_search_top_k=limits.summary_search_top_k,
        )


class FileIndexSettingsUpdateSchema(FileIndexSettingsValuesSchema):
    """Replace all three result counts."""


class FileIndexLimitsSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    top_k_min: int
    top_k_max: int


class FileIndexSettingsReadSchema(BaseModel):
    """The effective result counts, their defaults, and the editing limits."""

    model_config = ConfigDict(frozen=True)

    config: FileIndexSettingsValuesSchema
    defaults: FileIndexSettingsValuesSchema
    limits: FileIndexLimitsSchema
    updated_at: datetime | None


class FileIndexRebuildJobSchema(BaseModel):
    """One rebuild job; counters only, never paths or text."""

    model_config = ConfigDict(frozen=True)

    id: int
    status: FileIndexJobStatus
    scope: FileIndexScope
    requested_by: FileIndexRequestedBy
    files_total: int
    files_done: int
    files_skipped: int
    chunks_written: int
    contexts_generated: int
    contexts_missing: int
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime


class FileIndexStatusSchema(BaseModel):
    """The signed-in account's own index status."""

    model_config = ConfigDict(frozen=True)

    files_total: int
    files_outdated: int
    auxiliary_model_configured: bool
    active_job: FileIndexRebuildJobSchema | None
    last_job: FileIndexRebuildJobSchema | None


class FileIndexEstimateSchema(BaseModel):
    """Rough cost of a rebuild; counts and ranges only."""

    model_config = ConfigDict(frozen=True)

    scope: FileIndexScope
    files: int
    est_chunks: int
    context_calls: int
    files_without_context: int
    embedding_batches: int
    minutes_low: int
    minutes_high: int
    auxiliary_model_configured: bool


class FileIndexRebuildRequestSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: FileIndexScope = "outdated"


class FileIndexAccountStatusSchema(BaseModel):
    """One account's counts for root; never file names or content."""

    model_config = ConfigDict(frozen=True)

    user_id: int
    username: str
    files_total: int
    files_outdated: int
    job_status: FileIndexJobStatus | None
    files_done: int
    job_files_total: int


class FileIndexRebuildAllResultSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    queued: int
    already_active: int
    up_to_date: int


__all__ = [
    "FileIndexAccountStatusSchema",
    "FileIndexEstimateSchema",
    "FileIndexLimitsSchema",
    "FileIndexRebuildAllResultSchema",
    "FileIndexRebuildJobSchema",
    "FileIndexRebuildRequestSchema",
    "FileIndexSettingsReadSchema",
    "FileIndexSettingsUpdateSchema",
    "FileIndexSettingsValuesSchema",
    "FileIndexStatusSchema",
]
