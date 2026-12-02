"""ORM models for companion stories: persona overrides and bonds.

Both tables are private (owner-only RLS):

- ``companion_story``: one account's copy-on-write persona for one companion in
  one locale. A preset story references ``preset_id``; a custom companion's
  story references ``(companion_id, user_id)`` and cascades with it.
- ``companion_bond``: completed runs and conversations per companion and when they first met,
  and the run count at the last story moment.

The librarians' lore is no longer stored here: the central story is the
global ``memory`` rows with ``subject = 'story'``, and every account's own
agent memories are ``memory`` rows with ``subject = 'agent'``.

Bond rows are keyed by the companion reference string so they stay
locale-independent; the service clears them when a custom companion is deleted.
"""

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
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import (
    text as sql_text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

_LOCALES = "'en', 'zh-TW', 'zh-CN'"
_WEIGHTS = "'everyday', 'past', 'heart'"


class CompanionStoryModel(Base):
    """One account's persona and lore override for one companion and locale."""

    __tablename__ = "companion_story"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_companion_story_id_user_id"),
        ForeignKeyConstraint(
            ["companion_id", "user_id"],
            ["companion.id", "companion.user_id"],
            name="fk_companion_story_companion_user",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(preset_id IS NULL) <> (companion_id IS NULL)",
            name="one_target",
        ),
        CheckConstraint(f"locale IN ({_LOCALES})", name="locale_valid"),
        CheckConstraint(
            "persona IS NULL OR char_length(persona) BETWEEN 1 AND 4000",
            name="persona_length",
        ),
        Index(
            "uq_companion_story_preset",
            "user_id",
            "preset_id",
            "locale",
            unique=True,
            postgresql_where=sql_text("preset_id IS NOT NULL"),
        ),
        Index(
            "uq_companion_story_custom",
            "user_id",
            "companion_id",
            "locale",
            unique=True,
            postgresql_where=sql_text("companion_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_companion_story_user_id_app_user",
        ),
        nullable=False,
    )
    preset_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    companion_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    locale: Mapped[str] = mapped_column(String(8), nullable=False)
    persona: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=sql_text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=sql_text("now()"),
    )


class CompanionBondModel(Base):
    """Completed runs and conversations with one companion, and when they first met."""

    __tablename__ = "companion_bond"
    __table_args__ = (
        CheckConstraint("completed_runs >= 0", name="runs_non_negative"),
        CheckConstraint(
            "char_length(companion_ref) BETWEEN 1 AND 64",
            name="companion_ref_length",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_companion_bond_user_id_app_user",
        ),
        primary_key=True,
    )
    companion_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    completed_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=sql_text("0"),
    )
    first_met_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_story_run: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Distinct conversations with this companion (counted once per conversation
    # id, which only increases) and the count at the last life story.
    conversations: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=sql_text("0"),
    )
    last_conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_life_story_conversations: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=sql_text("0"),
    )
    admin_adjusted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=sql_text("now()"),
    )


__all__ = [
    "CompanionBondModel",
    "CompanionStoryModel",
]
