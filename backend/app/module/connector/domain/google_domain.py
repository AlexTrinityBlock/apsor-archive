"""Pure rules of the Google connector: scopes, redirect URIs, and redirects.

The redirect URI is computed by the root's browser (``location.origin`` plus
the fixed callback path), so the server only checks its shape. After the
callback the browser is sent to one of a few fixed internal paths; an error
code is always one of ``REDIRECT_ERROR_CODES``, never text that came from
Google or from the query string, so the callback is never an open redirect.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from urllib.parse import urlencode, urlsplit

PROVIDER_GOOGLE = "google"

SCOPE_OPENID = "openid"
SCOPE_EMAIL = "email"
# Google reports the ``email`` scope under its full URI in a token response.
SCOPE_EMAIL_URI = "https://www.googleapis.com/auth/userinfo.email"
SCOPE_GMAIL = "https://www.googleapis.com/auth/gmail.modify"
SCOPE_CALENDAR = "https://www.googleapis.com/auth/calendar.events"
# Google Contacts through the People API, read and write (archive-tools-v47).
# A connection made before it was asked for lacks it: Gmail and Calendar keep
# working, and the contacts tools are withheld until the person reconnects.
SCOPE_CONTACTS = "https://www.googleapis.com/auth/contacts"
# Linking asks for everything the agent tools need, once; a reconnect asks
# again with include_granted_scopes, so earlier grants are kept.
LINK_SCOPES: tuple[str, ...] = (
    SCOPE_OPENID,
    SCOPE_EMAIL,
    SCOPE_GMAIL,
    SCOPE_CALENDAR,
    SCOPE_CONTACTS,
)
# Signing in asks only who the person is (incremental authorization).
LOGIN_SCOPES: tuple[str, ...] = (SCOPE_OPENID, SCOPE_EMAIL)

CALLBACK_PATH = "/api/v1/connectors/google/callback"
STATE_TTL = timedelta(minutes=10)
# Pending rows this old (consumed or expired) are removed opportunistically.
STATE_RETENTION = timedelta(hours=1)
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

Purpose = Literal["link", "login"]
PURPOSE_LINK: Purpose = "link"
PURPOSE_LOGIN: Purpose = "login"

CONNECTION_ACTIVE = "active"
CONNECTION_REVOKED = "revoked"
CONNECTION_ERROR = "error"

# Every code the callback may put in a redirect. The frontend maps each to a
# plain-language line.
REDIRECT_ERROR_CODES = frozenset(
    {
        "google_access_denied",
        "google_account_disabled",
        "google_account_in_use",
        "google_exchange_failed",
        "google_id_token_invalid",
        "google_no_refresh_token",
        "google_not_configured",
        "google_not_linked",
        "google_session_mismatch",
        "google_sign_in_throttled",
        "google_state_invalid",
        "google_unreachable",
    }
)
FALLBACK_ERROR_CODE = "google_exchange_failed"

CONNECTORS_PATH = "/connectors"
LOGIN_PATH = "/login"
HOME_PATH = "/"


class RedirectUriError(ValueError):
    """The redirect URI is not this deployment's Google callback URL."""


def validate_redirect_uri(value: str) -> str:
    """Return the redirect URI if it is an https (or loopback http) callback URL.

    The path must be exactly ``CALLBACK_PATH``; a query, a fragment, and
    credentials in the authority are refused.
    """
    uri = value.strip()
    if not uri or len(uri) > 2048:
        raise RedirectUriError("The redirect URI must be 1 to 2048 characters.")
    try:
        parts = urlsplit(uri)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError as exc:
        raise RedirectUriError("The redirect URI is not a valid URL.") from exc
    if not host:
        raise RedirectUriError("The redirect URI needs a host name.")
    if parts.username is not None or parts.password is not None:
        raise RedirectUriError("The redirect URI must not contain credentials.")
    if parts.scheme == "http":
        if host.lower() not in LOOPBACK_HOSTS:
            raise RedirectUriError("Use https; plain http is allowed only for localhost.")
    elif parts.scheme != "https":
        raise RedirectUriError("The redirect URI must use https.")
    if parts.path != CALLBACK_PATH:
        raise RedirectUriError(f"The redirect URI path must be exactly {CALLBACK_PATH}.")
    if parts.query or parts.fragment or uri.endswith(("?", "#")):
        raise RedirectUriError("The redirect URI must not have a query or a fragment.")
    return uri


def canonical_scopes(scopes: Iterable[str]) -> list[str]:
    """Sorted, de-duplicated scopes with Google's ``email`` alias folded in."""
    result: set[str] = set()
    for scope in scopes:
        item = scope.strip()
        if not item:
            continue
        result.add(SCOPE_EMAIL if item == SCOPE_EMAIL_URI else item)
    return sorted(result)


def scopes_from_response(scope: object, requested: Iterable[str]) -> list[str]:
    """The scopes a token response granted (the requested ones when it omits them)."""
    if isinstance(scope, str):
        return canonical_scopes(scope.split())
    if isinstance(scope, list | tuple):
        return canonical_scopes(str(item) for item in scope)
    return canonical_scopes(requested)


def has_scope(granted: Iterable[str], scope: str) -> bool:
    return scope in set(canonical_scopes(granted))


def redirect_code(code: str) -> str:
    """An allowed redirect code; anything else becomes the generic one."""
    return code if code in REDIRECT_ERROR_CODES else FALLBACK_ERROR_CODE


def linked_redirect() -> str:
    return f"{CONNECTORS_PATH}?{urlencode({'google': 'linked'})}"


def error_redirect(purpose: Purpose | None, code: str) -> str:
    """The fixed page an error returns to: Connectors for a link, else sign-in."""
    path = CONNECTORS_PATH if purpose == PURPOSE_LINK else LOGIN_PATH
    if purpose == PURPOSE_LOGIN and code == "google_not_linked":
        return f"{LOGIN_PATH}?{urlencode({'google': 'not_linked'})}"
    return f"{path}?{urlencode({'google': 'error', 'code': redirect_code(code)})}"


@dataclass(frozen=True)
class OAuthClientConfig:
    """The decrypted OAuth client a flow runs with."""

    client_id: str
    client_secret: str
    redirect_uri: str


@dataclass(frozen=True)
class GoogleTokenGrant:
    """What the token endpoint returned for an authorization code."""

    id_token: str | None
    refresh_token: str | None
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class GoogleCredentials:
    """The refresh token and client one account's API calls are made with."""

    refresh_token: str
    client_id: str
    client_secret: str
    scopes: tuple[str, ...]


__all__ = [
    "CALLBACK_PATH",
    "CONNECTION_ACTIVE",
    "CONNECTION_ERROR",
    "CONNECTION_REVOKED",
    "HOME_PATH",
    "LINK_SCOPES",
    "LOGIN_SCOPES",
    "PROVIDER_GOOGLE",
    "PURPOSE_LINK",
    "PURPOSE_LOGIN",
    "REDIRECT_ERROR_CODES",
    "SCOPE_CALENDAR",
    "SCOPE_CONTACTS",
    "SCOPE_EMAIL",
    "SCOPE_GMAIL",
    "SCOPE_OPENID",
    "STATE_RETENTION",
    "STATE_TTL",
    "GoogleCredentials",
    "GoogleTokenGrant",
    "OAuthClientConfig",
    "Purpose",
    "RedirectUriError",
    "canonical_scopes",
    "error_redirect",
    "has_scope",
    "linked_redirect",
    "redirect_code",
    "scopes_from_response",
    "validate_redirect_uri",
]
