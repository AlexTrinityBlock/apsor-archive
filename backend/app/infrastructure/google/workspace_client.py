"""Gmail, Calendar, and Contacts through the official ``google-api-python-client``.

Each call builds ``google.oauth2.credentials.Credentials`` from the account's
refresh token and the deployment's client; ``google_auth_httplib2`` refreshes
the access token on the first request. Discovery documents are the static
copies bundled with the library, so no discovery request is made. The client
is synchronous: every call runs in ``asyncio.to_thread`` on its own
``httplib2.Http`` with a timeout (httplib2 objects are not thread-safe, so
none is shared). Library errors become connector errors: a refused refresh
token is ``GoogleTokenRevokedError``; nothing here logs a token.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httplib2
from google.auth import exceptions as google_auth_exceptions
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from googleapiclient.errors import Error as GoogleApiClientError
from googleapiclient.errors import HttpError

from app.infrastructure.google.oauth_client import GOOGLE_TOKEN_URI
from app.module.connector.domain.contacts_domain import PERSON_FIELDS
from app.module.connector.domain.gmail_domain import SUMMARY_HEADERS, THREAD_HEADERS
from app.module.connector.domain.google_domain import GoogleCredentials
from app.module.connector.exception.domain_error import (
    GoogleApiError,
    GoogleInvalidRequestError,
    GoogleNotFoundError,
    GoogleScopeMissingError,
    GoogleTokenRevokedError,
    GoogleUnreachableError,
)

logger = logging.getLogger(__name__)

API_TIMEOUT_SECONDS = 20
REASON_MAX_CHARS = 300
_SCOPE_REASONS = ("insufficient", "scope")
# Token endpoint errors that mean the refresh token itself is no longer valid
# (revoked, expired, or issued to a client that was replaced).
_REFUSED_GRANT_ERRORS = ("invalid_grant", "unauthorized_client")

HttpFactory = Callable[[], httplib2.Http]


def _default_http() -> httplib2.Http:
    return httplib2.Http(timeout=API_TIMEOUT_SECONDS)


def _refresh_refused(exc: google_auth_exceptions.RefreshError) -> bool:
    """Whether Google refused the refresh token itself (revoked or expired)."""
    for arg in exc.args:
        if isinstance(arg, Mapping) and arg.get("error") in {
            "invalid_grant",
            "unauthorized_client",
        }:
            return True
        if isinstance(arg, str) and ("invalid_grant" in arg or "unauthorized_client" in arg):
            return True
    return False


def _http_error(exc: HttpError) -> Exception:
    status = int(exc.status_code or 0)
    reason = " ".join(str(exc.reason or "").split())[:REASON_MAX_CHARS]
    if status in (404, 410):
        return GoogleNotFoundError()
    if status == 401:
        return GoogleTokenRevokedError()
    if status == 403 and any(word in reason.lower() for word in _SCOPE_REASONS):
        return GoogleScopeMissingError()
    if status == 400:
        return GoogleInvalidRequestError(
            f"Google refused the request as invalid: {reason}" if reason else None
        )
    detail = f"Google answered HTTP {status}" + (f": {reason}" if reason else ".")
    return GoogleApiError(detail, http_status=status or None)


class GoogleWorkspaceClient:
    """The production ``GoogleWorkspaceProtocol``.

    ``http_factory`` makes the ``httplib2.Http`` each call runs on; tests pass
    ``googleapiclient.http.HttpMockSequence`` so nothing reaches Google.
    """

    def __init__(self, *, http_factory: HttpFactory | None = None) -> None:
        self._http_factory = http_factory or _default_http

    def _service(self, name: str, version: str, credentials: GoogleCredentials) -> Any:
        creds = Credentials(
            token=None,
            refresh_token=credentials.refresh_token,
            token_uri=GOOGLE_TOKEN_URI,
            client_id=credentials.client_id,
            client_secret=credentials.client_secret,
            scopes=list(credentials.scopes),
        )
        http = AuthorizedHttp(creds, http=self._http_factory())
        return build(name, version, http=http, cache_discovery=False, static_discovery=True)

    async def _run[T](self, operation: str, call: Callable[[], T]) -> T:
        try:
            return await asyncio.to_thread(call)
        except google_auth_exceptions.RefreshError as exc:
            if _refresh_refused(exc):
                raise GoogleTokenRevokedError() from None
            logger.warning("google %s token refresh failed: %s", operation, type(exc).__name__)
            raise GoogleUnreachableError() from None
        except HttpError as exc:
            mapped = _http_error(exc)
            logger.info(
                "google %s refused status=%s code=%s",
                operation,
                exc.status_code,
                getattr(mapped, "code", type(mapped).__name__),
            )
            raise mapped from None
        except (
            google_auth_exceptions.TransportError,
            httplib2.HttpLib2Error,
            GoogleApiClientError,
            OSError,
            TimeoutError,
        ) as exc:
            logger.warning("google %s unreachable: %s", operation, type(exc).__name__)
            raise GoogleUnreachableError() from None

    # -- Gmail -----------------------------------------------------------------

    async def gmail_search(
        self,
        credentials: GoogleCredentials,
        *,
        query: str,
        max_results: int,
        page_token: str | None,
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            service = self._service("gmail", "v1", credentials)
            messages = service.users().messages()
            listing = messages.list(
                userId="me",
                q=query or None,
                maxResults=max_results,
                pageToken=page_token or None,
                includeSpamTrash=False,
            ).execute()
            ids = [str(item["id"]) for item in listing.get("messages") or [] if item.get("id")]
            found: dict[str, dict[str, Any]] = {}
            failures: list[Exception] = []

            def collect(request_id: str, response: Any, exception: Exception | None) -> None:
                if exception is not None:
                    failures.append(exception)
                elif isinstance(response, dict):
                    found[request_id] = response

            if ids:
                batch = service.new_batch_http_request(callback=collect)
                for message_id in ids:
                    batch.add(
                        messages.get(
                            userId="me",
                            id=message_id,
                            format="metadata",
                            metadataHeaders=list(SUMMARY_HEADERS),
                        ),
                        request_id=message_id,
                    )
                batch.execute()
            if ids and not found and failures:
                raise failures[0]
            return {
                "messages": [found[item] for item in ids if item in found],
                "nextPageToken": listing.get("nextPageToken"),
                "resultSizeEstimate": listing.get("resultSizeEstimate"),
            }

        return await self._run("gmail search", call)

    async def gmail_get(
        self, credentials: GoogleCredentials, message_id: str, *, full: bool
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            messages = self._service("gmail", "v1", credentials).users().messages()
            if full:
                request = messages.get(userId="me", id=message_id, format="full")
            else:
                request = messages.get(
                    userId="me",
                    id=message_id,
                    format="metadata",
                    metadataHeaders=list(THREAD_HEADERS),
                )
            return dict(request.execute())

        return await self._run("gmail get", call)

    async def gmail_labels(self, credentials: GoogleCredentials) -> list[dict[str, Any]]:
        def call() -> list[dict[str, Any]]:
            service = self._service("gmail", "v1", credentials)
            response = service.users().labels().list(userId="me").execute()
            return [dict(item) for item in response.get("labels") or []]

        return await self._run("gmail labels", call)

    async def gmail_save_draft(
        self,
        credentials: GoogleCredentials,
        *,
        raw: str,
        thread_id: str | None,
        draft_id: str | None,
    ) -> dict[str, Any]:
        message: dict[str, Any] = {"raw": raw}
        if thread_id:
            message["threadId"] = thread_id

        def call() -> dict[str, Any]:
            drafts = self._service("gmail", "v1", credentials).users().drafts()
            if draft_id:
                request = drafts.update(
                    userId="me", id=draft_id, body={"id": draft_id, "message": message}
                )
            else:
                request = drafts.create(userId="me", body={"message": message})
            return dict(request.execute())

        return await self._run("gmail draft", call)

    async def gmail_get_draft(
        self, credentials: GoogleCredentials, draft_id: str
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            drafts = self._service("gmail", "v1", credentials).users().drafts()
            return dict(drafts.get(userId="me", id=draft_id, format="full").execute())

        return await self._run("gmail get draft", call)

    async def gmail_send_draft(
        self, credentials: GoogleCredentials, draft_id: str
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            drafts = self._service("gmail", "v1", credentials).users().drafts()
            return dict(drafts.send(userId="me", body={"id": draft_id}).execute())

        return await self._run("gmail send draft", call)

    async def gmail_send(
        self, credentials: GoogleCredentials, *, raw: str, thread_id: str | None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id

        def call() -> dict[str, Any]:
            messages = self._service("gmail", "v1", credentials).users().messages()
            return dict(messages.send(userId="me", body=body).execute())

        return await self._run("gmail send", call)

    async def gmail_modify(
        self,
        credentials: GoogleCredentials,
        message_id: str,
        *,
        add: Sequence[str],
        remove: Sequence[str],
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            messages = self._service("gmail", "v1", credentials).users().messages()
            return dict(
                messages.modify(
                    userId="me",
                    id=message_id,
                    body={"addLabelIds": list(add), "removeLabelIds": list(remove)},
                ).execute()
            )

        return await self._run("gmail modify", call)

    async def gmail_trash(self, credentials: GoogleCredentials, message_id: str) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            messages = self._service("gmail", "v1", credentials).users().messages()
            return dict(messages.trash(userId="me", id=message_id).execute())

        return await self._run("gmail trash", call)

    # -- Calendar ----------------------------------------------------------------

    async def calendar_list(
        self,
        credentials: GoogleCredentials,
        *,
        calendar_id: str,
        time_min: str | None,
        time_max: str | None,
        query: str | None,
        max_results: int,
        page_token: str | None,
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            events = self._service("calendar", "v3", credentials).events()
            return dict(
                events.list(
                    calendarId=calendar_id,
                    timeMin=time_min,
                    timeMax=time_max,
                    q=query or None,
                    maxResults=max_results,
                    pageToken=page_token or None,
                    singleEvents=True,
                    orderBy="startTime",
                ).execute()
            )

        return await self._run("calendar list", call)

    async def calendar_get(
        self, credentials: GoogleCredentials, *, calendar_id: str, event_id: str
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            events = self._service("calendar", "v3", credentials).events()
            return dict(events.get(calendarId=calendar_id, eventId=event_id).execute())

        return await self._run("calendar get", call)

    async def calendar_insert(
        self, credentials: GoogleCredentials, *, calendar_id: str, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            events = self._service("calendar", "v3", credentials).events()
            return dict(
                events.insert(calendarId=calendar_id, body=dict(body), sendUpdates="all").execute()
            )

        return await self._run("calendar insert", call)

    async def calendar_patch(
        self,
        credentials: GoogleCredentials,
        *,
        calendar_id: str,
        event_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            events = self._service("calendar", "v3", credentials).events()
            return dict(
                events.patch(
                    calendarId=calendar_id,
                    eventId=event_id,
                    body=dict(body),
                    sendUpdates="all",
                ).execute()
            )

        return await self._run("calendar patch", call)

    async def calendar_delete(
        self, credentials: GoogleCredentials, *, calendar_id: str, event_id: str
    ) -> None:
        def call() -> None:
            events = self._service("calendar", "v3", credentials).events()
            events.delete(calendarId=calendar_id, eventId=event_id, sendUpdates="all").execute()

        await self._run("calendar delete", call)

    # -- Contacts (People API) ---------------------------------------------------

    async def contacts_search(
        self, credentials: GoogleCredentials, *, query: str, max_results: int
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            people = self._service("people", "v1", credentials).people()

            def search(text: str, size: int) -> dict[str, Any]:
                return dict(
                    people.searchContacts(
                        query=text, pageSize=size, readMask=PERSON_FIELDS
                    ).execute()
                )

            found = search(query, max_results)
            if not found.get("results"):
                # Google fills its search cache lazily: it documents one
                # empty-query warmup request before a search can find anything.
                search("", 1)
                found = search(query, max_results)
            return found

        return await self._run("contacts search", call)

    async def contacts_list(
        self, credentials: GoogleCredentials, *, max_results: int, page_token: str | None
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            connections = self._service("people", "v1", credentials).people().connections()
            return dict(
                connections.list(
                    resourceName="people/me",
                    pageSize=max_results,
                    pageToken=page_token or None,
                    personFields=PERSON_FIELDS,
                    sortOrder="FIRST_NAME_ASCENDING",
                ).execute()
            )

        return await self._run("contacts list", call)

    async def contacts_get(
        self, credentials: GoogleCredentials, resource_name: str
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            people = self._service("people", "v1", credentials).people()
            return dict(
                people.get(resourceName=resource_name, personFields=PERSON_FIELDS).execute()
            )

        return await self._run("contacts get", call)

    async def contacts_create(
        self, credentials: GoogleCredentials, *, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            people = self._service("people", "v1", credentials).people()
            return dict(people.createContact(body=dict(body), personFields=PERSON_FIELDS).execute())

        return await self._run("contacts create", call)

    async def contacts_update(
        self,
        credentials: GoogleCredentials,
        resource_name: str,
        *,
        body: Mapping[str, Any],
        update_fields: Sequence[str],
    ) -> dict[str, Any]:
        def call() -> dict[str, Any]:
            people = self._service("people", "v1", credentials).people()
            return dict(
                people.updateContact(
                    resourceName=resource_name,
                    body=dict(body),
                    updatePersonFields=",".join(update_fields),
                    personFields=PERSON_FIELDS,
                ).execute()
            )

        return await self._run("contacts update", call)

    async def contacts_delete(self, credentials: GoogleCredentials, resource_name: str) -> None:
        def call() -> None:
            people = self._service("people", "v1", credentials).people()
            people.deleteContact(resourceName=resource_name).execute()

        await self._run("contacts delete", call)


__all__ = ["GoogleWorkspaceClient"]
