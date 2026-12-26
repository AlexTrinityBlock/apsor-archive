"""Request and response contracts for daily schedules.

Recurrence presets only, never cron: ``daily`` and ``weekdays`` take
``time_of_day``; ``weekly`` takes ``time_of_day`` and ``weekdays`` (ISO day
numbers, 1 is Monday ... 7 is Sunday); ``interval`` takes
``interval_minutes`` (5 to 1440); ``once`` takes ``run_date`` and
``time_of_day`` and fires a single time. ``time_zone`` is an IANA name.
"""

from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.module.agent.domain.schedule_domain import (
    INSTRUCTION_HARD_MAX_CHARS,
    MAX_INTERVAL_MINUTES,
    MAX_NAME_CHARS,
    MAX_TIME_ZONE_CHARS,
    MIN_INTERVAL_MINUTES,
    SCHEDULE_GRANTS,
    normalize_grants,
    valid_time_zone,
)

AgentScheduleRecurrence = Literal["daily", "weekdays", "weekly", "interval", "once"]
AgentScheduleLocale = Literal["en", "zh-TW", "zh-CN"]
# A Google action a schedule's runs may take without an approval card.
AgentScheduleGrant = Literal[
    "gmail_send",
    "gmail_trash",
    "calendar_create_event",
    "calendar_update_event",
    "calendar_delete_event",
]
AgentScheduleRunStatus = Literal["running", "waiting", "completed", "failed", "cancelled"]


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        raise ValueError("name must not be blank.")
    return cleaned


def _clean_instruction(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("instruction must not be blank.")
    return cleaned


def _check_time_zone(value: str | None) -> str | None:
    if value is not None and not valid_time_zone(value):
        raise ValueError("time_zone must be an IANA time zone name, such as Asia/Taipei.")
    return value


def _check_time(value: time | None) -> time | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        raise ValueError("time_of_day is a local time without an offset.")
    if value.second or value.microsecond:
        raise ValueError("time_of_day has minute precision (HH:MM).")
    return value


def _check_grants(value: list[str] | None) -> list[str] | None:
    return None if value is None else normalize_grants(value)


def _check_weekdays(value: list[int] | None) -> list[int] | None:
    if value is None:
        return None
    if not value:
        raise ValueError("weekdays needs at least one day.")
    return sorted(set(value))


class AgentScheduleCreateSchema(BaseModel):
    """Create a schedule; it starts enabled unless ``enabled`` is false."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    instruction: str = Field(min_length=1, max_length=INSTRUCTION_HARD_MAX_CHARS)
    recurrence: AgentScheduleRecurrence
    time_of_day: time | None = Field(
        default=None,
        description="Local HH:MM in time_zone; daily, weekdays, weekly, and once only.",
    )
    run_date: date | None = Field(
        default=None, description="once only: the local date (YYYY-MM-DD) in time_zone."
    )
    weekdays: list[int] | None = Field(
        default=None,
        max_length=7,
        description="weekly only: ISO day numbers, 1 is Monday ... 7 is Sunday.",
    )
    interval_minutes: int | None = Field(
        default=None,
        ge=MIN_INTERVAL_MINUTES,
        le=MAX_INTERVAL_MINUTES,
        description="interval only: minutes between runs, counted from when it is saved.",
    )
    time_zone: str = Field(min_length=1, max_length=MAX_TIME_ZONE_CHARS)
    locale: AgentScheduleLocale = Field(
        default="en", description="Interface language of the schedule's conversation."
    )
    enabled: bool = True
    auto_approve: list[AgentScheduleGrant] = Field(
        default_factory=list,
        max_length=len(SCHEDULE_GRANTS),
        description=(
            "The Google actions (by tool) this schedule's runs may take without an "
            "approval card; empty asks before each one."
        ),
    )
    chat_endpoint_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "The AI endpoint this schedule's conversation uses, one of the account's "
            "selectable endpoints. Omitted follows the account's schedule slot."
        ),
    )

    _name = field_validator("name")(_clean_name)
    _instruction = field_validator("instruction")(_clean_instruction)
    _zone = field_validator("time_zone")(_check_time_zone)
    _time = field_validator("time_of_day")(_check_time)
    _grants = field_validator("auto_approve")(_check_grants)

    @field_validator("weekdays")
    @classmethod
    def _days(cls, value: list[int] | None) -> list[int] | None:
        for day in value or []:
            if not 1 <= day <= 7:
                raise ValueError("weekdays are ISO day numbers from 1 (Monday) to 7 (Sunday).")
        return _check_weekdays(value)

    @model_validator(mode="after")
    def _fields_fit_recurrence(self) -> "AgentScheduleCreateSchema":
        problem = recurrence_problem(
            self.recurrence, self.time_of_day, self.weekdays, self.interval_minutes, self.run_date
        )
        if problem is not None:
            raise ValueError(problem)
        return self


class AgentScheduleUpdateSchema(BaseModel):
    """Change any subset of a schedule's fields (PATCH)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_CHARS)
    instruction: str | None = Field(
        default=None, min_length=1, max_length=INSTRUCTION_HARD_MAX_CHARS
    )
    recurrence: AgentScheduleRecurrence | None = None
    time_of_day: time | None = None
    run_date: date | None = None
    weekdays: list[int] | None = Field(default=None, max_length=7)
    interval_minutes: int | None = Field(
        default=None, ge=MIN_INTERVAL_MINUTES, le=MAX_INTERVAL_MINUTES
    )
    time_zone: str | None = Field(default=None, min_length=1, max_length=MAX_TIME_ZONE_CHARS)
    locale: AgentScheduleLocale | None = None
    enabled: bool | None = None
    auto_approve: list[AgentScheduleGrant] | None = Field(
        default=None, max_length=len(SCHEDULE_GRANTS)
    )
    chat_endpoint_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Choose one of the account's selectable endpoints; null follows the "
            "account's schedule slot again. Omitted leaves the choice unchanged."
        ),
    )

    _name = field_validator("name")(_clean_name)
    _instruction = field_validator("instruction")(_clean_instruction)
    _zone = field_validator("time_zone")(_check_time_zone)
    _time = field_validator("time_of_day")(_check_time)
    _grants = field_validator("auto_approve")(_check_grants)

    @field_validator("weekdays")
    @classmethod
    def _days(cls, value: list[int] | None) -> list[int] | None:
        for day in value or []:
            if not 1 <= day <= 7:
                raise ValueError("weekdays are ISO day numbers from 1 (Monday) to 7 (Sunday).")
        return _check_weekdays(value)


