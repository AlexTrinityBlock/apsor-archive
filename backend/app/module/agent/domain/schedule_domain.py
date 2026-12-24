"""Pure rules for daily schedules: when they fire and what the agent is told.

A schedule is a recurrence preset (never cron) in one IANA time zone:

* ``daily`` and ``weekdays`` (Monday to Friday) fire at ``time_of_day``;
* ``weekly`` fires at ``time_of_day`` on the days of a bitmask (bit 0 is
  Monday ... bit 6 is Sunday);
* ``interval`` fires every ``interval_minutes`` (at least 5) counted from its
  anchor, the time it was created or its timing was last edited;
* ``once`` fires a single time, at ``time_of_day`` on the local date
  ``run_date``. It has no occurrence after that one, so the firing switches
  the schedule off.

Calendar occurrences are computed on the local wall clock and converted to
UTC with ``fold = 0``: a local time a DST change skips moves forward by the
gap (02:30 on a spring-forward night fires at 03:30), and a local time the
change repeats fires once, at its first occurrence.

The provider sees one strict XML block, appended as a new ``pi.user`` entry
(never rendered into earlier context), followed by one trusted instruction
line. The UI sees ``data.schedule`` and renders a divider, never the XML.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.module.agent.domain.wakeup_domain import WAKEUP_DATA_KEY
from app.module.agent.domain.xml_domain import attributes, xml_text

RECURRENCE_DAILY = "daily"
RECURRENCE_WEEKDAYS = "weekdays"
RECURRENCE_WEEKLY = "weekly"
RECURRENCE_INTERVAL = "interval"
RECURRENCE_ONCE = "once"
RECURRENCES = (
    RECURRENCE_DAILY,
    RECURRENCE_WEEKDAYS,
    RECURRENCE_WEEKLY,
    RECURRENCE_INTERVAL,
    RECURRENCE_ONCE,
)
# Monday to Friday as a weekday bitmask (bit 0 is Monday).
WEEKDAYS_MASK = 0b0011111
ALL_DAYS_MASK = 0b1111111
MIN_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 24 * 60
MAX_NAME_CHARS = 120
# A schedule's instruction is checked against the root-editable
# ``agent_config.schedule_instruction_max_chars`` (default, lowest, and highest
# allowed value below); the request schemas, the tool arguments, and the
# ``agent_schedule`` check constraint only enforce the hard cap.
DEFAULT_INSTRUCTION_MAX_CHARS = 10_000
MIN_INSTRUCTION_MAX_CHARS = 1_000
INSTRUCTION_HARD_MAX_CHARS = 100_000
MAX_TIME_ZONE_CHARS = 64
# Schedules one account may keep.
MAX_SCHEDULES_PER_ACCOUNT = 50
# Firings kept in ``agent_schedule.history`` (the detail page's recent runs).
SCHEDULE_HISTORY_LIMIT = 10
# Occurrences counted at most when coalescing missed firings.
MISSED_COUNT_CAP = 10_000

# The Google actions a schedule may let its runs take without an approval
# card, each granted on its own (``agent_schedule.auto_approve``), in the
# order the interface lists them.
SCHEDULE_GRANTS = (
    "gmail_send",
    "gmail_trash",
    "calendar_create_event",
    "calendar_update_event",
    "calendar_delete_event",
)

# ``agent_run.origin`` of a run a schedule started.
RUN_ORIGIN_SCHEDULE = "schedule"
# ``data.schedule`` marks a ``pi.user`` entry as a schedule's notification,
# not something the person wrote. Every "real user message" rule checks it.
SCHEDULE_DATA_KEY = "schedule"
# The ``ui.notice`` reason for a firing that started no run.
NOTICE_SCHEDULE_FAILED = "schedule_failed"
# ``auto_approved`` on a stored tool result the schedule's opt-in authorized.
AUTO_APPROVED_BY_SCHEDULE = "schedule"
# ``agent_approval.expired_reason`` values a schedule sets.
EXPIRED_NEWER_RUN = "newer_run"
EXPIRED_SCHEDULE_DELETED = "schedule_deleted"

SCHEDULE_INSTRUCTION = (
    "This is one of the person's scheduled tasks, started automatically at its "
    "time; the person is not watching and cannot answer questions now. Carry out "
    "the task above now with your tools, then reply with the result, even when "
    "nothing changed."
)


@dataclass(frozen=True)
class Recurrence:
    """When a schedule fires."""

    kind: str
    time_zone: str
    time_of_day: time | None = None
    weekdays: int | None = None
    interval_minutes: int | None = None
    anchor: datetime | None = None
    run_date: date | None = None


@dataclass(frozen=True)
class ScheduleDraft:
    """A schedule's fields as a create or an update would leave them; nothing saved.

    ``weekdays`` is the stored bitmask; ``next_run_at`` is ``None`` while paused.
    """

    name: str
    instruction: str
    recurrence: str
    time_of_day: time | None
    weekdays: int | None
    interval_minutes: int | None
    run_date: date | None
    time_zone: str
    enabled: bool
    auto_approve: tuple[str, ...]
    next_run_at: datetime | None


def normalize_grants(values: object) -> list[str]:
    """Known grants once each, in ``SCHEDULE_GRANTS`` order; anything else dropped."""
    given = set(values) if isinstance(values, list | tuple | set | frozenset) else set()
    return [grant for grant in SCHEDULE_GRANTS if grant in given]


def valid_time_zone(name: str) -> bool:
    """Whether ``name`` is an IANA time zone this host knows."""
    if not name or len(name) > MAX_TIME_ZONE_CHARS or name.startswith(("/", ".")):
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def day_mask(recurrence: Recurrence) -> int:
    if recurrence.kind == RECURRENCE_WEEKDAYS:
        return WEEKDAYS_MASK
    if recurrence.kind == RECURRENCE_WEEKLY:
        return (recurrence.weekdays or 0) & ALL_DAYS_MASK
    return ALL_DAYS_MASK


def local_to_utc(day: date, at: time, zone: ZoneInfo) -> datetime:
    """A local wall-clock time as UTC (``fold = 0``: gaps move forward, repeats fire once)."""
    return (
        datetime.combine(day, at.replace(tzinfo=None, fold=0)).replace(tzinfo=zone).astimezone(UTC)
    )


def next_occurrence(recurrence: Recurrence, after: datetime) -> datetime | None:
    """The first occurrence strictly after ``after`` (UTC); ``None`` once a one-time one passed."""
    if recurrence.kind == RECURRENCE_INTERVAL:
        return _next_interval(recurrence, after)
    if recurrence.kind == RECURRENCE_ONCE:
        if recurrence.run_date is None or recurrence.time_of_day is None:
            raise ValueError("a one-time schedule needs a date and a time of day")
        once = local_to_utc(
            recurrence.run_date, recurrence.time_of_day, ZoneInfo(recurrence.time_zone)
        )
        return once if once > after else None
    at = recurrence.time_of_day
    mask = day_mask(recurrence)
    if at is None or mask == 0:
        raise ValueError("a calendar schedule needs a time of day and at least one day")
    zone = ZoneInfo(recurrence.time_zone)
    # One day before the local date covers an occurrence a fold could place
    # earlier; eight more days always reach the next allowed weekday.
    start = after.astimezone(zone).date() - timedelta(days=1)
    for offset in range(10):
        day = start + timedelta(days=offset)
        if not mask & (1 << day.weekday()):
            continue
        candidate = local_to_utc(day, at, zone)
        if candidate > after:
            return candidate
    raise ValueError("no occurrence found")  # unreachable with a non-empty mask


def _next_interval(recurrence: Recurrence, after: datetime) -> datetime:
    minutes = recurrence.interval_minutes or 0
    if minutes < 1 or recurrence.anchor is None:
        raise ValueError("an interval schedule needs an interval and an anchor")
    step = timedelta(minutes=minutes)
    anchor = recurrence.anchor
    if after < anchor + step:
        return anchor + step
    return anchor + ((after - anchor) // step + 1) * step


def count_occurrences(recurrence: Recurrence, after: datetime, until: datetime) -> int:
    """How many occurrences fall in ``(after, until]`` (capped)."""
    if until <= after:
        return 0
    if recurrence.kind == RECURRENCE_INTERVAL and recurrence.anchor is not None:
        step = timedelta(minutes=recurrence.interval_minutes or 1)
        anchor = recurrence.anchor
        start = max(after, anchor)
        count = (until - anchor) // step - (start - anchor) // step
        return max(0, min(MISSED_COUNT_CAP, count))
    count = 0
    cursor = after
    while count < MISSED_COUNT_CAP:
        following = next_occurrence(recurrence, cursor)
        if following is None or following > until:
            break
        cursor = following
        count += 1
    return count


_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def describe_recurrence(
    kind: str,
    time_of_day: time | None,
    weekdays: int | None,
    interval_minutes: int | None,
    run_date: date | None = None,
) -> str:
    """The timetable in plain English, as the agent's schedule tool shows it."""
    at = time_of_day.strftime("%H:%M") if time_of_day is not None else "?"
    if kind == RECURRENCE_ONCE:
        on = run_date.isoformat() if run_date is not None else "?"
        return f"once, on {on} at {at}"
    if kind == RECURRENCE_DAILY:
        return f"every day at {at}"
    if kind == RECURRENCE_WEEKDAYS:
        return f"every weekday (Monday to Friday) at {at}"
    if kind == RECURRENCE_WEEKLY:
        days = [name for bit, name in enumerate(_DAY_NAMES) if (weekdays or 0) & (1 << bit)]
        return f"every week on {', '.join(days)} at {at}"
    minutes = interval_minutes or 0
    if minutes % 60 == 0:
        hours = minutes // 60
        return "every hour" if hours == 1 else f"every {hours} hours"
    return f"every {minutes} minutes"


