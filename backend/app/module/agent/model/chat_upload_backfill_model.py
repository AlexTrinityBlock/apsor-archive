"""The ledger of the one-time move of temporary chat images into the archive.

Chat uploads are ordinary archive files now. The migration that retired the
``agent_chat_attachment`` table copied every image that was still stored into
this ledger; the worker (``ChatUploadBackfill``) moves each one into its
owner's chat-upload folder as a normal upload, rewrites the transcript
entries that named it, and keeps the row as the attachment-id → file-id map.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

# pending: still at its old key; moved: the archive file exists and the
# entries name it, the old object may remain; done: the old object is gone;
# missing: the old object could not be read (the entries keep their note);
# failed: gave up after the attempt budget.
BACKFILL_PENDING = "pending"
BACKFILL_MOVED = "moved"
BACKFILL_DONE = "done"
BACKFILL_MISSING = "missing"
BACKFILL_FAILED = "failed"
BACKFILL_STATUSES = (
    BACKFILL_PENDING,
    BACKFILL_MOVED,
    BACKFILL_DONE,
    BACKFILL_MISSING,
    BACKFILL_FAILED,
)
BACKFILL_MAX_ATTEMPTS = 5


class ChatUploadBackfillModel(Base):
    """One retired chat image and the archive file it became."""

    __tablename__ = "chat_upload_backfill"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_chat_upload_backfill_conversation_user",
            ondelete="SET NULL (conversation_id)",
        ),
        ForeignKeyConstraint(
            ["entry_id", "user_id"],
            ["agent_entry.id", "agent_entry.user_id"],
            name="fk_chat_upload_backfill_entry_user",
            ondelete="SET NULL (entry_id)",
        ),
        CheckConstraint(
            "status IN ('pending', 'moved', 'done', 'missing', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "storage_backend IN ('local', 'r2', 's3')",
            name="storage_backend_valid",
        ),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        Index("ix_chat_upload_backfill_user_status", "user_id", "status"),
    )

    # The retired ``agent_chat_attachment.id``; transcript items named it.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_chat_upload_backfill_user_id_app_user",
        ),
        nullable=False,
    )
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(16), nullable=False)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=BACKFILL_PENDING, server_default=BACKFILL_PENDING
    )
    # The archive file id the image became (reserved by its upload job).
    file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
