"""File records for the hierarchical File Library."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow


class FileModel(Base):
    """A stored file version.

    Re-uploading the same path creates a new row; the previous row is marked
    non-current instead of being deleted. Soft-deleted rows keep their id so a
    later insert never reuses it.
    """

    __tablename__ = "file"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_file_id_user_id"),
        ForeignKeyConstraint(
            ["supersedes_file_id", "user_id"],
            ["file.id", "file.user_id"],
            name="fk_file_supersedes_user",
            ondelete="SET NULL (supersedes_file_id)",
        ),
        Index(
            "uq_file_current_path",
            "user_id",
            "raw_file_path",
            unique=True,
            postgresql_where=text("is_current AND deleted_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["trash_entry_id", "user_id"],
            ["trash_entry.id", "trash_entry.user_id"],
            name="fk_file_trash_entry_user",
            ondelete="SET NULL (trash_entry_id)",
        ),
        Index(
            "ix_file_user_id_trash_entry_id",
            "user_id",
            "trash_entry_id",
            postgresql_where=text("trash_entry_id IS NOT NULL"),
        ),
        CheckConstraint(
            "trash_entry_id IS NULL OR deleted_at IS NOT NULL",
            name="trash_entry_deleted_only",
        ),
        Index("ix_file_updated_at", "updated_at"),
        Index("ix_file_user_id_updated_at", "user_id", "updated_at"),
        Index(
            "ix_file_path_trgm",
            "raw_file_path",
            postgresql_using="gin",
            postgresql_ops={"raw_file_path": "gin_trgm_ops"},
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("size_bytes >= 0", name="size_non_negative"),
        CheckConstraint(
            "storage_backend IN ('local', 'r2', 's3')",
            name="storage_backend_valid",
        ),
        CheckConstraint(
            "(storage_key IS NULL) = (storage_backend IS NULL)",
            name="storage_backend_key_pair",
        ),
        CheckConstraint(
            "(vision_prompt_sha256 IS NULL) = (vision_prompt_mode IS NULL)",
            name="vision_prompt_pair",
        ),
        CheckConstraint(
            "vision_prompt_mode IS NULL OR vision_prompt_mode IN ('image', 'document')",
            name="vision_prompt_mode_valid",
        ),
        CheckConstraint(
            "vision_prompt_sha256 IS NULL OR vision_prompt_sha256 ~ '^[0-9a-f]{64}$'",
            name="vision_prompt_sha256_format",
        ),
        CheckConstraint(
            "vision_description_language IS NULL "
            "OR char_length(btrim(vision_description_language)) BETWEEN 1 AND 80",
            name="vision_description_language_length",
        ),
        CheckConstraint(
            "page_index_version IS NULL OR page_index_version >= 1",
            name="page_index_version_positive",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_file_user_id_app_user",
        ),
        nullable=False,
    )
    raw_file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    extension: Mapped[str] = mapped_column(String(32), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_backend: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    document_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="text", server_default="text"
    )
    extraction_method: Mapped[str] = mapped_column(
        String(16), nullable=False, default="text", server_default="text"
    )
    vision_prompt_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vision_prompt_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    vision_description_language: Mapped[str | None] = mapped_column(String(80), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    supersedes_file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_current: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("true")
    )
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # The chunk shape this version's current chunks were built with, for
    # example ``tokens:256:32:c1+e1`` (see ``file_index_domain.profile_key``).
    # A key different from the global ``file_index_config`` marks the file's
    # index out of date until its owner rebuilds it.
    chunk_profile: Mapped[str | None] = mapped_column(String(48), nullable=True)
    # The page mapper version (``page_span_domain.PAGE_INDEX_VERSION``) this
    # version's chunks were cut with. NULL means the chunks predate page
    # numbers; ``apsor-archive reindex-pages`` re-ingests such PDF, DOCX, and
    # PPTX files so their chunks gain pages.
    page_index_version: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # Set while a worker's staged (never published) version waits for
    # publication: the claiming attempt's ``file_ingest_job.attempt_token``.
    # ``publish_pending`` clears it, and only a row that still carries a token
    # (the caller's own, when it names one) may be discarded, so a retry or a
    # stale worker can never delete or publish a version another run owns.
    staging_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The paper basket entry this deleted version belongs to (a file entry, or
    # the folder entry it was deleted with). NULL for live and historical rows.
    trash_entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