def utc_offset_minutes(time_zone: str, at: datetime) -> int | None:
    """The zone's UTC offset at ``at``, in minutes (``None`` for an unknown zone)."""
    if not valid_time_zone(time_zone):
        return None
    offset = at.astimezone(ZoneInfo(time_zone)).utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else None


def local_iso(at: datetime, time_zone: str) -> str:
    """``at`` on the schedule's wall clock, ISO 8601 with its offset."""
    zone = ZoneInfo(time_zone) if valid_time_zone(time_zone) else UTC
    return at.astimezone(zone).isoformat(timespec="seconds")


def render_notification(
    *,
    name: str,
    instruction: str,
    scheduled_for: datetime,
    time_zone: str,
    manual: bool,
    merged_count: int,
    expired_approvals: int,
) -> str:
    """The provider-facing block: the task, then the trusted instruction."""
    head: dict[str, object] = {
        "name": name,
        "scheduled_for": local_iso(scheduled_for, time_zone),
        "time_zone": time_zone,
    }
    if manual:
        head["manual"] = True
    if merged_count:
        head["missed"] = merged_count
    if expired_approvals:
        head["expired_approvals"] = expired_approvals
    return (
        f"<scheduled_task{attributes(head)}>{xml_text(instruction)}</scheduled_task>\n"
        f"<instruction>{xml_text(SCHEDULE_INSTRUCTION)}</instruction>"
    )


