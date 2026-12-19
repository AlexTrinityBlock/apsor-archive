"""Google OAuth 2.0 through the official ``google-auth-oauthlib`` and ``google-auth``.

* The authorization URL and the code exchange use
  ``google_auth_oauthlib.flow.Flow`` (PKCE S256 with our own verifier, which
  the callback restores from the stored state).
* The ID token is verified with ``google.oauth2.id_token.verify_oauth2_token``
  (signature against Google's certificates, audience, issuer, expiry).
* Revocation posts the token to Google's revoke endpoint through
  ``google.auth.transport.requests.Request``; neither library has a revoke
  helper.

The libraries are synchronous, so every network call runs in
``asyncio.to_thread`` with a timeout. Tokens, codes, and secrets are never
logged; failures are reported by exception type only.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

import requests
from google.auth import exceptions as google_auth_exceptions
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token as google_id_token
from google_auth_oauthlib.flow import Flow
from oauthlib.oauth2.rfc6749 import errors as oauth_errors

from app.module.connector.domain.google_domain import (
    GoogleTokenGrant,
    OAuthClientConfig,
    scopes_from_response,
)
from app.module.connector.exception.domain_error import (
    GoogleExchangeFailedError,
    GoogleIdTokenInvalidError,
    GoogleUnreachableError,
)
from app.module.connector.protocol.connector_protocol import ClientTestOutcome

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
# A public endpoint, not a credential.
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"  # nosec B105
GOOGLE_REVOKE_URI = "https://oauth2.googleapis.com/revoke"
TOKEN_TIMEOUT_SECONDS = 15.0
CERTS_TIMEOUT_SECONDS = 10.0
REVOKE_TIMEOUT_SECONDS = 10.0
# Allowed clock difference when checking the ID token's iat/exp.
ID_TOKEN_CLOCK_SKEW_SECONDS = 10
# An authorization code that can never be valid. Google answers invalid_grant
# for it when the client id and secret are right, invalid_client otherwise.
CREDENTIAL_TEST_CODE = "apsor-credential-test-not-a-real-code"

SessionSetup = Callable[[requests.Session], None]


class _TimedRequest(GoogleAuthRequest):
    """google-auth's requests transport with a bounded default timeout."""

    def __init__(self, session: requests.Session, timeout: float) -> None:
        super().__init__(session=session)
        self._timeout = timeout

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: Any = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> Any:
        return super().__call__(
            url,
            method=method,
            body=body,
            headers=headers,
            timeout=timeout if timeout is not None else self._timeout,
            **kwargs,
        )


