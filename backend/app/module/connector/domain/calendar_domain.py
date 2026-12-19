"""Pure Google Calendar rules: event times and event bodies.

A time is either a date (``2026-12-24``, an all-day event) or an ISO 8601
date-time. A date-time without a UTC offset needs a time zone, so an event
never lands at an hour the person did not mean.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DESCRIPTION_MAX_CHARS = 4_000
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class EventInputError(ValueError):
    """A time, time zone, or attendee the event cannot carry."""


def valid_time_zone(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    name = value.strip()
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise EventInputError(f"{name!r} is not an IANA time zone such as Asia/Taipei.") from exc
    return name


def event_time(value: str, time_zone: str | None) -> dict[str, str]:
    """The Calendar API's ``start`` / ``end`` object for one time."""
    text = value.strip()
    if _DATE.match(text):
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise EventInputError(f"{text!r} is not a valid date.") from exc
        return {"date": text}
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EventInputError(
            f"{text!r} is not a date (YYYY-MM-DD) or an ISO 8601 date-time."
        ) from exc
    zone = valid_time_zone(time_zone)
    if moment.tzinfo is None and zone is None:
        raise EventInputError(
            f"{text!r} has no UTC offset: add one (such as +08:00) or pass time_zone."
        )
    result = {"dateTime": moment.isoformat()}
    if zone is not None:
        result["timeZone"] = zone
    return result


def query_time(value: str) -> str:
    """An RFC 3339 bound for an events query (a date is its midnight UTC)."""
    text = value.strip()
    if _DATE.match(text):
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise EventInputError(f"{text!r} is not a valid date.") from exc
        return f"{text}T00:00:00Z"
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EventInputError(f"{text!r} is not a date or an ISO 8601 date-time.") from exc
    if moment.tzinfo is None:
        raise EventInputError(f"{text!r} needs a UTC offset (such as +08:00 or Z).")
    return moment.isoformat()


def event_fields(
    *,
    summary: str | None = None,
    start: str | None = None,
    end: str | None = None,
    description: str | None = None,
    location: str | None = None,
    attendees: Sequence[str] | None = None,
    time_zone: str | None = None,
) -> dict[str, Any]:
    """The Calendar API event body for the fields given (a patch when partial)."""
    body: dict[str, Any] = {}
    if summary is not None:
        body["summary"] = summary
    if start is not None:
        body["start"] = event_time(start, time_zone)
    if end is not None:
        body["end"] = event_time(end, time_zone)
    if "start" in body and "end" in body and ("date" in body["start"]) != ("date" in body["end"]):
        raise EventInputError("start and end must both be dates or both be date-times.")
    if description is not None:
        body["description"] = description
    if location is not None:
        body["location"] = location
    if attendees is not None:
        body["attendees"] = [{"email": email} for email in attendees]
    return body


def _when(value: Mapping[str, Any] | None) -> tuple[str, bool]:
    if not value:
        return "", False
    if value.get("date"):
        return str(value["date"]), True
    return str(value.get("dateTime", "")), False


def event_view(event: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of an event the agent sees (description cut to a bound)."""
    start, all_day = _when(event.get("start"))
    end, _ = _when(event.get("end"))
    description = str(event.get("description") or "")
    attendees = [
        {
            "email": str(item.get("email", "")),
            "response": str(item.get("responseStatus", "")),
        }
        for item in event.get("attendees") or []
        if isinstance(item, Mapping)
    ]
    organizer = event.get("organizer") or {}
    return {
        "id": str(event.get("id", "")),
        "summary": str(event.get("summary") or ""),
        "start": start,
        "end": end,
        "all_day": all_day,
        "location": str(event.get("location") or ""),
        "description": description[:DESCRIPTION_MAX_CHARS],
        "description_truncated": len(description) > DESCRIPTION_MAX_CHARS,
        "status": str(event.get("status") or ""),
        "html_link": str(event.get("htmlLink") or ""),
        "organizer": str(organizer.get("email", "")) if isinstance(organizer, Mapping) else "",
        "attendees": attendees,
    }


__all__ = [
    "EventInputError",
    "event_fields",
    "event_time",
    "event_view",
    "query_time",
    "valid_time_zone",
]
