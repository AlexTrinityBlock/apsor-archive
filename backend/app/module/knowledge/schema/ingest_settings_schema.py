"""Request and response contracts for ingestion runtime settings."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.module.knowledge.domain.ingest_config_domain import (
    UPLOAD_LIMIT_MAX_BYTES,
    UPLOAD_LIMIT_MIN_BYTES,
    normalize_vision_description_language,
)

IngestSettingsSource = Literal["database", "default"]


class IngestSettingsValuesSchema(BaseModel):
    """One complete, validated set of ingestion worker settings.

    Every field is required so ``PUT /api/v1/settings/ingest`` always writes a
    full snapshot instead of silently resetting omitted fields to defaults.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    poll_seconds: float = Field(ge=0.25, le=30)
    extract_workers: int = Field(ge=1, le=8)
    max_inflight_jobs: int = Field(ge=1, le=4)
    embedding_concurrency: int = Field(ge=1, le=32)
    vision_description_language: str = Field(min_length=1, max_length=80)
    # The per-file upload limit in bytes (1 MiB to 1 GiB).
    max_upload_bytes: int = Field(ge=UPLOAD_LIMIT_MIN_BYTES, le=UPLOAD_LIMIT_MAX_BYTES)

    @field_validator("vision_description_language")
    @classmethod
    def _normalize_language(cls, value: str) -> str:
        """Trim and validate the prompt-facing language name."""
        return normalize_vision_description_language(value)


class IngestSettingsUpdateSchema(IngestSettingsValuesSchema):
    """Replace the whole stored worker configuration."""


class IngestSettingsReadSchema(BaseModel):
    """The effective config, the defaults, and where the config came from."""

    model_config = ConfigDict(frozen=True)

    config: IngestSettingsValuesSchema
    defaults: IngestSettingsValuesSchema
    source: IngestSettingsSource
    updated_at: datetime | None


class UploadLimitSchema(BaseModel):
    """The per-file upload limit every signed-in account uploads under."""

    model_config = ConfigDict(frozen=True)

    max_upload_bytes: int


__all__ = [
    "IngestSettingsReadSchema",
    "IngestSettingsSource",
    "IngestSettingsUpdateSchema",
    "IngestSettingsValuesSchema",
    "UploadLimitSchema",
]
