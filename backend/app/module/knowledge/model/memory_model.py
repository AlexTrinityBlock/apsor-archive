"""Linear memory records with explicit supersession history."""

from datetime import datetime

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
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

MEMORY_ACTIVE = "active"
MEMORY_DEPRECATED = "deprecated"
MEMORY_STATUSES = (MEMORY_ACTIVE, MEMORY_DEPRECATED)

MEMORY_SOURCE_MANUAL = "manual"
MEMORY_SOURCE_AI = "ai"
MEMORY_SOURCE_IMPORT = "import"
MEMORY_SOURCES = (MEMORY_SOURCE_MANUAL, MEMORY_SOURCE_AI, MEMORY_SOURCE_IMPORT)

# Whose memory a row is. ``user``: the person's archive. ``agent``: the
# account's own agent memories (every librarian and the plain assistant of the
# account share them). ``story``: the librarians' central story, a global row
# (``user_id IS NULL``) in one ``locale`` that every account of that story
# language reads and only root writes. ``life_story``: a life story a librarian
# wrote for this account, an owner row with the story's ``locale``; its
# metadata (companion, weight, status) lives in ``companion_generated_story``.
# Only the companion pipeline and root's companion administration change it.
MEMORY_SUBJECT_USER = "user"
MEMORY_SUBJECT_AGENT = "agent"
MEMORY_SUBJECT_STORY = "story"
MEMORY_SUBJECT_LIFE_STORY = "life_story"
# The transaction-local ``app.life_story_writer`` value of the companion
# pipeline's writer; the ``memory_life_story_guard`` trigger refuses every other
# insert, update, or delete of a life story (root's companion admin scope may
# update only title, content, updated_at and deleted_at).
LIFE_STORY_WRITER = "worker"
MEMORY_SUBJECTS = (
    MEMORY_SUBJECT_USER,
    MEMORY_SUBJECT_AGENT,
    MEMORY_SUBJECT_STORY,
    MEMORY_SUBJECT_LIFE_STORY,
)
STORY_LOCALES = ("en", "zh-TW", "zh-CN")


class MemoryModel(Base):
    """One memory on the timeline.

    A deprecated memory keeps its row and its content. It is deprecated either
    because a successor replaced it (``superseded_by_id``) or because the user
    retired it directly (``deprecated_at`` with no successor). Only its search
    chunk is marked non-current; ``read_memory`` can still walk the whole chain.

    ``subject`` separates the person's memories, the agent's own memories, and
    the global story memories, and the life stories (see ``MEMORY_SUBJECTS``).
    A story row has no owner (``user_id IS NULL``) and a ``locale``; a life
    story has an owner and a ``locale``; every other row has an owner and no
    locale.
    """

    __tablename__ = "memory"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_memory_id_user_id"),
        ForeignKeyConstraint(
            ["superseded_by_id", "user_id"],
            ["memory.id", "memory.user_id"],
            name="fk_memory_superseded_by_user",
            ondelete="SET NULL (superseded_by_id)",
        ),
        Index(
            "ix_memory_time_active",
            "memory_time",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_memory_user_id_time_active",
            "user_id",
            "memory_time",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_memory_user_subject_time_active",
            "user_id",
            "subject",
            "memory_time",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_memory_story_locale_time",
            "locale",
            "memory_time",
            postgresql_where=text("subject = 'story' AND deleted_at IS NULL"),
        ),
        # Backstop for the story seed: one live story memory per title and
        # locale (titles are "<librarian> — <first words>", unique per locale
        # in the shipped lore).
        Index(
            "ux_memory_story_locale_title",
            "locale",
            "title",
            unique=True,
            postgresql_where=text("subject = 'story' AND deleted_at IS NULL"),
        ),
        Index(
            "ix_memory_life_story_user",
            "user_id",
            "memory_time",
            postgresql_where=text("subject = 'life_story' AND deleted_at IS NULL"),
        ),
        Index("ix_memory_superseded_by", "superseded_by_id"),
        Index("ix_memory_supersedes_ids", "supersedes_ids", postgresql_using="gin"),
        CheckConstraint("status IN ('active', 'deprecated')", name="status_valid"),
        CheckConstraint("source IN ('manual', 'ai', 'import')", name="source_valid"),
        CheckConstraint(
            "status = 'active' OR superseded_by_id IS NOT NULL OR deprecated_at IS NOT NULL",
            name="deprecated_has_provenance",
        ),
        CheckConstraint(
            "deprecated_reason IS NULL OR char_length(deprecated_reason) <= 500",
            name="deprecated_reason_length",
        ),
        CheckConstraint("char_length(title) BETWEEN 1 AND 120", name="title_length"),
        CheckConstraint(
            "subject IN ('user', 'agent', 'story', 'life_story')", name="subject_valid"
        ),
        CheckConstraint(
            "(subject IN ('story', 'life_story')) = (locale IS NOT NULL) "
            "AND (locale IS NULL OR locale IN ('en', 'zh-TW', 'zh-CN'))",
            name="story_locale",
        ),
        CheckConstraint("(subject = 'story') = (user_id IS NULL)", name="story_global"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # NULL only for a global story memory.
    user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_memory_user_id_app_user",
        ),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=MEMORY_ACTIVE)
    superseded_by_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deprecated_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    supersedes_ids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), nullable=False, default=list, server_default=text("'{}'::bigint[]")
    )
    memory_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False, default=MEMORY_SOURCE_MANUAL)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subject: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MEMORY_SUBJECT_USER,
        server_default=text("'user'"),
    )
    # The story language of a story memory; NULL for every other row.
    locale: Mapped[str | None] = mapped_column(String(8), nullable=True)
