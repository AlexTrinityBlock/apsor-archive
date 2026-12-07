"""Request and response contracts for the vector search settings and status."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.module.knowledge.domain.vector_search_domain import (
    EF_CONSTRUCTION_MAX,
    EF_CONSTRUCTION_MIN,
    EF_SEARCH_MAX,
    EF_SEARCH_MIN,
    M_MAX,
    M_MIN,
    MAX_SCAN_TUPLES_MAX,
    MAX_SCAN_TUPLES_MIN,
    SCAN_MEM_MULTIPLIER_MAX,
    SCAN_MEM_MULTIPLIER_MIN,
    IterativeScan,
    VectorSearchMode,
    VectorSearchSettings,
)

VectorMaintenanceState = Literal["disabled", "idle", "reembedding", "building", "paused", "unknown"]


class VectorSearchSettingsValuesSchema(BaseModel):
    """The vector search mode and pgvector's HNSW parameters.

    ``m`` and ``ef_construction`` shape the index (a change rebuilds it in the
    worker); ``ef_search``, ``iterative_scan``, ``max_scan_tuples``, and
    ``scan_mem_multiplier`` apply to the next search.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: VectorSearchMode
    m: int = Field(ge=M_MIN, le=M_MAX)
    ef_construction: int = Field(ge=EF_CONSTRUCTION_MIN, le=EF_CONSTRUCTION_MAX)
    ef_search: int = Field(ge=EF_SEARCH_MIN, le=EF_SEARCH_MAX)
    iterative_scan: IterativeScan
    max_scan_tuples: int = Field(ge=MAX_SCAN_TUPLES_MIN, le=MAX_SCAN_TUPLES_MAX)
    scan_mem_multiplier: float = Field(ge=SCAN_MEM_MULTIPLIER_MIN, le=SCAN_MEM_MULTIPLIER_MAX)

    def to_settings(self) -> VectorSearchSettings:
        return VectorSearchSettings(
            mode=self.mode,
            m=self.m,
            ef_construction=self.ef_construction,
            ef_search=self.ef_search,
            iterative_scan=self.iterative_scan,
            max_scan_tuples=self.max_scan_tuples,
            scan_mem_multiplier=self.scan_mem_multiplier,
        )

    @classmethod
    def from_settings(cls, settings: VectorSearchSettings) -> "VectorSearchSettingsValuesSchema":
        return cls(
            mode=settings.mode,
            m=settings.m,
            ef_construction=settings.ef_construction,
            ef_search=settings.ef_search,
            iterative_scan=settings.iterative_scan,
            max_scan_tuples=settings.max_scan_tuples,
            scan_mem_multiplier=settings.scan_mem_multiplier,
        )


class VectorSearchSettingsUpdateSchema(VectorSearchSettingsValuesSchema):
    """Replace every vector search setting."""


class VectorIndexStatusSchema(BaseModel):
    """One managed HNSW index (catalog facts only)."""

    model_config = ConfigDict(frozen=True)

    name: str
    valid: bool
    size_bytes: int


class VectorSearchStatusSchema(BaseModel):
    """Re-embed progress and HNSW index state; counts only, never content."""

    model_config = ConfigDict(frozen=True)

    model: str | None
    dimension: int | None
    stale_chunks: int
    stale_accounts: int
    current_model_chunks: int
    wanted_index: str | None
    index_ready: bool
    indexes: list[VectorIndexStatusSchema]
    worker_state: VectorMaintenanceState
    last_error_code: str | None
    resume_at: datetime | None
    build_retry_at: datetime | None
    last_build_seconds: float | None
    updated_at: datetime | None


class VectorSearchSettingsReadSchema(BaseModel):
    """The effective settings, their defaults, and the live status."""

    model_config = ConfigDict(frozen=True)

    config: VectorSearchSettingsValuesSchema
    defaults: VectorSearchSettingsValuesSchema
    updated_at: datetime | None
    status: VectorSearchStatusSchema


__all__ = [
    "VectorIndexStatusSchema",
    "VectorMaintenanceState",
    "VectorSearchSettingsReadSchema",
    "VectorSearchSettingsUpdateSchema",
    "VectorSearchSettingsValuesSchema",
    "VectorSearchStatusSchema",
]
