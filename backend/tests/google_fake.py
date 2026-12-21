"""Offline fakes of the Google OAuth and Workspace ports, and flow helpers.

Tests install them on ``app.state.google_oauth`` and
``app.state.google_workspace``; nothing here reaches Google.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient

from app.module.connector.domain.google_domain import (
    LINK_SCOPES,
    GoogleCredentials,
    GoogleTokenGrant,
    OAuthClientConfig,
)
from app.module.connector.exception.domain_error import (
    GoogleIdTokenInvalidError,
    GoogleNotFoundError,
    GoogleTokenRevokedError,
)

CLIENT_URL = "/api/v1/connectors/google/client"
CALLBACK_URL = "/api/v1/connectors/google/callback"
LINK_URL = "/api/v1/connectors/google/link"
LOGIN_URL = "/api/v1/auth/google/start"
CLIENT_ID = "1234-abc.apps.googleusercontent.com"
CLIENT_SECRET = "GOCSPX-super-secret-value"
REDIRECT_URI = "https://archive.example.com/api/v1/connectors/google/callback"
REFRESH_TOKEN = "1//refresh-token-never-shown"


@dataclass
class FakeGoogleOAuth:
    test_outcome: str = "valid"
    subject: str = "google-sub-1"
    email: str = "person@example.com"
    refresh_token: str | None = REFRESH_TOKEN
    scopes: tuple[str, ...] = LINK_SCOPES
    claims: dict[str, Any] = field(default_factory=dict)
    id_token_valid: bool = True
    started: list[dict[str, Any]] = field(default_factory=list)
    exchanged: list[dict[str, str]] = field(default_factory=list)
    tested: list[OAuthClientConfig] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)

    def authorization_url(
        self,
        client: OAuthClientConfig,
        *,
        scopes: Sequence[str],
        state: str,
        code_verifier: str,
        nonce: str,
        extra: Mapping[str, str],
    ) -> str:
        self.started.append(
            {
                "client": client,
                "scopes": tuple(scopes),
                "state": state,
                "code_verifier": code_verifier,
                "nonce": nonce,
                "extra": dict(extra),
            }
        )
        query = urlencode({"state": state, "scope": " ".join(scopes), **extra})
        return f"https://accounts.google.com/o/oauth2/auth?{query}"

    async def exchange_code(
        self, client: OAuthClientConfig, *, code: str, code_verifier: str
    ) -> GoogleTokenGrant:
        self.exchanged.append({"code": code, "code_verifier": code_verifier})
        return GoogleTokenGrant(
            id_token="header.payload.signature",
            refresh_token=self.refresh_token,
            scopes=self.scopes,
        )

    async def verify_id_token(self, client: OAuthClientConfig, token: str) -> dict[str, Any]:
        if not self.id_token_valid:
            raise GoogleIdTokenInvalidError()
        verifier = self.exchanged[-1]["code_verifier"]
        nonce = next(item["nonce"] for item in self.started if item["code_verifier"] == verifier)
        return {
            "iss": "https://accounts.google.com",
            "aud": client.client_id,
            "sub": self.subject,
            "email": self.email,
            "nonce": nonce,
            **self.claims,
        }

    async def test_client(self, client: OAuthClientConfig) -> str:
        self.tested.append(client)
        return self.test_outcome

    async def revoke(self, token: str) -> bool:
        self.revoked.append(token)
        return True


def install(client: TestClient, oauth: FakeGoogleOAuth, workspace: Any = None) -> None:
    client.app.state.google_oauth = oauth  # type: ignore[attr-defined]
    if workspace is not None:
        client.app.state.google_workspace = workspace  # type: ignore[attr-defined]


def configure(root: TestClient, oauth: FakeGoogleOAuth, *, enabled: bool = True) -> Any:
    install(root, oauth)
    response = root.put(
        CLIENT_URL,
        json={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
            "enabled": enabled,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def state_of(url: str) -> str:
    return parse_qs(urlsplit(url).query)["state"][0]


def start_link(client: TestClient) -> str:
    response = client.post(LINK_URL)
    assert response.status_code == 200, response.text
    return state_of(response.json()["authorization_url"])


def finish(client: TestClient, state: str, **params: str) -> str:
    response = client.get(
        CALLBACK_URL,
        params={"state": state, "code": "auth-code", **params},
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    return str(response.headers["location"])


def link(client: TestClient, oauth: FakeGoogleOAuth) -> str:
    install(client, oauth)
    return finish(client, start_link(client))


def _headers(**values: str) -> list[dict[str, str]]:
    return [
        {"name": name.replace("_", "-").title(), "value": value} for name, value in values.items()
    ]


def message(
    message_id: str,
    *,
    subject: str = "Dinner",
    sender: str = "Alice <alice@example.com>",
    to: str = "person@example.com",
    body: str = "See you at seven.",
    labels: Sequence[str] = ("INBOX", "UNREAD"),
    attachments: int = 0,
) -> dict[str, Any]:
    import base64

    parts: list[dict[str, Any]] = [
        {
            "mimeType": "text/plain",
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")},
        }
    ]
    parts.extend(
        {
            "mimeType": "application/pdf",
            "filename": f"file{index}.pdf",
            "body": {"attachmentId": f"att{index}", "size": 1234},
        }
        for index in range(attachments)
    )
    return {
        "id": message_id,
        "threadId": f"thread-{message_id}",
        "labelIds": list(labels),
        "snippet": body[:50],
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": _headers(
                From=sender,
                To=to,
                Subject=subject,
                Date="Fri, 18 Dec 2026 10:00:00 +0800",
                Message_Id=f"<{message_id}@mail.example.com>",
            ),
            "parts": parts,
        },
    }


def event(event_id: str, summary: str = "Dentist") -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": summary,
        "status": "confirmed",
        "start": {"dateTime": "2026-12-21T10:00:00+08:00"},
        "end": {"dateTime": "2026-12-21T11:00:00+08:00"},
        "htmlLink": f"https://calendar.google.com/event?eid={event_id}",
        "attendees": [{"email": "bob@example.com", "responseStatus": "accepted"}],
    }


def person(resource_name: str, given: str = "Ann", family: str = "Lee") -> dict[str, Any]:
    return {
        "resourceName": resource_name,
        "etag": f"etag-{resource_name}",
        "names": [
            {
                "displayName": f"{given} {family}",
                "givenName": given,
                "familyName": family,
                "metadata": {"primary": True},
            }
        ],
        "emailAddresses": [{"value": "ann@example.com", "type": "home"}],
        "phoneNumbers": [{"value": "+886 2 1234 5678", "type": "mobile"}],
        "organizations": [{"name": "Acme", "title": "Engineer"}],
        "biographies": [{"value": "Met at the reunion.", "contentType": "TEXT_PLAIN"}],
    }


@dataclass
class FakeWorkspace:
    """Google-shaped answers; every call is recorded with its method name."""

    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: dict[str, dict[str, Any]] = field(default_factory=dict)
    people: dict[str, dict[str, Any]] = field(default_factory=dict)
    revoked: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    credentials: list[GoogleCredentials] = field(default_factory=list)

    def _record(self, name: str, credentials: GoogleCredentials, **values: Any) -> None:
        self.credentials.append(credentials)
        self.calls.append((name, values))
        if self.revoked:
            raise GoogleTokenRevokedError()

    def _message(self, message_id: str) -> dict[str, Any]:
        if message_id not in self.messages:
            raise GoogleNotFoundError()
        return self.messages[message_id]

    async def gmail_search(
        self,
        credentials: GoogleCredentials,
        *,
        query: str,
        max_results: int,
        page_token: str | None,
    ) -> dict[str, Any]:
        self._record("gmail_search", credentials, query=query, max_results=max_results)
        return {"messages": list(self.messages.values()), "resultSizeEstimate": len(self.messages)}

    async def gmail_get(
        self, credentials: GoogleCredentials, message_id: str, *, full: bool
    ) -> dict[str, Any]:
        self._record("gmail_get", credentials, message_id=message_id, full=full)
        return self._message(message_id)

    async def gmail_labels(self, credentials: GoogleCredentials) -> list[dict[str, Any]]:
        self._record("gmail_labels", credentials)
        return [{"id": "Label_1", "name": "Family"}]

    async def gmail_save_draft(
        self,
        credentials: GoogleCredentials,
        *,
        raw: str,
        thread_id: str | None,
        draft_id: str | None,
    ) -> dict[str, Any]:
        self._record("gmail_save_draft", credentials, raw=raw, thread_id=thread_id)
        return {"id": draft_id or "draft-1", "message": {"id": "m-draft", "threadId": "t-draft"}}

    async def gmail_get_draft(
        self, credentials: GoogleCredentials, draft_id: str
    ) -> dict[str, Any]:
        self._record("gmail_get_draft", credentials, draft_id=draft_id)
        return {"id": draft_id, "message": message("m-draft", subject="Saved draft")}

    async def gmail_send_draft(
        self, credentials: GoogleCredentials, draft_id: str
    ) -> dict[str, Any]:
        self._record("gmail_send_draft", credentials, draft_id=draft_id)
        return {"id": "sent-draft", "threadId": "t-draft"}

    async def gmail_send(
        self, credentials: GoogleCredentials, *, raw: str, thread_id: str | None
    ) -> dict[str, Any]:
        self._record("gmail_send", credentials, raw=raw, thread_id=thread_id)
        return {"id": "sent-1", "threadId": thread_id or "thread-new"}

    async def gmail_modify(
        self,
        credentials: GoogleCredentials,
        message_id: str,
        *,
        add: Sequence[str],
        remove: Sequence[str],
    ) -> dict[str, Any]:
        self._record("gmail_modify", credentials, message_id=message_id, add=add, remove=remove)
        labels = [label for label in self._message(message_id)["labelIds"] if label not in remove]
        return {"id": message_id, "labelIds": [*labels, *add]}

    async def gmail_trash(self, credentials: GoogleCredentials, message_id: str) -> dict[str, Any]:
        self._record("gmail_trash", credentials, message_id=message_id)
        return {"id": message_id, "labelIds": ["TRASH"]}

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
        self._record("calendar_list", credentials, calendar_id=calendar_id, time_min=time_min)
        return {"timeZone": "Asia/Taipei", "items": list(self.events.values())}

    async def calendar_get(
        self, credentials: GoogleCredentials, *, calendar_id: str, event_id: str
    ) -> dict[str, Any]:
        self._record("calendar_get", credentials, event_id=event_id)
        if event_id not in self.events:
            raise GoogleNotFoundError()
        return self.events[event_id]

    async def calendar_insert(
        self, credentials: GoogleCredentials, *, calendar_id: str, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        self._record("calendar_insert", credentials, calendar_id=calendar_id, body=dict(body))
        return {**event("new-event", str(body.get("summary", ""))), **dict(body), "id": "new-event"}

    async def calendar_patch(
        self,
        credentials: GoogleCredentials,
        *,
        calendar_id: str,
        event_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        self._record("calendar_patch", credentials, event_id=event_id, body=dict(body))
        return {**self.events.get(event_id, event(event_id)), **dict(body)}

    async def calendar_delete(
        self, credentials: GoogleCredentials, *, calendar_id: str, event_id: str
    ) -> None:
        self._record("calendar_delete", credentials, event_id=event_id)

    def _person(self, resource_name: str) -> dict[str, Any]:
        if resource_name not in self.people:
            raise GoogleNotFoundError()
        return self.people[resource_name]

    async def contacts_search(
        self, credentials: GoogleCredentials, *, query: str, max_results: int
    ) -> dict[str, Any]:
        self._record("contacts_search", credentials, query=query, max_results=max_results)
        return {"results": [{"person": item} for item in self.people.values()]}

    async def contacts_list(
        self, credentials: GoogleCredentials, *, max_results: int, page_token: str | None
    ) -> dict[str, Any]:
        self._record("contacts_list", credentials, max_results=max_results, page_token=page_token)
        return {
            "connections": list(self.people.values()),
            "totalPeople": len(self.people),
            "nextPageToken": "page-2",
        }

    async def contacts_get(
        self, credentials: GoogleCredentials, resource_name: str
    ) -> dict[str, Any]:
        self._record("contacts_get", credentials, resource_name=resource_name)
        return self._person(resource_name)

    async def contacts_create(
        self, credentials: GoogleCredentials, *, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        self._record("contacts_create", credentials, body=dict(body))
        return {**dict(body), "resourceName": "people/cnew", "etag": "etag-new"}

    async def contacts_update(
        self,
        credentials: GoogleCredentials,
        resource_name: str,
        *,
        body: Mapping[str, Any],
        update_fields: Sequence[str],
    ) -> dict[str, Any]:
        self._record(
            "contacts_update",
            credentials,
            resource_name=resource_name,
            body=dict(body),
            update_fields=list(update_fields),
        )
        return {**self._person(resource_name), **dict(body)}

    async def contacts_delete(self, credentials: GoogleCredentials, resource_name: str) -> None:
        self._record("contacts_delete", credentials, resource_name=resource_name)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]
