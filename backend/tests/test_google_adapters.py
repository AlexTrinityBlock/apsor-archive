"""The real Google adapters against offline transports (never Google itself).

``GoogleOAuthClient`` runs with a requests adapter mounted on every session,
and ``GoogleWorkspaceClient`` with ``HttpMockSequence``; ID tokens are signed
here with a throwaway RSA key and served as Google's certificate list.
"""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import crypt, jwt
from googleapiclient.http import HttpMockSequence
from requests.adapters import BaseAdapter

from app.infrastructure.google.oauth_client import GoogleOAuthClient
from app.infrastructure.google.workspace_client import GoogleWorkspaceClient
from app.module.connector.domain.google_domain import (
    LINK_SCOPES,
    GoogleCredentials,
    OAuthClientConfig,
)
from app.module.connector.exception.domain_error import (
    GoogleExchangeFailedError,
    GoogleIdTokenInvalidError,
    GoogleNotFoundError,
    GoogleTokenRevokedError,
)

CLIENT = OAuthClientConfig(
    client_id="1234-abc.apps.googleusercontent.com",
    client_secret="secret",
    redirect_uri="https://archive.example.com/api/v1/connectors/google/callback",
)
CREDENTIALS = GoogleCredentials(
    refresh_token="refresh",
    client_id=CLIENT.client_id,
    client_secret="secret",
    scopes=LINK_SCOPES,
)


class _Adapter(BaseAdapter):
    """Answers every request from a function of (method, url, body)."""

    def __init__(self, answer: Any) -> None:
        super().__init__()
        self.answer = answer
        self.requests: list[requests.PreparedRequest] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        self.requests.append(request)
        status, body, content_type = self.answer(request)
        response = requests.Response()
        response.status_code = status
        response._content = body.encode() if isinstance(body, str) else body
        response.headers["Content-Type"] = content_type
        response.url = str(request.url)
        response.request = request
        return response

    def close(self) -> None:
        return None


def _client(answer: Any) -> tuple[GoogleOAuthClient, _Adapter]:
    adapter = _Adapter(answer)
    return GoogleOAuthClient(session_setup=lambda s: s.mount("https://", adapter)), adapter


def _signer() -> tuple[crypt.RSASigner, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return crypt.RSASigner.from_string(pem, key_id="k1"), cert.public_bytes(
        serialization.Encoding.PEM
    ).decode()


def _id_token(signer: crypt.RSASigner, **claims: Any) -> str:
    now = int(time.time())
    payload = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT.client_id,
        "sub": "google-sub-1",
        "email": "person@example.com",
        "nonce": "n1",
        "iat": now,
        "exp": now + 600,
        **claims,
    }
    return jwt.encode(signer, payload).decode()


def test_id_token_checks_signature_audience_and_issuer() -> None:
    signer, cert = _signer()
    certs = json.dumps({"k1": cert})
    oauth, adapter = _client(lambda request: (200, certs, "application/json"))

    claims = asyncio.run(oauth.verify_id_token(CLIENT, _id_token(signer)))
    assert claims["sub"] == "google-sub-1" and claims["nonce"] == "n1"
    assert "googleapis.com" in str(adapter.requests[0].url)

    for bad in (
        _id_token(signer, aud="another-client.apps.googleusercontent.com"),
        _id_token(signer, iss="https://evil.example.com"),
        _id_token(signer, exp=int(time.time()) - 3600, iat=int(time.time()) - 7200),
        _id_token(_signer()[0]),
    ):
        with pytest.raises(GoogleIdTokenInvalidError):
            asyncio.run(oauth.verify_id_token(CLIENT, bad))


def _token_endpoint(status: int, body: dict[str, Any] | str) -> Any:
    text = body if isinstance(body, str) else json.dumps(body)
    content_type = "text/html" if isinstance(body, str) else "application/json"
    return lambda request: (status, text, content_type)


@pytest.mark.parametrize(
    ("status", "body", "outcome"),
    [
        (400, {"error": "invalid_grant"}, "valid"),
        (401, {"error": "invalid_client"}, "invalid"),
        (400, {"error": "unauthorized_client"}, "invalid"),
        (200, {"access_token": "a", "token_type": "Bearer", "expires_in": 3600}, "invalid"),
    ],
)
def test_credential_test_reads_the_token_endpoint_answer(
    status: int, body: dict[str, Any], outcome: str
) -> None:
    oauth, adapter = _client(_token_endpoint(status, body))
    assert asyncio.run(oauth.test_client(CLIENT)) == outcome
    sent = adapter.requests[0]
    assert str(sent.url) == "https://oauth2.googleapis.com/token"
    assert "client_secret=secret" in str(sent.body) or sent.headers.get("Authorization")


def test_credential_test_without_google_learns_nothing() -> None:
    def down(request: requests.PreparedRequest) -> Any:
        raise requests.ConnectionError("offline")

    oauth, _ = _client(down)
    assert asyncio.run(oauth.test_client(CLIENT)) == "unreachable"


