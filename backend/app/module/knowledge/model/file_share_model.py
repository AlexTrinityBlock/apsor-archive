"""Read-only shares of one file or one folder subtree with another account."""

from datetime import datetime
from typing import Final

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

SHARE_KIND_FILE: Final = "file"
SHARE_KIND_FOLDER: Final = "folder"
SHARE_PERMISSION_READ: Final = "read"


class FileShareModel(Base):
    """One owner → recipient grant over a file or a folder subtree.

    ``user_id`` is the owner. ``folder_path`` mirrors the shared folder's path
    and is maintained by the ``trg_folder_share_path`` trigger, so the RLS
    policy on ``folder`` never has to read ``folder`` itself. A file share
    follows the file to its newest version through ``trg_file_share_version``.
    """

    __tablename__ = "file_share"
    __table_args__ = (
        CheckConstraint("item_kind IN ('file', 'folder')", name="item_kind_valid"),
        CheckConstraint(
            "(item_kind = 'file' AND file_id IS NOT NULL AND folder_id IS NULL "
            "AND folder_path IS NULL) OR (item_kind = 'folder' AND folder_id IS NOT NULL "
            "AND file_id IS NULL AND folder_path IS NOT NULL)",
            name="item_target",
        ),
        CheckConstraint("permission = 'read'", name="permission_read_only"),
        CheckConstraint("recipient_user_id <> user_id", name="not_self"),
        ForeignKeyConstraint(
            ["file_id", "user_id"],
            ["file.id", "file.user_id"],
            name="fk_file_share_file_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["folder_id", "user_id"],
            ["folder.id", "folder.user_id"],
            name="fk_file_share_folder_user",
            ondelete="CASCADE",
        ),
        Index(
            "uq_file_share_file_recipient",
            "user_id",
            "file_id",
            "recipient_user_id",
            unique=True,
            postgresql_where=text("file_id IS NOT NULL"),
        ),
        Index(
            "uq_file_share_folder_recipient",
            "user_id",
            "folder_id",
            "recipient_user_id",
            unique=True,
            postgresql_where=text("folder_id IS NOT NULL"),
        ),
        Index("ix_file_share_recipient_user_id", "recipient_user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("app_user.id", ondelete="RESTRICT", name="fk_file_share_user_id_app_user"),
        nullable=False,
    )
    recipient_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_file_share_recipient_user_id_app_user",
        ),
        nullable=False,
    )
    item_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    folder_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    folder_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    permission: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=SHARE_PERMISSION_READ,
        server_default=SHARE_PERMISSION_READ,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
