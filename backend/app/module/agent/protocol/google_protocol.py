"""Consumer-owned port for the agent's Gmail, Google Calendar, and Contacts tools.

The connector slice implements it (wired in ``dependencies.py``). Every method
opens its own short owner-scoped transaction and talks to Google only after it
closes, so the tool layer never holds a session across a call to Google. It
acts only on the account's own linked Google account.
"""

from collections.abc import Sequence
from typing import Protocol

from app.module.connector.schema.google_agent_schema import (
    CalendarDeleteView,
    CalendarEventView,
    CalendarListView,
    ContactDeleteView,
    ContactListView,
    ContactSearchView,
    ContactView,
    GmailDraftPreview,
    GmailDraftView,
    GmailInlineImage,
    GmailLabelsView,
    GmailMessageSummary,
    GmailMessageView,
    GmailSearchView,
    GmailSendView,
    GoogleAvailability,
)


class GoogleAgentToolsProtocol(Protocol):
    async def availability(self) -> GoogleAvailability: ...

    async def gmail_search(
        self, *, query: str, max_results: int, page_token: str | None
    ) -> GmailSearchView: ...

    async def gmail_read(self, message_id: str) -> GmailMessageView: ...

    async def gmail_message_summary(self, message_id: str) -> GmailMessageSummary: ...

    async def gmail_draft_preview(self, draft_id: str) -> GmailDraftPreview: ...

    async def gmail_draft(
        self,
        *,
        to: Sequence[str] | None,
        subject: str | None,
        body: str,
        html: bool,
        cc: Sequence[str] | None,
        reply_to_message_id: str | None,
        draft_id: str | None,
        inline_images: Sequence[GmailInlineImage] = (),
    ) -> GmailDraftView: ...

    async def gmail_send(
        self,
        *,
        to: Sequence[str] | None,
        subject: str | None,
        body: str | None,
        html: bool,
        cc: Sequence[str] | None,
        reply_to_message_id: str | None,
        forward_message_id: str | None,
        draft_id: str | None,
        inline_images: Sequence[GmailInlineImage] = (),
    ) -> GmailSendView: ...

    async def gmail_modify(
        self,
        message_id: str,
        *,
        add_labels: Sequence[str],
        remove_labels: Sequence[str],
    ) -> GmailLabelsView: ...

    async def gmail_trash(self, message_id: str) -> GmailLabelsView: ...

    async def calendar_list(
        self,
        *,
        calendar_id: str,
        time_min: str | None,
        time_max: str | None,
        query: str | None,
        max_results: int,
        page_token: str | None,
    ) -> CalendarListView: ...

    async def calendar_get(self, *, calendar_id: str, event_id: str) -> CalendarEventView: ...

    async def calendar_create(
        self,
        *,
        calendar_id: str,
        summary: str,
        start: str,
        end: str,
        description: str | None,
        location: str | None,
        attendees: Sequence[str] | None,
        time_zone: str | None,
    ) -> CalendarEventView: ...

    async def calendar_update(
        self,
        *,
        calendar_id: str,
        event_id: str,
        summary: str | None,
        start: str | None,
        end: str | None,
        description: str | None,
        location: str | None,
        attendees: Sequence[str] | None,
        time_zone: str | None,
    ) -> CalendarEventView: ...

    async def calendar_delete(self, *, calendar_id: str, event_id: str) -> CalendarDeleteView: ...

    async def contacts_search(self, *, query: str, max_results: int) -> ContactSearchView: ...

    async def contacts_list(
        self, *, max_results: int, page_token: str | None
    ) -> ContactListView: ...

    async def contacts_read(self, resource_name: str) -> ContactView: ...

    async def contacts_create(
        self,
        *,
        given_name: str | None,
        family_name: str | None,
        emails: Sequence[str] | None,
        phones: Sequence[str] | None,
        organization: str | None,
        notes: str | None,
    ) -> ContactView: ...

    async def contacts_update(
        self,
        resource_name: str,
        *,
        given_name: str | None,
        family_name: str | None,
        emails: Sequence[str] | None,
        phones: Sequence[str] | None,
        organization: str | None,
        notes: str | None,
    ) -> ContactView: ...

    async def contacts_delete(self, resource_name: str) -> ContactDeleteView: ...


__all__ = ["GoogleAgentToolsProtocol"]
