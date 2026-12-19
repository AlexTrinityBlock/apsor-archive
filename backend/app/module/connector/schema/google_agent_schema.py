"""What the Google connector hands the agent's Gmail and Calendar tools.

These are plain values: everything in them that came from a mailbox or a
calendar is untrusted third-party content, and the agent's tool layer wraps
it as such.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

ConnectionState = Literal["not_configured", "not_connected", "active", "reconnect"]


class GoogleAvailability(BaseModel):
    """Whether the account can use the Google tools now, and with which scopes."""

    model_config = ConfigDict(frozen=True)

    state: ConnectionState
    scopes: tuple[str, ...] = ()
    gmail: bool = False
    calendar: bool = False


class GmailAttachmentView(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    mime_type: str
    size: int


class GmailMessageSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    thread_id: str
    sender: str
    to: str
    cc: str = ""
    subject: str
    date: str
    snippet: str
    labels: tuple[str, ...] = ()


class GmailSearchView(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    messages: tuple[GmailMessageSummary, ...]
    next_page_token: str | None = None
    result_size_estimate: int | None = None


class GmailMessageView(BaseModel):
    model_config = ConfigDict(frozen=True)

    summary: GmailMessageSummary
    reply_to: str = ""
    body: str
    body_format: str
    body_truncated: bool
    attachments: tuple[GmailAttachmentView, ...] = ()


class GmailDraftView(BaseModel):
    model_config = ConfigDict(frozen=True)

    draft_id: str
    message_id: str
    thread_id: str
    updated: bool
    to: tuple[str, ...] = ()
    subject: str = ""


class GmailSendView(BaseModel):
    model_config = ConfigDict(frozen=True)

    message_id: str
    thread_id: str
    mode: Literal["new", "reply", "forward", "draft"]
    to: tuple[str, ...] = ()
    subject: str = ""
    attachments_not_forwarded: int = 0


class GmailLabelsView(BaseModel):
    model_config = ConfigDict(frozen=True)

    message_id: str
    labels: tuple[str, ...]
    trashed: bool = False


class GmailDraftPreview(BaseModel):
    """A stored draft as the approval card shows it before it is sent."""

    model_config = ConfigDict(frozen=True)

    draft_id: str
    to: str
    cc: str
    subject: str
    body: str


class CalendarAttendeeView(BaseModel):
    model_config = ConfigDict(frozen=True)

    email: str
    response: str = ""


class CalendarEventView(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    summary: str
    start: str
    end: str
    all_day: bool
    location: str = ""
    description: str = ""
    description_truncated: bool = False
    status: str = ""
    html_link: str = ""
    organizer: str = ""
    attendees: tuple[CalendarAttendeeView, ...] = ()


class CalendarListView(BaseModel):
    model_config = ConfigDict(frozen=True)

    calendar_id: str
    time_zone: str = ""
    events: tuple[CalendarEventView, ...]
    next_page_token: str | None = None


class CalendarDeleteView(BaseModel):
    model_config = ConfigDict(frozen=True)

    calendar_id: str
    event_id: str


__all__ = [
    "CalendarAttendeeView",
    "CalendarDeleteView",
    "CalendarEventView",
    "CalendarListView",
    "ConnectionState",
    "GmailAttachmentView",
    "GmailDraftPreview",
    "GmailDraftView",
    "GmailLabelsView",
    "GmailMessageSummary",
    "GmailMessageView",
    "GmailSearchView",
    "GmailSendView",
    "GoogleAvailability",
]
