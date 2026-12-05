"""Per-account Librarian access: which library changes wait for the person.

One optional row per account. A missing row means every switch is off, so the
librarian writes, moves, and uses the paper basket automatically, exactly as
before the switches existed. The row is private (owner-only RLS); root has no
cross-account view of it.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow


class LibrarianAccessModel(Base):
    """Whether the agent asks before writing, moving, or trashing files."""

    __tablename__ = "librarian_access"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="CASCADE",
            name="fk_librarian_access_user_id_app_user",
        ),
        primary_key=True,
    )
    ask_before_write: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    ask_before_move: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    ask_before_trash: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("now()"),
    )
