"""The agent's view of one account's own Google account (Gmail, Calendar, Contacts).

Built per account by ``connector/dependencies.build_google_agent_service`` and
reached by the agent only through ``agent/protocol/google_protocol.py``. Each
call reads the connection and the client in a short owner-scoped transaction,
then talks to Google with no session open. When Google refuses the refresh
token, the connection is marked ``error`` (``google_token_revoked``) so the
tools are withheld until the person reconnects. This service never decides
approval: the agent's tool registry does, before a call gets here.
"""

import html
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from app.module.connector.domain.calendar_domain import (
    EventInputError,
    event_fields,
    event_view,
    query_time,
)
from app.module.connector.domain.contacts_domain import (
    ContactFields,
    person_body,
    person_view,
)
from app.module.connector.domain.gmail_domain import (
    SNIPPET_MAX_CHARS,
    MessageInputError,
    addr_specs,
    build_raw_message,
    forward_body,
    header_map,
    message_body,
    prefixed_subject,
    recipients,
    reply_recipients,
    resolve_labels,
    thread_references,
)
from app.module.connector.domain.google_domain import (
    CONNECTION_ACTIVE,
    PROVIDER_GOOGLE,
    SCOPE_CALENDAR,
    SCOPE_CONTACTS,
    SCOPE_GMAIL,
    GoogleCredentials,
    has_scope,
)
from app.module.connector.exception.domain_error import (
    GoogleInvalidRequestError,
    GoogleNotConfiguredError,
    GoogleNotConnectedError,
    GoogleReconnectNeededError,
    GoogleScopeMissingError,
    GoogleTokenRevokedError,
)
from app.module.connector.protocol.connector_protocol import (
    ConnectorScopeProtocol,
    GoogleWorkspaceProtocol,
    SecretBoxProtocol,
)
from app.module.connector.schema.google_agent_schema import (
    CalendarAttendeeView,
    CalendarDeleteView,
    CalendarEventView,
    CalendarListView,
    ContactDeleteView,
    ContactListView,
    ContactSearchView,
    ContactValueView,
    ContactView,
    GmailAttachmentView,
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
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

# An error code, not a credential.
TOKEN_REVOKED_CODE = "google_token_revoked"  # nosec B105
PREVIEW_BODY_CHARS = 4_000


def _summary(message: Mapping[str, Any]) -> GmailMessageSummary:
    headers = header_map(message.get("payload"))
    snippet = html.unescape(str(message.get("snippet") or ""))[:SNIPPET_MAX_CHARS]
    return GmailMessageSummary(
        id=str(message.get("id", "")),
        thread_id=str(message.get("threadId", "")),
        sender=headers.get("from", ""),
        to=headers.get("to", ""),
        cc=headers.get("cc", ""),
        subject=headers.get("subject", ""),
        date=headers.get("date", ""),
        snippet=snippet,
        labels=tuple(str(label) for label in message.get("labelIds") or []),
    )


def _event(event: Mapping[str, Any]) -> CalendarEventView:
    view = event_view(event)
    return CalendarEventView(
        id=view["id"],
        summary=view["summary"],
        start=view["start"],
        end=view["end"],
        all_day=view["all_day"],
        location=view["location"],
        description=view["description"],
        description_truncated=view["description_truncated"],
        status=view["status"],
        html_link=view["html_link"],
        organizer=view["organizer"],
        attendees=tuple(CalendarAttendeeView(**item) for item in view["attendees"]),
    )


def _contact(person: Mapping[str, Any]) -> ContactView:
    view = person_view(person)
    return ContactView(
        resource_name=view["resource_name"],
        display_name=view["display_name"],
        given_name=view["given_name"],
        family_name=view["family_name"],
        emails=tuple(ContactValueView(**item) for item in view["emails"]),
        phones=tuple(ContactValueView(**item) for item in view["phones"]),
        organization=view["organization"],
        job_title=view["job_title"],
        notes=view["notes"],
        notes_truncated=view["notes_truncated"],
    )


class GoogleAgentService:
    def __init__(
        self,
        *,
        user_id: int,
        role: str,
        scope: ConnectorScopeProtocol,
        secrets: SecretBoxProtocol,
        workspace: GoogleWorkspaceProtocol,
    ) -> None:
        self.user_id = user_id
        self.role = role
        self.scope = scope
        self.secrets = secrets
        self.workspace = workspace

    async def availability(self) -> GoogleAvailability:
        async with self.scope.user(self.user_id, self.role) as repository:
            client = await repository.get_client(PROVIDER_GOOGLE)
            connection = await repository.get_connection(self.user_id, PROVIDER_GOOGLE)
        if client is None or not client.enabled:
            return GoogleAvailability(state="not_configured")
        if connection is None:
            return GoogleAvailability(state="not_connected")
        if connection.status != CONNECTION_ACTIVE or not connection.refresh_token_encrypted:
            return GoogleAvailability(state="reconnect", scopes=connection.scopes)
        return GoogleAvailability(
            state="active",
            scopes=connection.scopes,
            gmail=has_scope(connection.scopes, SCOPE_GMAIL),
            calendar=has_scope(connection.scopes, SCOPE_CALENDAR),
            contacts=has_scope(connection.scopes, SCOPE_CONTACTS),
        )

    async def _credentials(self, scope: str) -> GoogleCredentials:
        async with self.scope.user(self.user_id, self.role) as repository:
            client = await repository.get_client(PROVIDER_GOOGLE)
            connection = await repository.get_connection(self.user_id, PROVIDER_GOOGLE)
        if client is None or not client.enabled:
            raise GoogleNotConfiguredError()
        if connection is None:
            raise GoogleNotConnectedError()
        if connection.status != CONNECTION_ACTIVE or not connection.refresh_token_encrypted:
            raise GoogleReconnectNeededError()
        if not has_scope(connection.scopes, scope):
            raise GoogleScopeMissingError()
        try:
            refresh_token = self.secrets.decrypt(connection.refresh_token_encrypted)
            client_secret = self.secrets.decrypt(client.client_secret_encrypted)
        except Exception:
            logger.warning("a stored google credential could not be decrypted")
            raise GoogleReconnectNeededError() from None
        return GoogleCredentials(
            refresh_token=refresh_token,
            client_id=client.client_id,
            client_secret=client_secret,
            scopes=connection.scopes,
        )

    async def _call[T](self, scope: str, call: Callable[[GoogleCredentials], Awaitable[T]]) -> T:
        credentials = await self._credentials(scope)
        try:
            return await call(credentials)
        except GoogleTokenRevokedError:
            async with self.scope.user(self.user_id, self.role) as repository:
                await repository.mark_connection_error(
                    self.user_id, PROVIDER_GOOGLE, code=TOKEN_REVOKED_CODE, now=utcnow()
                )
            raise

    # -- Gmail -----------------------------------------------------------------

    async def gmail_search(
        self, *, query: str, max_results: int, page_token: str | None
    ) -> GmailSearchView:
        response = await self._call(
            SCOPE_GMAIL,
            lambda credentials: self.workspace.gmail_search(
                credentials, query=query, max_results=max_results, page_token=page_token
            ),
        )
        estimate = response.get("resultSizeEstimate")
        return GmailSearchView(
            query=query,
            messages=tuple(_summary(item) for item in response.get("messages") or []),
            next_page_token=response.get("nextPageToken") or None,
            result_size_estimate=int(estimate) if isinstance(estimate, int) else None,
        )

    async def gmail_read(self, message_id: str) -> GmailMessageView:
        message = await self._call(
            SCOPE_GMAIL,
            lambda credentials: self.workspace.gmail_get(credentials, message_id, full=True),
        )
        body = message_body(message.get("payload"))
        headers = header_map(message.get("payload"))
        return GmailMessageView(
            summary=_summary(message),
            reply_to=headers.get("reply-to", ""),
            body=body.text,
            body_format=body.source_format,
            body_truncated=body.truncated,
            attachments=tuple(
                GmailAttachmentView(name=item.name, mime_type=item.mime_type, size=item.size)
                for item in body.attachments
            ),
        )

    async def gmail_message_summary(self, message_id: str) -> GmailMessageSummary:
        message = await self._call(
            SCOPE_GMAIL,
            lambda credentials: self.workspace.gmail_get(credentials, message_id, full=False),
        )
        return _summary(message)

    async def gmail_draft_preview(self, draft_id: str) -> GmailDraftPreview:
        draft = await self._call(
            SCOPE_GMAIL,
            lambda credentials: self.workspace.gmail_get_draft(credentials, draft_id),
        )
        message = draft.get("message") or {}
        headers = header_map(message.get("payload"))
        body = message_body(message.get("payload"), PREVIEW_BODY_CHARS)
        return GmailDraftPreview(
            draft_id=str(draft.get("id", draft_id)),
            to=headers.get("to", ""),
            cc=headers.get("cc", ""),
            subject=headers.get("subject", ""),
            body=body.text,
        )

    async def _compose(
        self,
        credentials: GoogleCredentials,
        *,
        to: Sequence[str] | None,
        subject: str | None,
        body: str,
        html: bool,
        cc: Sequence[str] | None,
        reply_to_message_id: str | None,
        forward_message_id: str | None,
        inline_images: Sequence[GmailInlineImage] = (),
    ) -> tuple[str, str | None, list[str], str, int]:
        """``(raw, thread_id, recipients, subject, attachments not forwarded)``."""
        thread_id: str | None = None
        in_reply_to: str | None = None
        references: str | None = None
        dropped = 0
        recipients_in = list(to or [])
        final_subject = subject
        if reply_to_message_id:
            original = await self.workspace.gmail_get(credentials, reply_to_message_id, full=False)
            headers = header_map(original.get("payload"))
            thread_id = str(original.get("threadId") or "") or None
            in_reply_to, references = thread_references(headers)
            if not recipients_in:
                recipients_in = reply_recipients(headers)
            if final_subject is None:
                final_subject = prefixed_subject("Re:", headers.get("subject", ""))
        elif forward_message_id:
            original = await self.workspace.gmail_get(credentials, forward_message_id, full=True)
            headers = header_map(original.get("payload"))
            parsed = message_body(original.get("payload"))
            body = forward_body(body, headers, parsed.text)
            dropped = len(parsed.attachments)
            if final_subject is None:
                final_subject = prefixed_subject("Fwd:", headers.get("subject", ""))
        try:
            addresses = recipients(recipients_in)
            raw = build_raw_message(
                to=addresses,
                subject=final_subject or "",
                body=body,
                cc=recipients(cc),
                in_reply_to=in_reply_to,
                references=references,
                html=html,
                inline_images=inline_images,
            )
        except MessageInputError as exc:
            raise GoogleInvalidRequestError(str(exc)) from None
        return raw, thread_id, addresses, final_subject or "", dropped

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
    ) -> GmailDraftView:
        async def call(credentials: GoogleCredentials) -> GmailDraftView:
            raw, thread_id, addresses, final_subject, _ = await self._compose(
                credentials,
                to=to,
                subject=subject,
                body=body,
                html=html,
                cc=cc,
                reply_to_message_id=reply_to_message_id,
                forward_message_id=None,
                inline_images=inline_images,
            )
            saved = await self.workspace.gmail_save_draft(
                credentials, raw=raw, thread_id=thread_id, draft_id=draft_id
            )
            message = saved.get("message") or {}
            return GmailDraftView(
                draft_id=str(saved.get("id", "")),
                message_id=str(message.get("id", "")),
                thread_id=str(message.get("threadId", "")),
                updated=draft_id is not None,
                to=tuple(addresses),
                subject=final_subject,
            )

        return await self._call(SCOPE_GMAIL, call)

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
    ) -> GmailSendView:
        async def call(credentials: GoogleCredentials) -> GmailSendView:
            if draft_id:
                sent = await self.workspace.gmail_send_draft(credentials, draft_id)
                return GmailSendView(
                    message_id=str(sent.get("id", "")),
                    thread_id=str(sent.get("threadId", "")),
                    mode="draft",
                )
            raw, thread_id, addresses, final_subject, dropped = await self._compose(
                credentials,
                to=to,
                subject=subject,
                body=body or "",
                html=html,
                cc=cc,
                reply_to_message_id=reply_to_message_id,
                forward_message_id=forward_message_id,
                inline_images=inline_images,
            )
            sent = await self.workspace.gmail_send(credentials, raw=raw, thread_id=thread_id)
            mode: Literal["new", "reply", "forward"] = (
                "reply" if reply_to_message_id else "forward" if forward_message_id else "new"
            )
            return GmailSendView(
                message_id=str(sent.get("id", "")),
                thread_id=str(sent.get("threadId", "")),
                mode=mode,
                to=tuple(addresses),
                subject=final_subject,
                attachments_not_forwarded=dropped,
            )

        return await self._call(SCOPE_GMAIL, call)

    async def gmail_modify(
        self,
        message_id: str,
        *,
        add_labels: Sequence[str],
        remove_labels: Sequence[str],
    ) -> GmailLabelsView:
        async def call(credentials: GoogleCredentials) -> GmailLabelsView:
            labels = await self.workspace.gmail_labels(credentials)
            add, missing_add = resolve_labels(add_labels, labels)
            remove, missing_remove = resolve_labels(remove_labels, labels)
            missing = [*missing_add, *missing_remove]
            if missing:
                known = sorted(str(label.get("name", "")) for label in labels)[:60]
                raise GoogleInvalidRequestError(
                    f"No such Gmail label: {', '.join(missing)}. Labels: {', '.join(known)}."
                )
            updated = await self.workspace.gmail_modify(
                credentials, message_id, add=add, remove=remove
            )
            return GmailLabelsView(
                message_id=str(updated.get("id", message_id)),
                labels=tuple(str(label) for label in updated.get("labelIds") or []),
            )

        return await self._call(SCOPE_GMAIL, call)

    async def gmail_trash(self, message_id: str) -> GmailLabelsView:
        updated = await self._call(
            SCOPE_GMAIL,
            lambda credentials: self.workspace.gmail_trash(credentials, message_id),
        )
        return GmailLabelsView(
            message_id=str(updated.get("id", message_id)),
            labels=tuple(str(label) for label in updated.get("labelIds") or []),
            trashed=True,
        )

    # -- Calendar --------------------------------------------------------------

    async def calendar_list(
        self,
        *,
        calendar_id: str,
        time_min: str | None,
        time_max: str | None,
        query: str | None,
        max_results: int,
        page_token: str | None,
    ) -> CalendarListView:
        try:
            lower = query_time(time_min) if time_min else None
            upper = query_time(time_max) if time_max else None
        except EventInputError as exc:
            raise GoogleInvalidRequestError(str(exc)) from None
        if lower is None and upper is None:
            lower = datetime.now(UTC).replace(microsecond=0).isoformat()
        response = await self._call(
            SCOPE_CALENDAR,
            lambda credentials: self.workspace.calendar_list(
                credentials,
                calendar_id=calendar_id,
                time_min=lower,
                time_max=upper,
                query=query,
                max_results=max_results,
                page_token=page_token,
            ),
        )
        return CalendarListView(
            calendar_id=calendar_id,
            time_zone=str(response.get("timeZone") or ""),
            events=tuple(_event(item) for item in response.get("items") or []),
            next_page_token=response.get("nextPageToken") or None,
        )

    async def calendar_get(self, *, calendar_id: str, event_id: str) -> CalendarEventView:
        event = await self._call(
            SCOPE_CALENDAR,
            lambda credentials: self.workspace.calendar_get(
                credentials, calendar_id=calendar_id, event_id=event_id
            ),
        )
        return _event(event)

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
    ) -> CalendarEventView:
        body = self._event_body(
            summary=summary,
            start=start,
            end=end,
            description=description,
            location=location,
            attendees=attendees,
            time_zone=time_zone,
        )
        event = await self._call(
            SCOPE_CALENDAR,
            lambda credentials: self.workspace.calendar_insert(
                credentials, calendar_id=calendar_id, body=body
            ),
        )
        return _event(event)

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
    ) -> CalendarEventView:
        body = self._event_body(
            summary=summary,
            start=start,
            end=end,
            description=description,
            location=location,
            attendees=attendees,
            time_zone=time_zone,
        )
        if not body:
            raise GoogleInvalidRequestError("Give at least one field to change.")
        event = await self._call(
            SCOPE_CALENDAR,
            lambda credentials: self.workspace.calendar_patch(
                credentials, calendar_id=calendar_id, event_id=event_id, body=body
            ),
        )
        return _event(event)

    async def calendar_delete(self, *, calendar_id: str, event_id: str) -> CalendarDeleteView:
        await self._call(
            SCOPE_CALENDAR,
            lambda credentials: self.workspace.calendar_delete(
                credentials, calendar_id=calendar_id, event_id=event_id
            ),
        )
        return CalendarDeleteView(calendar_id=calendar_id, event_id=event_id)

    # -- Contacts --------------------------------------------------------------

    async def contacts_search(self, *, query: str, max_results: int) -> ContactSearchView:
        response = await self._call(
            SCOPE_CONTACTS,
            lambda credentials: self.workspace.contacts_search(
                credentials, query=query, max_results=max_results
            ),
        )
        people = [
            item.get("person")
            for item in response.get("results") or []
            if isinstance(item, Mapping) and isinstance(item.get("person"), Mapping)
        ]
        return ContactSearchView(
            query=query, contacts=tuple(_contact(person) for person in people if person)
        )

    async def contacts_list(self, *, max_results: int, page_token: str | None) -> ContactListView:
        response = await self._call(
            SCOPE_CONTACTS,
            lambda credentials: self.workspace.contacts_list(
                credentials, max_results=max_results, page_token=page_token
            ),
        )
        total = response.get("totalPeople", response.get("totalItems"))
        return ContactListView(
            contacts=tuple(
                _contact(person)
                for person in response.get("connections") or []
                if isinstance(person, Mapping)
            ),
            next_page_token=response.get("nextPageToken") or None,
            total=int(total) if isinstance(total, int) else None,
        )

    async def contacts_read(self, resource_name: str) -> ContactView:
        person = await self._call(
            SCOPE_CONTACTS,
            lambda credentials: self.workspace.contacts_get(credentials, resource_name),
        )
        return _contact(person)

    async def contacts_create(
        self,
        *,
        given_name: str | None,
        family_name: str | None,
        emails: Sequence[str] | None,
        phones: Sequence[str] | None,
        organization: str | None,
        notes: str | None,
    ) -> ContactView:
        fields = ContactFields(
            given_name=given_name,
            family_name=family_name,
            emails=emails,
            phones=phones,
            organization=organization,
            notes=notes,
        )
        if fields.empty():
            raise GoogleInvalidRequestError("Give at least a name, an email, or a phone number.")
        body, _ = person_body(fields)
        person = await self._call(
            SCOPE_CONTACTS,
            lambda credentials: self.workspace.contacts_create(credentials, body=body),
        )
        return _contact(person)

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
    ) -> ContactView:
        """Change only the given fields, against the contact's current etag."""
        fields = ContactFields(
            given_name=given_name,
            family_name=family_name,
            emails=emails,
            phones=phones,
            organization=organization,
            notes=notes,
        )
        if fields.empty():
            raise GoogleInvalidRequestError("Give at least one field to change.")

        async def call(credentials: GoogleCredentials) -> ContactView:
            current = await self.workspace.contacts_get(credentials, resource_name)
            body, mask = person_body(fields, current)
            # The etag read just now: Google refuses the update if the contact
            # changed in between, so nothing newer is overwritten unseen.
            body["etag"] = str(current.get("etag") or "")
            updated = await self.workspace.contacts_update(
                credentials, resource_name, body=body, update_fields=mask
            )
            return _contact(updated)

        return await self._call(SCOPE_CONTACTS, call)

    async def contacts_delete(self, resource_name: str) -> ContactDeleteView:
        await self._call(
            SCOPE_CONTACTS,
            lambda credentials: self.workspace.contacts_delete(credentials, resource_name),
        )
        return ContactDeleteView(resource_name=resource_name)

    @staticmethod
    def _event_body(
        *,
        summary: str | None,
        start: str | None,
        end: str | None,
        description: str | None,
        location: str | None,
        attendees: Sequence[str] | None,
        time_zone: str | None,
    ) -> dict[str, Any]:
        try:
            emails = addr_specs(attendees) if attendees is not None else None
            return event_fields(
                summary=summary,
                start=start,
                end=end,
                description=description,
                location=location,
                attendees=emails,
                time_zone=time_zone,
            )
        except (EventInputError, MessageInputError) as exc:
            raise GoogleInvalidRequestError(str(exc)) from None


__all__ = ["GoogleAgentService"]
