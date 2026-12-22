"""Immutable settings snapshot for the ingestion worker loop.

The database stores the mutable source of truth. The worker is expected to load
one snapshot per loop or job and pass it through as this frozen value object, so
a settings change made while a job is running cannot alter that job halfway.
Environment values are only the seed for a fresh installation and the fallback
used when no database row exists.
"""

from dataclasses import dataclass

from app.module.knowledge.domain.vision_prompt_domain import (
    DEFAULT_VISION_DOCUMENT_PROMPT,
    DEFAULT_VISION_IMAGE_PROMPT,
    VISION_DESCRIPTION_LANGUAGE,
    VISION_DESCRIPTION_LANGUAGE_MAX_CHARS,
    normalize_vision_description_language,
    normalize_vision_prompt,
    validate_vision_prompt,
)

INGEST_POLL_SECONDS = 1.0
INGEST_EXTRACT_WORKERS = 2
INGEST_MAX_INFLIGHT_JOBS = 2
INGEST_EMBEDDING_CONCURRENCY = 6
# The per-file upload limit. Root edits it in Settings; the env value
# ``APSOR_MAX_UPLOAD_BYTES`` only seeds a fresh row and is the fallback while
# no row exists.
INGEST_MAX_UPLOAD_BYTES = 100 * 1024 * 1024
UPLOAD_LIMIT_MIN_BYTES = 1024 * 1024
UPLOAD_LIMIT_MAX_BYTES = 1024 * 1024 * 1024


@dataclass(frozen=True)
class IngestRuntimeConfig:
    """One validated, immutable snapshot of the ingestion worker settings."""

    poll_seconds: float = INGEST_POLL_SECONDS
    extract_workers: int = INGEST_EXTRACT_WORKERS
    max_inflight_jobs: int = INGEST_MAX_INFLIGHT_JOBS
    embedding_concurrency: int = INGEST_EMBEDDING_CONCURRENCY
    vision_description_language: str = VISION_DESCRIPTION_LANGUAGE
    max_upload_bytes: int = INGEST_MAX_UPLOAD_BYTES
    vision_image_prompt: str = DEFAULT_VISION_IMAGE_PROMPT
    vision_document_prompt: str = DEFAULT_VISION_DOCUMENT_PROMPT

    def __post_init__(self) -> None:
        """Reject values the database constraints also reject."""
        if (
            not isinstance(self.poll_seconds, (int, float))
            or isinstance(self.poll_seconds, bool)
            or self.poll_seconds < 0.25
            or self.poll_seconds > 30
        ):
            raise ValueError("poll_seconds must be between 0.25 and 30.")
        ranges = (
            ("extract_workers", self.extract_workers, 1, 8),
            ("max_inflight_jobs", self.max_inflight_jobs, 1, 4),
            ("embedding_concurrency", self.embedding_concurrency, 1, 32),
            (
                "max_upload_bytes",
                self.max_upload_bytes,
                UPLOAD_LIMIT_MIN_BYTES,
                UPLOAD_LIMIT_MAX_BYTES,
            ),
        )
        for name, value, minimum, maximum in ranges:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{name} must be an integer.")
            if value < minimum or value > maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}.")
        object.__setattr__(
            self,
            "vision_description_language",
            normalize_vision_description_language(self.vision_description_language),
        )
        for field_name in ("vision_image_prompt", "vision_document_prompt"):
            normalized = normalize_vision_prompt(getattr(self, field_name))
            validate_vision_prompt(normalized)
            object.__setattr__(self, field_name, normalized)


__all__ = [
    "INGEST_EMBEDDING_CONCURRENCY",
    "INGEST_EXTRACT_WORKERS",
    "INGEST_MAX_INFLIGHT_JOBS",
    "INGEST_MAX_UPLOAD_BYTES",
    "INGEST_POLL_SECONDS",
    "UPLOAD_LIMIT_MAX_BYTES",
    "UPLOAD_LIMIT_MIN_BYTES",
    "VISION_DESCRIPTION_LANGUAGE",
    "VISION_DESCRIPTION_LANGUAGE_MAX_CHARS",
    "IngestRuntimeConfig",
    "normalize_vision_description_language",
]