def recurrence_problem(
    recurrence: str,
    time_of_day: time | None,
    weekdays: list[int] | None,
    interval_minutes: int | None,
    run_date: date | None = None,
) -> str | None:
    """Why the fields do not fit the recurrence, or ``None``."""
    if recurrence == "interval":
        if interval_minutes is None:
            return "An interval schedule needs interval_minutes."
        if time_of_day is not None or weekdays is not None or run_date is not None:
            return "An interval schedule takes no time_of_day, weekdays, or run_date."
        return None
    if time_of_day is None:
        return f"A {recurrence} schedule needs time_of_day."
    if interval_minutes is not None:
        return f"A {recurrence} schedule takes no interval_minutes."
    if recurrence == "once":
        if run_date is None:
            return "A once schedule needs run_date."
        if weekdays is not None:
            return "A once schedule takes no weekdays."
        return None
    if run_date is not None:
        return f"A {recurrence} schedule takes no run_date."
    if recurrence == "weekly":
        if not weekdays:
            return "A weekly schedule needs at least one day in weekdays."
    elif weekdays is not None:
        return f"A {recurrence} schedule takes no weekdays."
    return None


class AgentScheduleRunSchema(BaseModel):
    """One firing of a schedule, newest first in ``recent_runs``.

    ``status`` is the run's status, or ``failed`` for a firing that started no
    run (``error_code`` says why, for example ``usage_limit_exceeded``).
    ``entry_id`` is the divider (or notice) entry in ``conversation_id``.
    """

    model_config = ConfigDict(frozen=True)

    at: datetime
    scheduled_for: datetime
    status: AgentScheduleRunStatus
    error_code: str | None
    entry_id: int
    conversation_id: int | None
    run_id: int | None
    manual: bool = Field(description="Started with Run now.")
    merged_count: int = Field(
        description="Missed occurrences combined into this firing (0 when on time)."
    )


class AgentScheduleSchema(BaseModel):
    """A schedule and what it did last."""

    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    instruction: str
    recurrence: AgentScheduleRecurrence
    time_of_day: time | None
    weekdays: list[int] | None
    interval_minutes: int | None
    run_date: date | None = Field(description="once only: the local date it runs.")
    time_zone: str
    locale: AgentScheduleLocale
    enabled: bool
    auto_approve: list[AgentScheduleGrant] = Field(
        description="The Google actions this schedule's runs take without an approval card."
    )
    conversation_id: int | None = Field(
        description="The schedule's conversation; null until it first runs."
    )
    chat_endpoint_id: int | None = Field(
        default=None,
        description="The chosen AI endpoint; null follows the account's schedule slot.",
    )
    next_run_at: datetime | None = Field(
        description="The next regular run; null while paused or after a once schedule ran."
    )
    run_now_requested_at: datetime | None = Field(
        description="A Run now request the worker has not started yet."
    )
    last_run: AgentScheduleRunSchema | None
    created_at: datetime
    updated_at: datetime


class AgentScheduleDetailSchema(AgentScheduleSchema):
    """One schedule with its recent runs (at most 10, newest first)."""

    recent_runs: list[AgentScheduleRunSchema]


class AgentScheduleLimitsSchema(BaseModel):
    """The limits the Schedules page checks before it saves."""

    model_config = ConfigDict(frozen=True)

    instruction_max_chars: int = Field(
        description=(
            "The longest instruction a schedule may be saved with now (root sets it "
            "in Settings); an existing longer schedule keeps running unchanged."
        )
    )


__all__ = [
    "AgentScheduleCreateSchema",
    "AgentScheduleDetailSchema",
    "AgentScheduleGrant",
    "AgentScheduleLimitsSchema",
    "AgentScheduleRunSchema",
    "AgentScheduleSchema",
    "AgentScheduleUpdateSchema",
    "recurrence_problem",
]
