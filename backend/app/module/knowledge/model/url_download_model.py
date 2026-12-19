"""Durable URL downloads: the agent's ``download_url`` tool and its worker.

One row is one download of one public URL into the owner's File Library. The
agent tool inserts it as ``queued`` and returns at once; the dedicated worker
claims it, holds the HTTP connection, streams the body into storage, and then
hands the stored bytes to an ordinary upload ingest job. The row is the queue,
the progress ledger, and the crash-recovery record, like ``file_ingest_job``.

``file_id`` and ``ingest_job_id`` are weak references (no foreign key), like
``file_ingest_job.target_file_id``: the file id is reserved before the worker
publishes the file, and a purged file version must not take the download's
history with it. Every read is owner-scoped by RLS.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

URL_DOWNLOAD_STATUS_QUEUED = "queued"
URL_DOWNLOAD_STATUS_DOWNLOADING = "downloading"
URL_DOWNLOAD_STATUS_INGESTING = "ingesting"
URL_DOWNLOAD_STATUS_READY = "ready"
URL_DOWNLOAD_STATUS_FAILED = "failed"
URL_DOWNLOAD_STATUS_CANCELED = "canceled"
URL_DOWNLOAD_STATUSES = (
    URL_DOWNLOAD_STATUS_QUEUED,
    URL_DOWNLOAD_STATUS_DOWNLOADING,
    URL_DOWNLOAD_STATUS_INGESTING,
    URL_DOWNLOAD_STATUS_READY,
    URL_DOWNLOAD_STATUS_FAILED,
    URL_DOWNLOAD_STATUS_CANCELED,
)
URL_DOWNLOAD_TERMINAL_STATUSES = (
    URL_DOWNLOAD_STATUS_READY,
    URL_DOWNLOAD_STATUS_FAILED,
    URL_DOWNLOAD_STATUS_CANCELED,
)


class UrlDownloadModel(Base):
    """One download of a public URL into the owner's File Library."""

    __tablename__ = "url_download"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_url_download_conversation_user",
            ondelete="CASCADE",
        ),
        Index("ix_url_download_status_created", "status", "created_at"),
        Index("ix_url_download_user_id_created", "user_id", "created_at"),
        Index("ix_url_download_user_id_conversation", "user_id", "conversation_id"),
        Index(
            "ix_url_download_origin_run",
            "user_id",
            "origin_run_id",
            postgresql_where=text("origin_run_id IS NOT NULL"),
        ),
        CheckConstraint(
            "status IN ('queued', 'downloading', 'ingesting', 'ready', 'failed', 'canceled')",
            name="status_valid",
        ),
        CheckConstraint(
            "storage_backend IS NULL OR storage_backend IN ('local', 'r2', 's3')",
            name="storage_backend_valid",
        ),
        CheckConstraint(
            "(storage_key IS NULL) = (storage_backend IS NULL)",
            name="storage_backend_key_pair",
        ),
        CheckConstraint("bytes_done >= 0", name="bytes_done_non_negative"),
        CheckConstraint("bytes_total IS NULL OR bytes_total >= 0", name="bytes_total_non_negative"),
        CheckConstraint(
            "bytes_per_second IS NULL OR bytes_per_second >= 0",
            name="bytes_per_second_non_negative",
        ),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint(
            "char_length(url) >= 1 AND char_length(url) <= 2048",
            name="url_length",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="CASCADE",
            name="fk_url_download_user_id_app_user",
        ),
        nullable=False,
    )
    # The conversation whose tool call asked for it, when there is one.
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The agent run whose tool call asked for it (a weak reference), and
    # whether that agent wants to be woken when it ends: a database trigger
    # then records an ``agent_wakeup`` row in the same transaction as the
    # terminal transition. The worker itself knows nothing of the agent.
    origin_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    wake_agent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The normalized URL the tool accepted, and the last URL after redirects.
    url: Mapped[str] = mapped_column(Text, nullable=False)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    folder_path: Mapped[str] = mapped_column(Text, nullable=False)
    # The name the call asked for; ``None`` lets the server's name win.
    requested_file_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The name and path chosen so far; the worker settles both when the
    # response headers arrive and again when it picks a free path.
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    target_path: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=URL_DOWNLOAD_STATUS_QUEUED,
        server_default=URL_DOWNLOAD_STATUS_QUEUED,
    )
    bytes_done: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    # ``None`` while the server has not said how large the body is.
    bytes_total: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bytes_per_second: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The object being written while ``downloading``. It moves to the ingest
    # job when the download is handed over, so this is cleared then.
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_backend: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ingest_job_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # A fresh token per claim fences every write of a running attempt.
    attempt_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("now()"),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = [
    "URL_DOWNLOAD_STATUSES",
    "URL_DOWNLOAD_STATUS_CANCELED",
    "URL_DOWNLOAD_STATUS_DOWNLOADING",
    "URL_DOWNLOAD_STATUS_FAILED",
    "URL_DOWNLOAD_STATUS_INGESTING",
    "URL_DOWNLOAD_STATUS_QUEUED",
    "URL_DOWNLOAD_STATUS_READY",
    "URL_DOWNLOAD_TERMINAL_STATUSES",
    "UrlDownloadModel",
]