def schedule_data(
    *,
    schedule_id: int,
    name: str,
    scheduled_for: datetime,
    time_zone: str,
    manual: bool,
    merged_count: int,
    expired_run_id: int | None,
    expired_approval_ids: list[int],
) -> dict[str, Any]:
    """The UI-only ``data.schedule`` object of the divider and the notices."""
    return {
        "schedule_id": schedule_id,
        "name": name,
        "scheduled_for": scheduled_for.astimezone(UTC).isoformat(),
        "time_zone": time_zone,
        "manual": manual,
        "merged_count": merged_count,
        "expired_run_id": expired_run_id,
        "expired_approval_ids": list(expired_approval_ids),
    }


def history_item(
    *,
    at: datetime,
    scheduled_for: datetime,
    manual: bool,
    merged_count: int,
    entry_id: int,
    conversation_id: int,
    run_id: int | None,
    error_code: str | None,
) -> dict[str, Any]:
    """One firing as ``agent_schedule.history`` keeps it."""
    return {
        "at": at.astimezone(UTC).isoformat(),
        "scheduled_for": scheduled_for.astimezone(UTC).isoformat(),
        "manual": manual,
        "merged_count": merged_count,
        "entry_id": entry_id,
        "conversation_id": conversation_id,
        "run_id": run_id,
        "error_code": error_code,
    }