def test_code_exchange_sends_the_verifier_and_maps_refusals() -> None:
    signer, _ = _signer()
    token = {
        "access_token": "a",
        "token_type": "Bearer",
        "expires_in": 3600,
        "refresh_token": "r1",
        "id_token": _id_token(signer),
        "scope": " ".join(LINK_SCOPES),
    }
    oauth, adapter = _client(_token_endpoint(200, token))
    grant = asyncio.run(oauth.exchange_code(CLIENT, code="c1", code_verifier="v" * 50))
    assert grant.refresh_token == "r1" and grant.id_token
    assert "code_verifier=" + "v" * 50 in str(adapter.requests[0].body)

    refused, _ = _client(_token_endpoint(400, {"error": "invalid_grant"}))
    with pytest.raises(GoogleExchangeFailedError):
        asyncio.run(refused.exchange_code(CLIENT, code="c1", code_verifier="v" * 50))


def test_authorization_url_carries_pkce_nonce_and_scopes() -> None:
    oauth, _ = _client(_token_endpoint(500, "unused"))
    url = oauth.authorization_url(
        CLIENT,
        scopes=LINK_SCOPES,
        state="s1",
        code_verifier="v" * 50,
        nonce="n1",
        extra={"access_type": "offline", "prompt": "consent"},
    )
    assert url.startswith("https://accounts.google.com/o/oauth2/auth?")
    for part in ("state=s1", "nonce=n1", "code_challenge_method=S256", "access_type=offline"):
        assert part in url
    assert "v" * 50 not in url


def _refresh(status: int, body: dict[str, Any]) -> tuple[dict[str, str], str]:
    return {"status": str(status)}, json.dumps(body)


def test_workspace_maps_a_refused_refresh_to_a_revoked_token() -> None:
    client = GoogleWorkspaceClient(
        http_factory=lambda: HttpMockSequence(
            [_refresh(400, {"error": "invalid_grant", "error_description": "Token revoked"})]
        )
    )
    with pytest.raises(GoogleTokenRevokedError):
        asyncio.run(client.gmail_trash(CREDENTIALS, "m1"))


def test_workspace_maps_not_found() -> None:
    token = {"access_token": "a", "token_type": "Bearer", "expires_in": 3600}
    client = GoogleWorkspaceClient(
        http_factory=lambda: HttpMockSequence(
            [_refresh(200, token), _refresh(404, {"error": {"code": 404, "message": "nf"}})]
        )
    )
    with pytest.raises(GoogleNotFoundError):
        asyncio.run(client.gmail_trash(CREDENTIALS, "m1"))


class _RecordingSequence(HttpMockSequence):
    """``HttpMockSequence`` that also keeps each request's method, URI, and body."""

    def __init__(self, iterable: list[tuple[dict[str, str], str]]) -> None:
        super().__init__(iterable)
        self.sent: list[tuple[str, str, Any]] = []

    def request(self, uri: str, method: str = "GET", body: Any = None, **kwargs: Any) -> Any:
        self.sent.append((method, uri, body))
        return super().request(uri, method=method, body=body, **kwargs)


_TOKEN = {"access_token": "a", "token_type": "Bearer", "expires_in": 3600}


def test_contacts_search_warms_the_cache_once_when_nothing_is_found() -> None:
    found = {"results": [{"person": {"resourceName": "people/c1", "names": []}}]}
    http = _RecordingSequence(
        [_refresh(200, _TOKEN), _refresh(200, {}), _refresh(200, {}), _refresh(200, found)]
    )
    client = GoogleWorkspaceClient(http_factory=lambda: http)
    response = asyncio.run(client.contacts_search(CREDENTIALS, query="Ann", max_results=5))
    assert response == found
    searches = [uri for method, uri, _ in http.sent if "searchContacts" in uri]
    assert len(searches) == 3
    assert "query=Ann" in searches[0] and "readMask=" in searches[0]
    assert "query=&" in searches[1] or searches[1].endswith("query=")


def test_contacts_update_sends_the_mask_and_the_etag() -> None:
    http = _RecordingSequence([_refresh(200, _TOKEN), _refresh(200, {"resourceName": "people/c1"})])
    client = GoogleWorkspaceClient(http_factory=lambda: http)
    asyncio.run(
        client.contacts_update(
            CREDENTIALS,
            "people/c1",
            body={"etag": "e1", "names": [{"givenName": "Ann"}]},
            update_fields=["names", "phoneNumbers"],
        )
    )
    method, uri, body = http.sent[-1]
    assert method == "PATCH"
    assert "/v1/people/c1:updateContact" in uri
    assert "updatePersonFields=names%2CphoneNumbers" in uri
    assert json.loads(body)["etag"] == "e1"


def test_contacts_delete_maps_not_found() -> None:
    http = HttpMockSequence(
        [_refresh(200, _TOKEN), _refresh(404, {"error": {"code": 404, "message": "nf"}})]
    )
    client = GoogleWorkspaceClient(http_factory=lambda: http)
    with pytest.raises(GoogleNotFoundError):
        asyncio.run(client.contacts_delete(CREDENTIALS, "people/c1"))