class GoogleOAuthClient:
    """The production ``GoogleOAuthProtocol``.

    ``session_setup`` runs on every ``requests.Session`` this adapter creates;
    tests use it to mount an offline transport, so no test reaches Google.
    """

    def __init__(self, *, session_setup: SessionSetup | None = None) -> None:
        self._session_setup = session_setup

    def _session(self, session: requests.Session | None = None) -> requests.Session:
        session = session if session is not None else requests.Session()
        # Google's token and revoke endpoints answer directly; never follow.
        session.max_redirects = 0
        session.trust_env = False
        if self._session_setup is not None:
            self._session_setup(session)
        return session

    def _flow(
        self,
        client: OAuthClientConfig,
        *,
        scopes: Sequence[str] | None,
        code_verifier: str | None,
    ) -> Flow:
        config = {
            "web": {
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "auth_uri": GOOGLE_AUTH_URI,
                "token_uri": GOOGLE_TOKEN_URI,
                "redirect_uris": [client.redirect_uri],
            }
        }
        # No scopes on the exchange flow: Google may report more scopes than
        # were asked for (include_granted_scopes), and the flow would treat
        # that as an error. The granted scopes are read from the response.
        flow = Flow.from_client_config(
            config,
            scopes=list(scopes) if scopes else None,
            redirect_uri=client.redirect_uri,
            code_verifier=code_verifier,
            autogenerate_code_verifier=False,
        )
        self._session(flow.oauth2session)
        return flow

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
        flow = self._flow(client, scopes=scopes, code_verifier=code_verifier)
        url, _ = flow.authorization_url(state=state, nonce=nonce, **dict(extra))
        return str(url)

    async def exchange_code(
        self, client: OAuthClientConfig, *, code: str, code_verifier: str
    ) -> GoogleTokenGrant:
        def run() -> dict[str, Any]:
            flow = self._flow(client, scopes=None, code_verifier=code_verifier)
            return dict(flow.fetch_token(code=code, timeout=TOKEN_TIMEOUT_SECONDS))

        try:
            token = await asyncio.to_thread(run)
        except oauth_errors.OAuth2Error as exc:
            logger.warning("google code exchange refused: %s", type(exc).__name__)
            raise GoogleExchangeFailedError() from None
        except (requests.RequestException, OSError) as exc:
            logger.warning("google code exchange unreachable: %s", type(exc).__name__)
            raise GoogleUnreachableError() from None
        id_token_value = token.get("id_token")
        refresh_token = token.get("refresh_token")
        return GoogleTokenGrant(
            id_token=id_token_value if isinstance(id_token_value, str) else None,
            refresh_token=refresh_token if isinstance(refresh_token, str) else None,
            scopes=tuple(scopes_from_response(token.get("scope"), ())),
        )

    async def verify_id_token(self, client: OAuthClientConfig, token: str) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            request = _TimedRequest(self._session(), CERTS_TIMEOUT_SECONDS)
            claims = google_id_token.verify_oauth2_token(
                token,
                request,
                audience=client.client_id,
                clock_skew_in_seconds=ID_TOKEN_CLOCK_SKEW_SECONDS,
            )
            return dict(claims)

        try:
            return await asyncio.to_thread(run)
        except google_auth_exceptions.TransportError as exc:
            logger.warning("google certificates unreachable: %s", type(exc).__name__)
            raise GoogleUnreachableError() from None
        except (ValueError, google_auth_exceptions.GoogleAuthError) as exc:
            logger.warning("google id token refused: %s", type(exc).__name__)
            raise GoogleIdTokenInvalidError() from None

    async def test_client(self, client: OAuthClientConfig) -> ClientTestOutcome:
        """Exchange a code that cannot exist: invalid_grant proves the client works."""

        def run() -> None:
            flow = self._flow(client, scopes=None, code_verifier=None)
            flow.fetch_token(code=CREDENTIAL_TEST_CODE, timeout=TOKEN_TIMEOUT_SECONDS)

        try:
            await asyncio.to_thread(run)
        except oauth_errors.InvalidGrantError:
            return "valid"
        except oauth_errors.MissingTokenError:
            # Not an OAuth error document (an outage page): nothing was learned.
            return "unreachable"
        except oauth_errors.OAuth2Error as exc:
            logger.info("google client test refused: %s", type(exc).__name__)
            return "invalid"
        except (requests.RequestException, OSError) as exc:
            logger.warning("google client test unreachable: %s", type(exc).__name__)
            return "unreachable"
        # A token for a made-up code would be a broken endpoint; never trust it.
        return "invalid"

    async def revoke(self, token: str) -> bool:
        """Best effort: whether Google confirmed the revocation."""

        def run() -> bool:
            request = _TimedRequest(self._session(), REVOKE_TIMEOUT_SECONDS)
            response = request(
                GOOGLE_REVOKE_URI,
                method="POST",
                body=urlencode({"token": token}),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            return int(response.status) == 200

        try:
            return await asyncio.to_thread(run)
        except Exception as exc:
            logger.warning("google token revoke failed: %s", type(exc).__name__)
            return False


__all__ = ["GOOGLE_TOKEN_URI", "GoogleOAuthClient"]
