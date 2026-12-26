"""Daily schedules: the agent carries out a standing instruction at set times.

One row is one schedule of one account: a name, the instruction, a recurrence
preset (``daily``, ``weekdays``, ``weekly``, ``interval``, ``once``; never cron), an IANA
time zone, and the per-schedule Google opt-ins (``auto_approve``). The worker's schedule
dispatcher claims due rows across owners with a lease and an attempt token
(``FOR UPDATE SKIP LOCKED``), then, in the owner's own session and one
transaction, appends a notification entry to the schedule's conversation,
creates a headless run (``origin = schedule``), and advances ``next_run_at``.

The row is private: owner-only RLS, ``user_id`` cascades from ``app_user``
(account hard delete), and the conversation is an owner-safe composite
foreign key that becomes NULL when the conversation row is removed.
"""

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow


class AgentScheduleModel(Base):
    """One account's standing instruction and when it next fires."""

    __tablename__ = "agent_schedule"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_agent_schedule_id_user_id"),
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversation.id", "agent_conversation.user_id"],
            name="fk_agent_schedule_conversation_user",
            ondelete="SET NULL (conversation_id)",
        ),
        CheckConstraint(
            "recurrence IN ('daily', 'weekdays', 'weekly', 'interval', 'once')",
            name="recurrence_valid",
        ),
        CheckConstraint(
            "(recurrence IN ('daily', 'weekdays') AND time_of_day IS NOT NULL "
            "AND weekdays IS NULL AND interval_minutes IS NULL AND run_date IS NULL) "
            "OR (recurrence = 'weekly' AND time_of_day IS NOT NULL "
            "AND weekdays BETWEEN 1 AND 127 AND interval_minutes IS NULL AND run_date IS NULL) "
            "OR (recurrence = 'interval' AND time_of_day IS NULL "
            "AND weekdays IS NULL AND interval_minutes BETWEEN 5 AND 1440 AND run_date IS NULL) "
            "OR (recurrence = 'once' AND time_of_day IS NOT NULL "
            "AND weekdays IS NULL AND interval_minutes IS NULL AND run_date IS NOT NULL)",
            name="recurrence_fields",
        ),
        CheckConstraint("char_length(name) BETWEEN 1 AND 120", name="name_length"),
        # The hard cap; the effective limit is agent_config's, checked on save.
        CheckConstraint("char_length(instruction) BETWEEN 1 AND 100000", name="instruction_length"),
        CheckConstraint("char_length(time_zone) BETWEEN 1 AND 64", name="time_zone_length"),
        CheckConstraint("locale IN ('en', 'zh-TW', 'zh-CN')", name="locale_valid"),
        CheckConstraint("enabled = (next_run_at IS NOT NULL)", name="next_run_when_enabled"),
        CheckConstraint(
            "auto_approve <@ ARRAY['gmail_send', 'gmail_trash', 'calendar_create_event', "
            "'calendar_update_event', 'calendar_delete_event']::text[]",
            name="auto_approve_valid",
        ),
        Index(
            "ix_agent_schedule_due",
            "next_run_at",
            postgresql_where=text("enabled"),
        ),
        Index(
            "ix_agent_schedule_run_now",
            "run_now_requested_at",
            postgresql_where=text("run_now_requested_at IS NOT NULL"),
        ),
        Index("ix_agent_schedule_user_id", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="CASCADE",
            name="fk_agent_schedule_user_id_app_user",
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    recurrence: Mapped[str] = mapped_column(String(16), nullable=False)
    # Local wall-clock time in ``time_zone`` (calendar presets only).
    time_of_day: Mapped[time | None] = mapped_column(Time(), nullable=True)
    # ``weekly`` only: bit 0 is Monday ... bit 6 is Sunday.
    weekdays: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # ``interval`` only: every N minutes from ``anchor_at``.
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``once`` only: the local date in ``time_zone``; it fires at ``time_of_day``
    # that day, then the schedule switches itself off.
    run_date: Mapped[date | None] = mapped_column(Date(), nullable=True)
    time_zone: Mapped[str] = mapped_column(String(64), nullable=False)
    # The interface language a recreated conversation's companion persona uses.
    locale: Mapped[str] = mapped_column(
        String(8), nullable=False, default="en", server_default="en"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # The opt-ins: in this schedule's runs, the Google actions named here (by
    # tool: gmail_send, gmail_trash, calendar_create_event,
    # calendar_update_event, calendar_delete_event) run without an approval
    # card. Read by the backend from the run's ``schedule_id``, never from a
    # model argument; only the person sets them (the Schedules page, or an
    # approval card of the agent's request).
    auto_approve: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The endpoint this schedule's conversation chose. It lives on the schedule
    # because the conversation may not exist before the first firing; choosing
    # a model in that conversation writes here too. NULL follows the account's
    # schedule slot. Deleting the endpoint sets it to NULL.
    chat_provider_config_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "chat_provider_config.id",
            ondelete="SET NULL",
            name="fk_agent_schedule_chat_provider_config",
        ),
        nullable=True,
    )
    # The next regular occurrence (NULL while the schedule is paused).
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Interval schedules count from here (creation or the last timing edit).
    anchor_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    # A one-off "Run now" request; it never moves ``next_run_at``.
    run_now_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A due firing waits until here while the conversation's run is still running.
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The latest firings, newest first (at most ``SCHEDULE_HISTORY_LIMIT``):
    # ``{at, scheduled_for, manual, merged_count, entry_id, conversation_id,
    # run_id, error_code}``.
    history: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # A fresh token per claim fences the dispatcher's writes; a lease that
    # runs out makes the row claimable again.
    attempt_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


__all__ = ["AgentScheduleModel"]
