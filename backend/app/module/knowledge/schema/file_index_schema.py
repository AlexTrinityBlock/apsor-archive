"""Request and response contracts for the file index profile and rebuilds."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.module.knowledge.domain.file_index_domain import (
    DEFAULT_MEMORY_TOP_K,
    DEFAULT_SUMMARY_TOP_K,
    FileIndexProfile,
    InvalidFileIndexProfileError,
)

FileIndexPreset = Literal["precise", "balanced", "legacy", "custom"]
FileIndexUnit = Literal["tokens", "chars"]
FileIndexScope = Literal["outdated", "all"]
FileIndexJobStatus = Literal[
    "queued", "running", "paused", "cancelling", "cancelled", "completed", "failed"
]


class FileIndexSettingsValuesSchema(BaseModel):
    """One complete file index profile.

    Ranges: tokens 64-2048 or characters 1000-20000 for ``chunk_size``;
    ``chunk_overlap`` at most half of ``chunk_size``; ``file_search_top_k``,
    ``memory_search_top_k``, and ``summary_search_top_k`` from 1 up to the
    search candidate pool (``limits.top_k_max``; results of each kind a search
    keeps from the top of the RRF order). A named preset
    must carry exactly its own chunk values and file top-k; the memory and
    summary limits are independent of presets.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: FileIndexPreset
    chunk_unit: FileIndexUnit
    chunk_size: int = Field(ge=64, le=20_000)
    chunk_overlap: int = Field(ge=0, le=10_000)
    file_search_top_k: int = Field(ge=1)
    memory_search_top_k: int = Field(default=DEFAULT_MEMORY_TOP_K, ge=1)
    summary_search_top_k: int = Field(default=DEFAULT_SUMMARY_TOP_K, ge=1)

    @model_validator(mode="after")
    def _valid_profile(self) -> Self:
        try:
            self.to_profile()
        except InvalidFileIndexProfileError as exc:
            raise ValueError(str(exc)) from exc
        return self

    def to_profile(self) -> FileIndexProfile:
        return FileIndexProfile(
            preset=self.preset,
            chunk_unit=self.chunk_unit,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            file_search_top_k=self.file_search_top_k,
            memory_search_top_k=self.memory_search_top_k,
            summary_search_top_k=self.summary_search_top_k,
        )

    @classmethod
    def from_profile(cls, profile: FileIndexProfile) -> "FileIndexSettingsValuesSchema":
        return cls(
            preset=profile.preset,  # type: ignore[arg-type]
            chunk_unit=profile.chunk_unit,
            chunk_size=profile.chunk_size,
            chunk_overlap=profile.chunk_overlap,
            file_search_top_k=profile.file_search_top_k,
            memory_search_top_k=profile.memory_search_top_k,
            summary_search_top_k=profile.summary_search_top_k,
        )


class FileIndexSettingsUpdateSchema(FileIndexSettingsValuesSchema):
    """Replace the whole stored profile."""


class FileIndexPresetSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: FileIndexPreset
    chunk_unit: FileIndexUnit
    chunk_size: int
    chunk_overlap: int
    file_search_top_k: int
    profile_key: str


class FileIndexLimitsSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    token_size_min: int
    token_size_max: int
    char_size_min: int
    char_size_max: int
    top_k_min: int
    top_k_max: int


class FileIndexSettingsReadSchema(BaseModel):
    """The effective profile, the presets, and the editing limits."""

    model_config = ConfigDict(frozen=True)

    config: FileIndexSettingsValuesSchema
    defaults: FileIndexSettingsValuesSchema
    presets: list[FileIndexPresetSchema]
    limits: FileIndexLimitsSchema
    profile_key: str
    updated_at: datetime | None


class FileIndexRebuildJobSchema(BaseModel):
    """One rebuild job; counters only, never paths or text."""

    model_config = ConfigDict(frozen=True)

    id: int
    status: FileIndexJobStatus
    scope: FileIndexScope
    target_profile: str
    requested_by: Literal["self", "root"]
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

    profile_key: str
    preset: FileIndexPreset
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
    "FileIndexPresetSchema",
    "FileIndexRebuildAllResultSchema",
    "FileIndexRebuildJobSchema",
    "FileIndexRebuildRequestSchema",
    "FileIndexSettingsReadSchema",
    "FileIndexSettingsUpdateSchema",
    "FileIndexSettingsValuesSchema",
    "FileIndexStatusSchema",
]
