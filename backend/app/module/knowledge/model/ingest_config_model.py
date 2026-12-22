"""Database-backed singleton for ingestion worker runtime settings."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.module.knowledge.domain.ingest_config_domain import (
    INGEST_EMBEDDING_CONCURRENCY,
    INGEST_EXTRACT_WORKERS,
    INGEST_MAX_INFLIGHT_JOBS,
    INGEST_MAX_UPLOAD_BYTES,
    INGEST_POLL_SECONDS,
    UPLOAD_LIMIT_MAX_BYTES,
    UPLOAD_LIMIT_MIN_BYTES,
    VISION_DESCRIPTION_LANGUAGE,
)
from app.shared.time import utcnow


class IngestConfigModel(Base):
    """One row (id=1) whose columns are the effective ingestion settings.

    The worker reads this table into ``IngestRuntimeConfig``; the values here are
    separate from the environment variables used by the synchronous file
    ingestion path, so changing the worker knobs never silently reconfigures an
    in-flight request. ``max_upload_bytes`` is the exception every upload path
    reads: the API and the worker load it when an upload, copy, or download
    starts, so a change applies to the next one without a restart. The two
    nullable vision prompt columns store the current templates; ``NULL``
    means the built-in default.
    """

    __tablename__ = "ingest_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "poll_seconds BETWEEN 0.25 AND 30",
            name="poll_seconds_range",
        ),
        CheckConstraint(
            "extract_workers BETWEEN 1 AND 8",
            name="extract_workers_range",
        ),
        CheckConstraint(
            "max_inflight_jobs BETWEEN 1 AND 4",
            name="max_inflight_jobs_range",
        ),
        CheckConstraint(
            "embedding_concurrency BETWEEN 1 AND 32",
            name="embedding_concurrency_range",
        ),
        CheckConstraint(
            f"max_upload_bytes BETWEEN {UPLOAD_LIMIT_MIN_BYTES} AND {UPLOAD_LIMIT_MAX_BYTES}",
            name="max_upload_bytes_range",
        ),
        CheckConstraint(
            "char_length(btrim(vision_description_language)) BETWEEN 1 AND 80",
            name="vision_description_language_length",
        ),
        CheckConstraint(
            "vision_image_prompt IS NULL "
            "OR char_length(btrim(vision_image_prompt)) BETWEEN 1 AND 32000",
            name="vision_image_prompt_length",
        ),
        CheckConstraint(
            "vision_document_prompt IS NULL "
            "OR char_length(btrim(vision_document_prompt)) BETWEEN 1 AND 32000",
            name="vision_document_prompt_length",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    poll_seconds: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=INGEST_POLL_SECONDS,
        server_default=text(str(INGEST_POLL_SECONDS)),
    )
    extract_workers: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=INGEST_EXTRACT_WORKERS,
        server_default=text(str(INGEST_EXTRACT_WORKERS)),
    )
    max_inflight_jobs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=INGEST_MAX_INFLIGHT_JOBS,
        server_default=text(str(INGEST_MAX_INFLIGHT_JOBS)),
    )
    embedding_concurrency: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=INGEST_EMBEDDING_CONCURRENCY,
        server_default=text(str(INGEST_EMBEDDING_CONCURRENCY)),
    )
    vision_description_language: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
        default=VISION_DESCRIPTION_LANGUAGE,
        server_default=text(f"'{VISION_DESCRIPTION_LANGUAGE}'"),
    )
    # The per-file upload limit every upload, share copy, and URL download uses.
    max_upload_bytes: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=INGEST_MAX_UPLOAD_BYTES,
        server_default=text(str(INGEST_MAX_UPLOAD_BYTES)),
    )
    vision_image_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    vision_document_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("now()"),
    )


__all__ = ["IngestConfigModel"]
