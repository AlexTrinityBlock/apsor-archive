"""Domain errors of the connector slice.

Every error carries one stable machine-readable ``code`` and an HTTP status.
Messages are safe to show to the person and to the agent: they never contain
a token, a client secret, an authorization code, or a raw Google response.
Agent tool errors explain what happened and what the person can do, because
tool descriptions never name error codes.
"""

from typing import ClassVar


class ConnectorError(Exception):
    """Base class for every connector failure."""

    code: ClassVar[str] = "connector_error"
    status: ClassVar[int] = 422

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or self.default_detail())

    @classmethod
    def default_detail(cls) -> str:
        return "The connector request failed."


# -- root-managed client ------------------------------------------------------


class GoogleNotConfiguredError(ConnectorError):
    code = "google_not_configured"
    status = 409

    @classmethod
    def default_detail(cls) -> str:
        return "Google is not set up on this archive yet. Ask the administrator to set it up."


class GoogleClientTestFailedError(ConnectorError):
    code = "google_client_test_failed"
    status = 422

    @classmethod
    def default_detail(cls) -> str:
        return (
            "Google did not accept this client ID and secret. Check that both were "
            "copied from the same OAuth client of type Web application."
        )


class GoogleRedirectUriInvalidError(ConnectorError):
    code = "google_redirect_uri_invalid"
    status = 422


class GoogleClientSecretRequiredError(ConnectorError):
    code = "google_client_secret_required"
    status = 422

    @classmethod
    def default_detail(cls) -> str:
        return "Enter the client secret."


class GoogleUnreachableError(ConnectorError):
    code = "google_unreachable"
    status = 502

    @classmethod
    def default_detail(cls) -> str:
        return "Google could not be reached just now. Try again in a moment."


# -- per-account connection ----------------------------------------------------


class GoogleLinkImpersonationError(ConnectorError):
    code = "google_link_impersonation_forbidden"
    status = 403

    @classmethod
    def default_detail(cls) -> str:
        return "A Google account cannot be linked while acting as another account."


class GoogleSignInThrottledError(ConnectorError):
    code = "google_sign_in_throttled"
    status = 429

    @classmethod
    def default_detail(cls) -> str:
        return "Too many sign-in attempts. Wait a few minutes and try again."


class GoogleCallbackError(ConnectorError):
    """A failed callback; the router turns it into a fixed redirect, never a body."""

    code = "google_exchange_failed"
    status = 400


class GoogleStateInvalidError(GoogleCallbackError):
    code = "google_state_invalid"


class GoogleAccessDeniedError(GoogleCallbackError):
    code = "google_access_denied"


class GoogleExchangeFailedError(GoogleCallbackError):
    code = "google_exchange_failed"


class GoogleIdTokenInvalidError(GoogleCallbackError):
    code = "google_id_token_invalid"


class GoogleAccountInUseError(GoogleCallbackError):
    code = "google_account_in_use"


class GoogleNotLinkedError(GoogleCallbackError):
    code = "google_not_linked"


class GoogleAccountDisabledError(GoogleCallbackError):
    code = "google_account_disabled"


class GoogleRootPasswordOnlyError(GoogleCallbackError):
    code = "google_root_password_only"


class GoogleSessionMismatchError(GoogleCallbackError):
    code = "google_session_mismatch"


class GoogleNoRefreshTokenError(GoogleCallbackError):
    code = "google_no_refresh_token"


# -- agent tool errors ---------------------------------------------------------


class GoogleNotConnectedError(ConnectorError):
    code = "google_not_connected"
    status = 404

    @classmethod
    def default_detail(cls) -> str:
        return (
            "No Google account is connected to this archive account. The person can "
            "connect one on the Connectors page."
        )


class GoogleReconnectNeededError(ConnectorError):
    code = "google_reconnect_needed"
    status = 409

    @classmethod
    def default_detail(cls) -> str:
        return (
            "The Google connection needs to be reconnected. Ask the person to reconnect "
            "Google on the Connectors page; until then Gmail and Calendar cannot be used."
        )


class GoogleTokenRevokedError(ConnectorError):
    code = "google_token_revoked"
    status = 409

    @classmethod
    def default_detail(cls) -> str:
        return (
            "Google no longer accepts this account's connection (access was revoked or "
            "expired). Ask the person to reconnect Google on the Connectors page; until "
            "then Gmail and Calendar cannot be used."
        )


class GoogleScopeMissingError(ConnectorError):
    code = "google_scope_missing"
    status = 403

    @classmethod
    def default_detail(cls) -> str:
        return (
            "The person did not grant this permission when connecting Google. They can "
            "reconnect Google on the Connectors page and allow Gmail and Calendar access."
        )


class GoogleNotFoundError(ConnectorError):
    code = "google_not_found"
    status = 404

    @classmethod
    def default_detail(cls) -> str:
        return "Google has no such item: check the id, which must come from an earlier result."


class GoogleInvalidRequestError(ConnectorError):
    code = "google_invalid_request"
    status = 422


class GoogleApiError(ConnectorError):
    code = "google_api_error"
    status = 502

    def __init__(self, detail: str | None = None, *, http_status: int | None = None) -> None:
        super().__init__(detail)
        self.http_status = http_status

    @classmethod
    def default_detail(cls) -> str:
        return "Google refused the request. Do not repeat the identical call."


ALL_ERRORS: tuple[type[ConnectorError], ...] = (
    GoogleNotConfiguredError,
    GoogleClientTestFailedError,
    GoogleRedirectUriInvalidError,
    GoogleClientSecretRequiredError,
    GoogleUnreachableError,
    GoogleLinkImpersonationError,
    GoogleSignInThrottledError,
    GoogleCallbackError,
    GoogleStateInvalidError,
    GoogleAccessDeniedError,
    GoogleExchangeFailedError,
    GoogleIdTokenInvalidError,
    GoogleAccountInUseError,
    GoogleNotLinkedError,
    GoogleAccountDisabledError,
    GoogleRootPasswordOnlyError,
    GoogleSessionMismatchError,
    GoogleNoRefreshTokenError,
    GoogleNotConnectedError,
    GoogleReconnectNeededError,
    GoogleTokenRevokedError,
    GoogleScopeMissingError,
    GoogleNotFoundError,
    GoogleInvalidRequestError,
    GoogleApiError,
)

__all__ = [
    "ALL_ERRORS",
    "ConnectorError",
    "GoogleAccessDeniedError",
    "GoogleAccountDisabledError",
    "GoogleAccountInUseError",
    "GoogleApiError",
    "GoogleCallbackError",
    "GoogleClientSecretRequiredError",
    "GoogleClientTestFailedError",
    "GoogleExchangeFailedError",
    "GoogleIdTokenInvalidError",
    "GoogleInvalidRequestError",
    "GoogleLinkImpersonationError",
    "GoogleNoRefreshTokenError",
    "GoogleNotConfiguredError",
    "GoogleNotConnectedError",
    "GoogleNotFoundError",
    "GoogleNotLinkedError",
    "GoogleReconnectNeededError",
    "GoogleRedirectUriInvalidError",
    "GoogleRootPasswordOnlyError",
    "GoogleScopeMissingError",
    "GoogleSessionMismatchError",
    "GoogleSignInThrottledError",
    "GoogleStateInvalidError",
    "GoogleTokenRevokedError",
    "GoogleUnreachableError",
]
