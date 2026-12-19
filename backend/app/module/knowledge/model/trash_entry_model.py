"""Paper basket entries: one row per file or folder moved out of the File Library.

Deleting from the library is a soft delete: the file rows keep their bytes,
chunks, and history, and are marked ``deleted_at`` / not current. A
``trash_entry`` groups what one deletion removed so the paper basket can show
it as one item. A deleted folder is one entry whose current files point at it
through ``file.trash_entry_id``; its folder rows are removed, so the entry
keeps the relative paths of every subfolder (``folder_paths``) to browse and
recreate them. The same path deleted twice is two entries.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

TRASH_KIND_FILE = "file"
TRASH_KIND_FOLDER = "folder"
DELETED_BY_USER = "user"
DELETED_BY_AGENT = "agent"


class TrashEntryModel(Base):
    """One item in an account's paper basket."""

    __tablename__ = "trash_entry"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_trash_entry_id_user_id"),
        Index("ix_trash_entry_user_id_id", "user_id", "id"),
        Index("ix_trash_entry_user_id_parent_path", "user_id", "parent_path", "id"),
        # The paper basket table's default sort and its name sort (keyset pages).
        Index("ix_trash_entry_user_id_deleted_at", "user_id", "deleted_at", "id"),
        Index("ix_trash_entry_user_id_lower_name", "user_id", text("lower(name)"), "id"),
        CheckConstraint("kind IN ('file', 'folder')", name="kind_valid"),
        CheckConstraint("deleted_by IN ('user', 'agent')", name="deleted_by_valid"),
        CheckConstraint(
            "conversation_id IS NULL OR deleted_by = 'agent'",
            name="conversation_agent_only",
        ),
        CheckConstraint(
            "file_count >= 0 AND folder_count >= 0 AND size_bytes >= 0",
            name="counts_non_negative",
        ),
        CheckConstraint(
            "kind = 'folder' OR (folder_count = 0 AND cardinality(folder_paths) = 0)",
            name="file_has_no_folders",
        ),
        CheckConstraint("char_length(name) >= 1", name="name_not_empty"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="CASCADE",
            name="fk_trash_entry_user_id_app_user",
        ),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # The full path the file or folder had when it was deleted, and its parent.
    original_path: Mapped[str] = mapped_column(Text, nullable=False)
    parent_path: Mapped[str] = mapped_column(Text, nullable=False)
    # Folder entries only: every subfolder below the root, relative to it
    # ("/raw", "/raw/2019"), including empty ones, so restore recreates them.
    folder_paths: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    # What the entry still holds: a single-file restore from a folder entry
    # lowers these.
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    folder_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    deleted_by: Mapped[str] = mapped_column(String(8), nullable=False, default=DELETED_BY_USER)
    # The conversation whose agent moved it here. The migration adds the
    # owner-safe ``(conversation_id, user_id)`` foreign key to
    # ``agent_conversation`` (SET NULL on delete); it is not declared here so
    # the knowledge models never depend on the agent slice's tables.
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    # "Date modified" as the File Library showed it just before the deletion:
    # a file's ``updated_at``; for a folder the newest of its files (the
    # folder's own ``updated_at`` when it held none).
    modified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
