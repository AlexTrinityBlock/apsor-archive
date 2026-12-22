"""Validated arguments of the Gmail, Calendar, and Contacts tools (archive-tools-v47, v49).

Ids are the opaque ids an earlier Gmail, Calendar, or Contacts result showed; they are
checked against a conservative character set before they reach the API. An
empty string means "not given", which keeps the model-facing schemas small.
"""

import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

GMAIL_SEARCH_MAX_RESULTS = 25
CALENDAR_LIST_MAX_RESULTS = 50
MAIL_BODY_MAX_CHARS = 50_000
MAX_RECIPIENTS = 50
MAX_LABEL_CHANGES = 20
CONTACTS_SEARCH_MAX_RESULTS = 30
CONTACTS_LIST_MAX_RESULTS = 100
MAX_CONTACT_VALUES = 10

_GMAIL_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_EVENT_ID = re.compile(r"^[A-Za-z0-9_@.\-]{1,1024}$")
_CALENDAR_ID = re.compile(r"^[A-Za-z0-9_@.#+\-]{1,256}$")
_PAGE_TOKEN = re.compile(r"^[A-Za-z0-9_=.\-]{1,512}$")
# A contact's People API resource name, such as people/c1234567890.
_CONTACT_NAME = re.compile(r"^people/c[A-Za-z0-9_-]{1,256}$")
_EMAIL = re.compile(r"^[^@\s<>]+@[^@\s<>]+$")


def _checked(value: str, pattern: re.Pattern[str], what: str, *, optional: bool) -> str:
    if not value and optional:
        return ""
    if not pattern.fullmatch(value):
        raise ValueError(f"{what} must be an id exactly as an earlier result showed it.")
    return value


def _addresses(values: list[str]) -> list[str]:
    for address in values:
        if not address or len(address) > 320 or "\n" in address or "\r" in address:
            raise ValueError("Each address must be one line of 1 to 320 characters.")
    return values


class _GoogleArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GmailSearchArgs(_GoogleArgs):
    query: str = Field(
        default="",
        max_length=500,
        description=(
            "Gmail search syntax (from:, subject:, is:unread, has:attachment, "
            "after:2026/12/01, label:); empty lists the newest mail."
        ),
    )
    max_results: int = Field(
        default=10, ge=1, le=GMAIL_SEARCH_MAX_RESULTS, description="Messages per page."
    )
    page_token: str = Field(default="", max_length=512, description="The next page's token.")

    @field_validator("page_token")
    @classmethod
    def _token(cls, value: str) -> str:
        return _checked(value, _PAGE_TOKEN, "page_token", optional=True)


