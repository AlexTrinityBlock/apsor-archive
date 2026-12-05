"""Durable ingestion jobs for uploads, direct text documents, and re-ingest.

The job table is the queue, the progress ledger, and the crash-recovery record
for one worker pipeline. Large payloads are never stored here: uploads keep
their original bytes in file storage, direct text is written to a small
temporary storage key that the worker deletes after the job finishes, and a
re-ingest job references the current file row instead of owning any bytes.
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

INGEST_SOURCE_UPLOAD = "upload"
INGEST_SOURCE_TEXT = "text"
INGEST_SOURCE_REINGEST = "reingest"
INGEST_SOURCES = (INGEST_SOURCE_UPLOAD, INGEST_SOURCE_TEXT, INGEST_SOURCE_REINGEST)

# Why a re-ingest job re-extracts its source. ``vision`` is the owner's
# explicit re-ingest: the vision pass is forced with the current prompt.
# ``pages`` is the page-number re-index (``apsor-archive reindex-pages``): the
# file is extracted exactly like a fresh upload (vision only when the normal
# rules ask for it), so its chunks gain page numbers. A re-ingest job written
# before the mode existed has NULL, which means ``vision``.
REINGEST_MODE_VISION = "vision"
REINGEST_MODE_PAGES = "pages"
REINGEST_MODES = (REINGEST_MODE_VISION, REINGEST_MODE_PAGES)

INGEST_STATUS_QUEUED = "queued"
INGEST_STATUS_PARSING = "parsing"
INGEST_STATUS_CHUNKING = "chunking"
INGEST_STATUS_EMBEDDING = "embedding"
INGEST_STATUS_SUMMARIZING = "summarizing"
INGEST_STATUS_READY = "ready"
INGEST_STATUS_FAILED = "failed"
INGEST_STATUSES = (
    INGEST_STATUS_QUEUED,
    INGEST_STATUS_PARSING,
    INGEST_STATUS_CHUNKING,
    INGEST_STATUS_EMBEDDING,
    INGEST_STATUS_SUMMARIZING,
    INGEST_STATUS_READY,
    INGEST_STATUS_FAILED,
)
INGEST_ACTIVE_STATUSES = (
    INGEST_STATUS_QUEUED,
    INGEST_STATUS_PARSING,
    INGEST_STATUS_CHUNKING,
    INGEST_STATUS_EMBEDDING,
    INGEST_STATUS_SUMMARIZING,
)
INGEST_PROCESSING_STATUSES = (
    INGEST_STATUS_PARSING,
    INGEST_STATUS_CHUNKING,
    INGEST_STATUS_EMBEDDING,
    INGEST_STATUS_SUMMARIZING,
)


class FileIngestJobModel(Base):
    """One durable ingestion attempt for a file path.

    ``status`` is the lifecycle state, while ``stage`` is the human-readable
    sentence shown next to the progress bar. ``attempts`` is incremented when a
    worker claims the row, so startup recovery and manual retries stay bounded.
    """

    __tablename__ = "file_ingest_job"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "user_id"],
            ["file.id", "file.user_id"],
            name="fk_file_ingest_job_file_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["source_file_id", "user_id"],
            ["file.id", "file.user_id"],
            name="fk_file_ingest_job_source_file_user",
            ondelete="RESTRICT",
        ),
        # Only one active job may target a path per user. Ready and failed jobs
        # are historical and must not block a fresh upload.
        Index(
            "uq_file_ingest_job_active_path",
            "user_id",
            "path",
            unique=True,
            postgresql_where=text(
                "status IN ('queued', 'parsing', 'chunking', 'embedding', 'summarizing')"
            ),
        ),
        Index(
            "uq_file_ingest_job_file_id",
            "file_id",
            unique=True,
            postgresql_where=text("file_id IS NOT NULL"),
        ),
        # The file id a text job reserved at enqueue time for the version it
        # will publish, so the agent can read the new file before the worker
        # has created its row.
        Index(
            "uq_file_ingest_job_target_file_id",
            "user_id",
            "target_file_id",
            unique=True,
            postgresql_where=text("target_file_id IS NOT NULL"),
        ),
        Index("ix_file_ingest_job_status_created", "status", "created_at"),
        Index(
            "ix_file_ingest_job_user_id_status_created",
            "user_id",
            "status",
            "created_at",
        ),
        Index("ix_file_ingest_job_updated_at", "updated_at"),
        Index(
            "uq_file_ingest_job_source_file_active",
            "user_id",
            "source_file_id",
            unique=True,
            postgresql_where=text(
                "source_kind = 'reingest' AND status IN "
                "('queued', 'parsing', 'chunking', 'embedding', 'summarizing')"
            ),
        ),
        Index(
            "ix_file_ingest_job_user_id_source_file",
            "user_id",
            "source_file_id",
        ),
        CheckConstraint(
            "storage_backend IN ('local', 'r2', 's3')",
            name="storage_backend_valid",
        ),
        CheckConstraint(
            "(storage_key IS NULL) = (storage_backend IS NULL)",
            name="storage_backend_key_pair",
        ),
        CheckConstraint(
            "source_kind IN ('upload', 'text', 'reingest')",
            name="source_kind_valid",
        ),
        CheckConstraint(
            "source_kind <> 'reingest' OR (source_file_id IS NOT NULL "
            "AND storage_key IS NULL AND storage_backend IS NULL)",
            name="reingest_source",
        ),
        CheckConstraint(
            "reingest_mode IS NULL OR source_kind = 'reingest'",
            name="reingest_mode_reingest_only",
        ),
        CheckConstraint(
            "reingest_mode IS NULL OR reingest_mode IN ('vision', 'pages')",
            name="reingest_mode_valid",
        ),
        CheckConstraint(
            "status IN ('queued', 'parsing', 'chunking', 'embedding', "
            "'summarizing', 'ready', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "progress_pct >= 0 AND progress_pct <= 100",
            name="progress_pct_range",
        ),
        CheckConstraint(
            "stage_done IS NULL OR stage_done >= 0",
            name="stage_done_non_negative",
        ),
        CheckConstraint(
            "stage_total IS NULL OR stage_total >= 0",
            name="stage_total_non_negative",
        ),
        CheckConstraint(
            "stage_done IS NULL OR stage_total IS NULL OR stage_done <= stage_total",
            name="stage_done_within_total",
        ),
        CheckConstraint(
            "stage_unit IS NULL OR (char_length(stage_unit) >= 1 "
            "AND char_length(stage_unit) <= 16)",
            name="stage_unit_length",
        ),
        CheckConstraint(
            "chunks_total IS NULL OR chunks_total >= 0",
            name="chunks_total_non_negative",
        ),
        CheckConstraint(
            "chunks_embedded IS NULL OR chunks_embedded >= 0",
            name="chunks_embedded_non_negative",
        ),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("size_bytes >= 0", name="size_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_file_ingest_job_user_id_app_user",
        ),
        nullable=False,
    )
    file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # A text job reserves the id of the file version it will publish when it
    # is enqueued (no foreign key: the row does not exist yet). The worker
    # inserts its staged row with exactly this id, so ``read_file`` works on
    # it from the moment ``text_edit`` returns and keeps working afterwards.
    target_file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The file index profile key (``file_index_domain.profile_key``) captured
    # at enqueue time. The worker chunks with exactly this shape, and a reader
    # of the reserved id before indexing uses it too, so the chunk numbers
    # shown before indexing are the numbers stored. NULL (older jobs) means
    # the profile active when the worker runs.
    chunk_profile: Mapped[str | None] = mapped_column(String(48), nullable=True)
    # A fresh token per claim: the lease fence. Every write of a running
    # attempt (progress, staged rows, publication, failure) requires the job
    # to still carry its own token, so a worker that lost its lease to a
    # recovery and a second claim can no longer change the job or its file.
    attempt_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The publish fence of an upload or text job: the current file at ``path``
    # when the job was enqueued (``base_file_id``, NULL when the path was
    # free), recorded only when ``base_known``. The worker publishes only if
    # that is still the current file there, so a file moved onto the path, or
    # moved away from it, is never hidden behind the job's new version.
    # Older jobs (``base_known`` false) and re-ingest jobs, which have their
    # own ``ingest_source_stale`` fence, are not checked.
    base_file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    base_known: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    source_file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Set only on re-ingest jobs (see ``REINGEST_MODES``).
    reingest_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_backend: Mapped[str | None] = mapped_column(String(16), nullable=True)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=INGEST_STATUS_QUEUED,
        server_default=INGEST_STATUS_QUEUED,
    )
    stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress_pct: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    stage_done: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage_unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    chunks_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunks_embedded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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