def with_history(history: object, item: dict[str, Any]) -> list[dict[str, Any]]:
    """The newest firing first, then at most ``SCHEDULE_HISTORY_LIMIT - 1`` earlier ones."""
    earlier = (
        [entry for entry in history if isinstance(entry, dict)] if isinstance(history, list) else []
    )
    return [item, *earlier][:SCHEDULE_HISTORY_LIMIT]


def is_schedule_entry_data(data: object) -> bool:
    """Whether a ``pi.user`` entry's data marks a schedule's notification."""
    return isinstance(data, Mapping) and isinstance(data.get(SCHEDULE_DATA_KEY), Mapping)


def is_notification_entry_data(data: object) -> bool:
    """Whether a ``pi.user`` entry is a wake-up or schedule notification, not the person."""
    return isinstance(data, Mapping) and (
        isinstance(data.get(WAKEUP_DATA_KEY), Mapping)
        or isinstance(data.get(SCHEDULE_DATA_KEY), Mapping)
    )


# Entry data keys that mark a ``pi.user`` entry the person did not write.
NOTIFICATION_DATA_KEYS = (WAKEUP_DATA_KEY, SCHEDULE_DATA_KEY)


__all__ = [
    "ALL_DAYS_MASK",
    "AUTO_APPROVED_BY_SCHEDULE",
    "DEFAULT_INSTRUCTION_MAX_CHARS",
    "EXPIRED_NEWER_RUN",
    "EXPIRED_SCHEDULE_DELETED",
    "INSTRUCTION_HARD_MAX_CHARS",
    "MAX_INTERVAL_MINUTES",
    "MAX_NAME_CHARS",
    "MAX_SCHEDULES_PER_ACCOUNT",
    "MAX_TIME_ZONE_CHARS",
    "MIN_INSTRUCTION_MAX_CHARS",
    "MIN_INTERVAL_MINUTES",
    "NOTICE_SCHEDULE_FAILED",
    "NOTIFICATION_DATA_KEYS",
    "RECURRENCES",
    "RECURRENCE_DAILY",
    "RECURRENCE_INTERVAL",
    "RECURRENCE_ONCE",
    "RECURRENCE_WEEKDAYS",
    "RECURRENCE_WEEKLY",
    "RUN_ORIGIN_SCHEDULE",
    "SCHEDULE_DATA_KEY",
    "SCHEDULE_GRANTS",
    "SCHEDULE_HISTORY_LIMIT",
    "SCHEDULE_INSTRUCTION",
    "WEEKDAYS_MASK",
    "Recurrence",
    "ScheduleDraft",
    "count_occurrences",
    "day_mask",
    "describe_recurrence",
    "history_item",
    "is_notification_entry_data",
    "is_schedule_entry_data",
    "local_iso",
    "local_to_utc",
    "next_occurrence",
    "normalize_grants",
    "render_notification",
    "schedule_data",
    "utc_offset_minutes",
    "valid_time_zone",
    "with_history",
]