class GmailReadArgs(_GoogleArgs):
    message_id: str = Field(description="The message id from an earlier result.")

    @field_validator("message_id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _checked(value, _GMAIL_ID, "message_id", optional=False)


class _ComposeArgs(_GoogleArgs):
    to: list[str] = Field(
        default_factory=list,
        max_length=MAX_RECIPIENTS,
        description="Recipients; a reply defaults to the original sender.",
    )
    cc: list[str] = Field(
        default_factory=list, max_length=MAX_RECIPIENTS, description="Copy recipients."
    )
    subject: str = Field(
        default="",
        max_length=500,
        description="A reply or forward defaults to the original's with Re: or Fwd:.",
    )
    body: str = Field(
        default="",
        max_length=MAIL_BODY_MAX_CHARS,
        description=(
            "Plain text or HTML. In HTML an img src may embed archive:file/ID (that "
            "library image), archive:avatar (your portrait), or archive:user-avatar (the "
            "person's profile picture; without one, their name appears instead)."
        ),
    )
    html: bool = Field(default=False, description="body is HTML; a plain-text copy is added.")
    reply_to_message_id: str = Field(default="", description="Reply in this message's thread.")

    @field_validator("to", "cc")
    @classmethod
    def _recipients(cls, value: list[str]) -> list[str]:
        return _addresses(value)

    @field_validator("reply_to_message_id")
    @classmethod
    def _reply_id(cls, value: str) -> str:
        return _checked(value, _GMAIL_ID, "reply_to_message_id", optional=True)


class GmailDraftArgs(_ComposeArgs):
    draft_id: str = Field(default="", description="Replace this draft's content.")

    @field_validator("draft_id")
    @classmethod
    def _draft_id(cls, value: str) -> str:
        return _checked(value, _GMAIL_ID, "draft_id", optional=True)

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if not self.body:
            raise ValueError("body is required.")
        if not self.to and not self.reply_to_message_id:
            raise ValueError("to is required unless reply_to_message_id is given.")
        return self


class GmailSendArgs(_ComposeArgs):
    forward_message_id: str = Field(default="", description="Forward it; body is the note.")
    draft_id: str = Field(default="", description="Send this saved draft as is, alone.")

    @field_validator("forward_message_id", "draft_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        return _checked(value, _GMAIL_ID, "The id", optional=True)

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.draft_id:
            given = (
                self.to,
                self.cc,
                self.subject,
                self.body,
                self.html,
                self.reply_to_message_id,
                self.forward_message_id,
            )
            if any(given):
                raise ValueError(
                    "draft_id sends the draft as saved: give no other field "
                    "(change the draft with gmail_draft first)."
                )
            return self
        if self.reply_to_message_id and self.forward_message_id:
            raise ValueError("Give reply_to_message_id or forward_message_id, not both.")
        if self.html and self.forward_message_id:
            raise ValueError("A forward's note is plain text: leave html false.")
        if not self.body:
            raise ValueError("body is required unless draft_id is given.")
        if not self.to and not self.reply_to_message_id:
            raise ValueError("to is required unless replying.")
        if not self.subject and not (self.reply_to_message_id or self.forward_message_id):
            raise ValueError("subject is required for a new message.")
        return self


class GmailModifyArgs(_GoogleArgs):
    message_id: str = Field(description="The message id from an earlier result.")
    add_labels: list[str] = Field(
        default_factory=list, max_length=MAX_LABEL_CHANGES, description="Label names to add."
    )
    remove_labels: list[str] = Field(
        default_factory=list, max_length=MAX_LABEL_CHANGES, description="Label names to remove."
    )

    @field_validator("message_id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _checked(value, _GMAIL_ID, "message_id", optional=False)

    @model_validator(mode="after")
    def _some_change(self) -> Self:
        if not self.add_labels and not self.remove_labels:
            raise ValueError("Give add_labels or remove_labels.")
        for label in [*self.add_labels, *self.remove_labels]:
            if not label or len(label) > 225:
                raise ValueError("Each label must be 1 to 225 characters.")
        return self


class GmailTrashArgs(_GoogleArgs):
    message_id: str = Field(description="The message id from an earlier result.")

    @field_validator("message_id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _checked(value, _GMAIL_ID, "message_id", optional=False)


class _CalendarArgs(_GoogleArgs):
    calendar_id: str = Field(default="primary", description="Default: the main calendar.")

    @field_validator("calendar_id")
    @classmethod
    def _calendar(cls, value: str) -> str:
        return _checked(value or "primary", _CALENDAR_ID, "calendar_id", optional=False)


class CalendarListEventsArgs(_CalendarArgs):
    time_min: str = Field(
        default="",
        max_length=64,
        description="Window start: a date or ISO 8601 date-time with offset; default now.",
    )
    time_max: str = Field(default="", max_length=64, description="Window end, the same way.")
    query: str = Field(default="", max_length=300, description="Free-text filter.")
    max_results: int = Field(
        default=20, ge=1, le=CALENDAR_LIST_MAX_RESULTS, description="Events per page."
    )
    page_token: str = Field(default="", max_length=512, description="The next page's token.")

    @field_validator("page_token")
    @classmethod
    def _token(cls, value: str) -> str:
        return _checked(value, _PAGE_TOKEN, "page_token", optional=True)


class _EventFieldArgs(_CalendarArgs):
    summary: str = Field(default="", max_length=1_000, description="The title.")
    start: str = Field(
        default="", max_length=64, description="A date (all day) or an ISO 8601 date-time."
    )
    end: str = Field(default="", max_length=64, description="Same form as start.")
    description: str = Field(default="", max_length=8_000, description="Event notes.")
    location: str = Field(default="", max_length=1_000, description="Where it happens.")
    attendees: list[str] = Field(
        default_factory=list,
        max_length=MAX_RECIPIENTS,
        description="Guest emails; Google emails them.",
    )
    time_zone: str = Field(default="", max_length=64, description="IANA name, e.g. Asia/Taipei.")

    @field_validator("attendees")
    @classmethod
    def _guests(cls, value: list[str]) -> list[str]:
        return _addresses(value)


class CalendarCreateEventArgs(_EventFieldArgs):
    @model_validator(mode="after")
    def _complete(self) -> Self:
        if not self.summary or not self.start or not self.end:
            raise ValueError("summary, start, and end are required.")
        return self


class CalendarUpdateEventArgs(_EventFieldArgs):
    event_id: str = Field(description="The event id from an earlier listing.")

    @field_validator("event_id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _checked(value, _EVENT_ID, "event_id", optional=False)

    @model_validator(mode="after")
    def _some_change(self) -> Self:
        fields = (
            self.summary,
            self.start,
            self.end,
            self.description,
            self.location,
            self.attendees,
        )
        if not any(fields):
            raise ValueError("Give at least one field to change.")
        return self


class CalendarDeleteEventArgs(_CalendarArgs):
    event_id: str = Field(description="The event id from an earlier listing.")

    @field_validator("event_id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _checked(value, _EVENT_ID, "event_id", optional=False)


class ContactsSearchArgs(_GoogleArgs):
    query: str = Field(
        min_length=1,
        max_length=200,
        description="A name, email, phone number, or organization, or the start of one.",
    )
    max_results: int = Field(
        default=10, ge=1, le=CONTACTS_SEARCH_MAX_RESULTS, description="Contacts to return."
    )


class ContactsListArgs(_GoogleArgs):
    max_results: int = Field(
        default=50, ge=1, le=CONTACTS_LIST_MAX_RESULTS, description="Contacts per page."
    )
    page_token: str = Field(default="", max_length=512, description="The next page's token.")

    @field_validator("page_token")
    @classmethod
    def _token(cls, value: str) -> str:
        return _checked(value, _PAGE_TOKEN, "page_token", optional=True)


class _ContactArgs(_GoogleArgs):
    resource_name: str = Field(description="The resource_name from an earlier result.")

    @field_validator("resource_name")
    @classmethod
    def _resource(cls, value: str) -> str:
        return _checked(value, _CONTACT_NAME, "resource_name", optional=False)


class ContactsReadArgs(_ContactArgs):
    pass


class ContactsDeleteArgs(_ContactArgs):
    pass


class _ContactFieldArgs(_GoogleArgs):
    given_name: str = Field(default="", max_length=200, description="First name.")
    family_name: str = Field(default="", max_length=200, description="Last name.")
    emails: list[str] = Field(
        default_factory=list,
        max_length=MAX_CONTACT_VALUES,
        description="Email addresses; an update replaces the whole list.",
    )
    phones: list[str] = Field(
        default_factory=list,
        max_length=MAX_CONTACT_VALUES,
        description="Phone numbers; an update replaces the whole list.",
    )
    organization: str = Field(default="", max_length=300, description="Company or organization.")
    notes: str = Field(default="", max_length=4_000, description="Free-text notes.")

    @field_validator("emails")
    @classmethod
    def _emails(cls, value: list[str]) -> list[str]:
        for address in _addresses(value):
            if not _EMAIL.fullmatch(address):
                raise ValueError("Each email must be a plain address such as ann@example.com.")
        return value

    @field_validator("phones")
    @classmethod
    def _phones(cls, value: list[str]) -> list[str]:
        for phone in value:
            if not phone or len(phone) > 64 or "\n" in phone or "\r" in phone:
                raise ValueError("Each phone number must be one line of 1 to 64 characters.")
        return value

    def changed(self) -> bool:
        return any(
            (
                self.given_name,
                self.family_name,
                self.emails,
                self.phones,
                self.organization,
                self.notes,
            )
        )


class ContactsCreateArgs(_ContactFieldArgs):
    @model_validator(mode="after")
    def _complete(self) -> Self:
        if not (
            self.given_name or self.family_name or self.organization or self.emails or self.phones
        ):
            raise ValueError("Give a name, an organization, an email, or a phone number.")
        return self


class ContactsUpdateArgs(_ContactFieldArgs, _ContactArgs):
    @model_validator(mode="after")
    def _some_change(self) -> Self:
        if not self.changed():
            raise ValueError("Give at least one field to change.")
        return self


__all__ = [
    "CALENDAR_LIST_MAX_RESULTS",
    "CONTACTS_LIST_MAX_RESULTS",
    "CONTACTS_SEARCH_MAX_RESULTS",
    "GMAIL_SEARCH_MAX_RESULTS",
    "CalendarCreateEventArgs",
    "CalendarDeleteEventArgs",
    "CalendarListEventsArgs",
    "CalendarUpdateEventArgs",
    "ContactsCreateArgs",
    "ContactsDeleteArgs",
    "ContactsListArgs",
    "ContactsReadArgs",
    "ContactsSearchArgs",
    "ContactsUpdateArgs",
    "GmailDraftArgs",
    "GmailModifyArgs",
    "GmailReadArgs",
    "GmailSearchArgs",
    "GmailSendArgs",
    "GmailTrashArgs",
]
