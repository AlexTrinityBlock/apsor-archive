"""Trusted current-time metadata for provider turns.

The frozen system prompt cannot carry a clock: it is created once per
conversation. Instead the user entry stores one small ``<current_time>`` block
that is appended after the message text when the message is created. The server
supplies authoritative UTC; the browser supplies its IANA timezone (or a fixed
offset as a fallback). Historical blocks are immutable, so retries never rewrite
the provider prefix.

The block is strict XML with one child per fact (``<utc>``, ``<timezone>`` with
``utc_offset`` and ``source`` attributes, ``<local>``, ``<part_of_day>``). It is
rendered once when the user entry is written, so entries stored before this
shape keep their original bytes on replay.
"""

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.module.agent.domain.xml_domain import attributes, xml_text


def _offset_label(offset: timedelta) -> str:
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def _resolve_timezone(
    client_timezone: str | None,
    client_utc_offset_minutes: int | None,
    server_timezone: str,
) -> tuple[tzinfo, str, str]:
    """Return (timezone, label, source), preferring the browser zone."""
    if client_timezone:
        try:
            return ZoneInfo(client_timezone), client_timezone, "browser"
        except (ZoneInfoNotFoundError, ValueError):
            pass
    if client_utc_offset_minutes is not None:
        offset = timedelta(minutes=client_utc_offset_minutes)
        label = _offset_label(offset)
        return timezone(offset), label, "browser-offset"
    try:
        return ZoneInfo(server_timezone), server_timezone, "server"
    except (ZoneInfoNotFoundError, ValueError):
        return UTC, "UTC", "server"


def resolve_timezone(
    client_timezone: str | None,
    client_utc_offset_minutes: int | None,
    server_timezone: str,
) -> tzinfo:
    """Return the person's timezone: browser zone, browser offset, then server."""
    return _resolve_timezone(client_timezone, client_utc_offset_minutes, server_timezone)[0]


def part_of_day(hour: int) -> str:
    """Name the local part of day so greetings never guess it from a persona."""
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


def current_time_block(
    *,
    now: datetime,
    client_timezone: str | None,
    client_utc_offset_minutes: int | None,
    server_timezone: str,
) -> str:
    """Render one trusted clock block for the provider."""
    resolved, label, source = _resolve_timezone(
        client_timezone,
        client_utc_offset_minutes,
        server_timezone,
    )
    utc_now = now.astimezone(UTC)
    local_now = utc_now.astimezone(resolved)
    offset = local_now.utcoffset() or timedelta(0)
    timezone_attrs = attributes({"utc_offset": _offset_label(offset), "source": source})
    return "\n".join(
        [
            "<current_time>",
            f"<utc>{utc_now.isoformat(timespec='seconds').replace('+00:00', 'Z')}</utc>",
            f"<timezone{timezone_attrs}>{xml_text(label)}</timezone>",
            f"<local>{local_now.isoformat(timespec='seconds')}</local>",
            f"<part_of_day>{part_of_day(local_now.hour)}</part_of_day>",
            "</current_time>",
        ]
    )
