"""Durable wake-ups: background work finished, so the agent may continue.

One row is one finished piece of background work (today a ``download_url``
download) that a conversation's agent started and is owed the result of. The
producer is a database trigger on ``url_download``: in the same transaction
as the download's terminal transition it inserts the row, idempotently by
``(user_id, wakeup_key)``. The worker's dispatcher claims due rows with a
lease and an attempt token, waits for every job the same run started (the
fan-in barrier, bounded by a TTL), and then appends one notification entry
and starts a headless agent run, or records why it did not.

The row is private: owner-only RLS, and ``user_id`` cascades from
``app_user`` (account hard delete) and the conversation from
``agent_conversation``.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

WAKEUP_PENDING = "pending"
WAKEUP_WAITING_BARRIER = "waiting_barrier"
WAKEUP_DELIVERED = "delivered"
WAKEUP_MERGED = "merged"
WAKEUP_CAPPED = "capped"
WAKEUP_CANCELED = "canceled"
WAKEUP_FAILED = "failed"
WAKEUP_STATUSES = (
    WAKEUP_PENDING,
    WAKEUP_WAITING_BARRIER,
    WAKEUP_DELIVERED,
    WAKEUP_MERGED,
    WAKEUP_CAPPED,
    WAKEUP_CANCELED,
    WAKEUP_FAILED,
)
# Rows the dispatcher still has to deliver.
WAKEUP_OPEN_STATUSES = (WAKEUP_PENDING, WAKEUP_WAITING_BARRIER)
WAKEUP_SOURCE_URL_DOWNLOAD = "url_download"


class AgentWakeupModel(Base):
    """One finished background job whose result the agent is owed."""

    __tablename__ = "agent_wakeup"
    __table_args__ = (
        UniqueConstraint("user_id", "wakeup_key", name="uq_agent_wakeup_user_key"),
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_agent_wakeup_conversation_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["origin_run_id", "user_id"],
            ["agent_run.id", "agent_run.user_id"],
            name="fk_agent_wakeup_origin_run_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["delivered_run_id", "user_id"],
            ["agent_run.id", "agent_run.user_id"],
            name="fk_agent_wakeup_delivered_run_user",
            ondelete="SET NULL (delivered_run_id)",
        ),
        CheckConstraint(
            "status IN ('pending', 'waiting_barrier', 'delivered', 'merged', "
            "'capped', 'canceled', 'failed')",
            name="status_valid",
        ),
        CheckConstraint("source_kind IN ('url_download')", name="source_kind_valid"),
        Index(
            "ix_agent_wakeup_due",
            "deliver_after",
            postgresql_where=text("status IN ('pending', 'waiting_barrier')"),
        ),
        Index("ix_agent_wakeup_origin", "user_id", "conversation_id", "origin_run_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="CASCADE",
            name="fk_agent_wakeup_user_id_app_user",
        ),
        nullable=False,
    )
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # The run whose tool call started the work; wake-ups sharing it are
    # delivered together (the fan-in barrier).
    origin_run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # ``<source_kind>:<source_id>``: a repeated terminal transition inserts nothing.
    wakeup_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=WAKEUP_PENDING,
        server_default=WAKEUP_PENDING,
    )
    # The work's terminal state (status, file id, path, size, error code).
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # Why a wake-up ended without a run (``capped``, ``failed``, ``canceled``).
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    deliver_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # A fresh token per claim fences the dispatcher's writes, like the other
    # worker ledgers; a lease that runs out makes the row claimable again.
    attempt_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


__all__ = [
    "WAKEUP_CANCELED",
    "WAKEUP_CAPPED",
    "WAKEUP_DELIVERED",
    "WAKEUP_FAILED",
    "WAKEUP_MERGED",
    "WAKEUP_OPEN_STATUSES",
    "WAKEUP_PENDING",
    "WAKEUP_SOURCE_URL_DOWNLOAD",
    "WAKEUP_STATUSES",
    "WAKEUP_WAITING_BARRIER",
    "AgentWakeupModel",
]
