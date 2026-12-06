"""File index profile (global) and per-account index rebuild jobs (private).

``file_index_config`` is one read-all/root-write row: how file text is
chunked and how many file passages a search returns. ``file_index_rebuild_job``
is an owner-only durable job that re-chunks that account's current files into
the configured profile, run by the dedicated worker.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

REBUILD_QUEUED = "queued"
REBUILD_RUNNING = "running"
REBUILD_PAUSED = "paused"
REBUILD_CANCELLING = "cancelling"
REBUILD_CANCELLED = "cancelled"
REBUILD_COMPLETED = "completed"
REBUILD_FAILED = "failed"
REBUILD_STATUSES = (
    REBUILD_QUEUED,
    REBUILD_RUNNING,
    REBUILD_PAUSED,
    REBUILD_CANCELLING,
    REBUILD_CANCELLED,
    REBUILD_COMPLETED,
    REBUILD_FAILED,
)
REBUILD_ACTIVE_STATUSES = (
    REBUILD_QUEUED,
    REBUILD_RUNNING,
    REBUILD_PAUSED,
    REBUILD_CANCELLING,
)
REBUILD_SCOPE_OUTDATED = "outdated"
REBUILD_SCOPE_ALL = "all"


class FileIndexConfigModel(Base):
    """The singleton (id=1) file chunking and file retrieval profile."""

    __tablename__ = "file_index_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "preset IN ('precise', 'balanced', 'legacy', 'custom')",
            name="preset_valid",
        ),
        CheckConstraint("chunk_unit IN ('tokens', 'chars')", name="chunk_unit_valid"),
        CheckConstraint(
            "(chunk_unit = 'tokens' AND chunk_size BETWEEN 64 AND 2048) "
            "OR (chunk_unit = 'chars' AND chunk_size BETWEEN 1000 AND 20000)",
            name="chunk_size_range",
        ),
        CheckConstraint(
            "chunk_overlap >= 0 AND chunk_overlap * 2 <= chunk_size",
            name="chunk_overlap_range",
        ),
        CheckConstraint(
            "file_search_top_k BETWEEN 1 AND 30",
            name="file_search_top_k_range",
        ),
        CheckConstraint(
            "memory_search_top_k BETWEEN 1 AND 30",
            name="memory_search_top_k_range",
        ),
        CheckConstraint(
            "summary_search_top_k BETWEEN 1 AND 30",
            name="summary_search_top_k_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1, autoincrement=False)
    preset: Mapped[str] = mapped_column(String(16), nullable=False)
    chunk_unit: Mapped[str] = mapped_column(String(8), nullable=False)
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_overlap: Mapped[int] = mapped_column(Integer, nullable=False)
    file_search_top_k: Mapped[int] = mapped_column(Integer, nullable=False)
    memory_search_top_k: Mapped[int] = mapped_column(
        Integer, nullable=False, default=16, server_default=text("16")
    )
    summary_search_top_k: Mapped[int] = mapped_column(
        Integer, nullable=False, default=16, server_default=text("16")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )


class FileIndexRebuildJobModel(Base):
    """One account's durable file-index rebuild."""

    __tablename__ = "file_index_rebuild_job"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_file_index_rebuild_job_id_user_id"),
        CheckConstraint(
            "status IN ('queued', 'running', 'paused', 'cancelling', 'cancelled', "
            "'completed', 'failed')",
            name="status_valid",
        ),
        CheckConstraint("scope IN ('outdated', 'all')", name="scope_valid"),
        CheckConstraint("requested_by IN ('self', 'root')", name="requested_by_valid"),
        CheckConstraint(
            "files_total >= 0 AND files_done >= 0 AND files_skipped >= 0 "
            "AND chunks_written >= 0 AND contexts_generated >= 0 "
            "AND contexts_missing >= 0 AND attempts >= 0",
            name="counters_non_negative",
        ),
        # One active rebuild per account.
        Index(
            "uq_file_index_rebuild_job_active",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running', 'paused', 'cancelling')"),
        ),
        Index("ix_file_index_rebuild_job_status", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("app_user.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=REBUILD_QUEUED)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    target_profile: Mapped[str] = mapped_column(String(48), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(8), nullable=False, default="self")
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    cursor_file_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    files_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    files_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    files_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    contexts_generated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    contexts_missing: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimate: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("now()"),
    )


__all__ = [
    "REBUILD_ACTIVE_STATUSES",
    "REBUILD_CANCELLED",
    "REBUILD_CANCELLING",
    "REBUILD_COMPLETED",
    "REBUILD_FAILED",
    "REBUILD_PAUSED",
    "REBUILD_QUEUED",
    "REBUILD_RUNNING",
    "REBUILD_SCOPE_ALL",
    "REBUILD_SCOPE_OUTDATED",
    "REBUILD_STATUSES",
    "FileIndexConfigModel",
    "FileIndexRebuildJobModel",
]
