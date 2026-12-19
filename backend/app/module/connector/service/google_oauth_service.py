"""Link a Google account, and sign in with one.

Both flows are the authorization code flow with PKCE (S256), a ``state``,
and a ``nonce``. The pending request is stored server-side (the SHA-256 of the
state, the encrypted verifier, the nonce, the purpose, and for a link the
account) for ten minutes and is consumed by exactly one callback. The browser
that started the flow also holds the state in a short-lived HttpOnly cookie,
and the callback requires both to match, so a callback URL cannot be replayed
into another browser (login CSRF).

The callback never answers with a body: it redirects to a fixed internal path
with an allowlisted code (``google_domain.error_redirect``).
"""

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass

from app.module.connector.domain.google_domain import (
    HOME_PATH,
    LINK_SCOPES,
    LOGIN_SCOPES,
    PROVIDER_GOOGLE,
    PURPOSE_LINK,
    PURPOSE_LOGIN,
    STATE_RETENTION,
    STATE_TTL,
    GoogleTokenGrant,
    OAuthClientConfig,
    Purpose,
    canonical_scopes,
    error_redirect,
    linked_redirect,
)
from app.module.connector.exception.domain_error import (
    ConnectorError,
    GoogleAccessDeniedError,
    GoogleAccountInUseError,
    GoogleExchangeFailedError,
    GoogleIdTokenInvalidError,
    GoogleLinkImpersonationError,
    GoogleNoRefreshTokenError,
    GoogleNotConfiguredError,
    GoogleNotLinkedError,
    GoogleSessionMismatchError,
    GoogleSignInThrottledError,
    GoogleStateInvalidError,
)
from app.module.connector.protocol.connector_protocol import (
    ConnectorScopeProtocol,
    GoogleOAuthProtocol,
    PendingState,
    SecretBoxProtocol,
    SessionIssuerProtocol,
    SignInThrottleProtocol,
)
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

STATE_BYTES = 32
VERIFIER_BYTES = 64
NONCE_BYTES = 24


def state_hash(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuthorizationStart:
    """Where to send the browser, and the state its binding cookie carries."""

    authorization_url: str
    state: str


@dataclass(frozen=True)
class CallbackOutcome:
    """The fixed internal path to redirect to, and a new session for a sign-in."""

    redirect_to: str
    session_token: str | None = None


class GoogleOAuthService:
    def __init__(
        self,
        *,
        scope: ConnectorScopeProtocol,
        oauth: GoogleOAuthProtocol,
        secrets_box: SecretBoxProtocol,
        sessions: SessionIssuerProtocol,
        throttle: SignInThrottleProtocol,
    ) -> None:
        self.scope = scope
        self.oauth = oauth
        self.secrets = secrets_box
        self.sessions = sessions
        self.throttle = throttle

    async def _client(self) -> OAuthClientConfig:
        async with self.scope.public() as repository:
            stored = await repository.get_client(PROVIDER_GOOGLE)
        if stored is None or not stored.enabled:
            raise GoogleNotConfiguredError()
        try:
            secret = self.secrets.decrypt(stored.client_secret_encrypted)
        except Exception:
            logger.warning("the stored google client secret cannot be decrypted")
            raise GoogleNotConfiguredError() from None
        return OAuthClientConfig(
            client_id=stored.client_id,
            client_secret=secret,
            redirect_uri=stored.redirect_uri,
        )

    async def _start(
        self,
        *,
        purpose: Purpose,
        user_id: int | None,
        role: str | None,
        scopes: tuple[str, ...],
        extra: dict[str, str],
    ) -> AuthorizationStart:
        client = await self._client()
        state = secrets.token_urlsafe(STATE_BYTES)
        verifier = secrets.token_urlsafe(VERIFIER_BYTES)
        nonce = secrets.token_urlsafe(NONCE_BYTES)
        now = utcnow()
        scope = (
            self.scope.user(user_id, role)
            if user_id is not None and role is not None
            else self.scope.public()
        )
        async with scope as repository:
            await repository.delete_stale_states(before=now - STATE_RETENTION)
            await repository.add_state(
                state_hash=state_hash(state),
                provider=PROVIDER_GOOGLE,
                purpose=purpose,
                user_id=user_id,
                code_verifier_encrypted=self.secrets.encrypt(verifier),
                nonce=nonce,
                expires_at=now + STATE_TTL,
            )
        url = self.oauth.authorization_url(
            client,
            scopes=scopes,
            state=state,
            code_verifier=verifier,
            nonce=nonce,
            extra=extra,
        )
        return AuthorizationStart(authorization_url=url, state=state)

    async def start_link(
        self, *, user_id: int, role: str, impersonating: bool
    ) -> AuthorizationStart:
        """Ask for every scope the agent tools need, with a refresh token."""
        if impersonating:
            raise GoogleLinkImpersonationError()
        async with self.scope.user(user_id, role) as repository:
            existing = await repository.get_connection(user_id, PROVIDER_GOOGLE)
        extra = {
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
        if existing is not None and existing.account_label:
            extra["login_hint"] = existing.account_label
        return await self._start(
            purpose=PURPOSE_LINK,
            user_id=user_id,
            role=role,
            scopes=LINK_SCOPES,
            extra=extra,
        )

    async def start_login(self, *, remote_address: str) -> AuthorizationStart:
        """Ask only who the person is; no refresh token is requested."""
        if not await self.throttle.acquire(remote_address):
            raise GoogleSignInThrottledError()
        return await self._start(
            purpose=PURPOSE_LOGIN,
            user_id=None,
            role=None,
            scopes=LOGIN_SCOPES,
            extra={"access_type": "online", "prompt": "select_account"},
        )

    async def callback(
        self,
        *,
        state: str | None,
        code: str | None,
        error: str | None,
        binding: str | None,
        session_token: str | None,
        remote_address: str,
    ) -> CallbackOutcome:
        """Finish a link or a sign-in; every failure is a fixed redirect."""
        purpose: Purpose | None = None
        try:
            if not state:
                raise GoogleStateInvalidError()
            async with self.scope.public() as repository:
                pending = await repository.consume_state(
                    state_hash(state), PROVIDER_GOOGLE, now=utcnow()
                )
            if pending is None:
                raise GoogleStateInvalidError()
            purpose = pending.purpose
            # The state is spent either way; only the browser that started
            # the flow may finish it.
            if not binding or not hmac.compare_digest(binding, state):
                raise GoogleStateInvalidError()
            if error:
                raise GoogleAccessDeniedError()
            if not code:
                raise GoogleExchangeFailedError()
            return await self._finish(pending, code, session_token, remote_address)
        except ConnectorError as exc:
            logger.info("google callback refused purpose=%s code=%s", purpose, exc.code)
            return CallbackOutcome(redirect_to=error_redirect(purpose, exc.code))
        except Exception:
            logger.exception("google callback failed purpose=%s", purpose)
            return CallbackOutcome(redirect_to=error_redirect(purpose, "google_exchange_failed"))

    async def _finish(
        self,
        pending: PendingState,
        code: str,
        session_token: str | None,
        remote_address: str,
    ) -> CallbackOutcome:
        client = await self._client()
        verifier = self.secrets.decrypt(pending.code_verifier_encrypted)
        grant = await self.oauth.exchange_code(client, code=code, code_verifier=verifier)
        try:
            if not grant.id_token:
                raise GoogleIdTokenInvalidError()
            claims = await self.oauth.verify_id_token(client, grant.id_token)
            nonce = claims.get("nonce")
            if not isinstance(nonce, str) or not hmac.compare_digest(nonce, pending.nonce):
                raise GoogleIdTokenInvalidError()
            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject or len(subject) > 255:
                raise GoogleIdTokenInvalidError()
            email = claims.get("email")
            label = email[:320] if isinstance(email, str) else ""
            if pending.purpose == PURPOSE_LINK:
                return await self._finish_link(pending, grant, subject, label, session_token)
        except ConnectorError:
            # A refresh token this flow will not keep is handed back to Google.
            if grant.refresh_token:
                await self.oauth.revoke(grant.refresh_token)
            raise
        return await self._finish_login(subject, remote_address)

    async def _finish_link(
        self,
        pending: PendingState,
        grant: GoogleTokenGrant,
        subject: str,
        label: str,
        session_token: str | None,
    ) -> CallbackOutcome:
        current = await self.sessions.current(session_token)
        if current is None or current.user_id != pending.user_id or current.impersonating:
            raise GoogleSessionMismatchError()
        replaced: str | None = None
        async with self.scope.user(current.user_id, current.role) as repository:
            owner = await repository.identity_owner(PROVIDER_GOOGLE, subject)
            if owner is not None and owner != current.user_id:
                raise GoogleAccountInUseError()
            existing = await repository.get_connection(current.user_id, PROVIDER_GOOGLE)
            if grant.refresh_token:
                token_encrypted = self.secrets.encrypt(grant.refresh_token)
            elif (
                existing is not None
                and existing.external_account_id == subject
                and existing.refresh_token_encrypted
            ):
                token_encrypted = existing.refresh_token_encrypted
            else:
                raise GoogleNoRefreshTokenError()
            # Revoking a token ends the whole grant of that Google account, so
            # the old token is handed back only when another Google account
            # replaces it; a relink of the same account must keep its new grant.
            if (
                existing is not None
                and existing.refresh_token_encrypted
                and existing.external_account_id != subject
            ):
                replaced = existing.refresh_token_encrypted
            await repository.save_connection(
                current.user_id,
                PROVIDER_GOOGLE,
                external_account_id=subject,
                account_label=label,
                scopes=canonical_scopes(grant.scopes or LINK_SCOPES),
                refresh_token_encrypted=token_encrypted,
                now=utcnow(),
            )
            await repository.save_identity(current.user_id, PROVIDER_GOOGLE, subject)
        if replaced is not None:
            await self._revoke_encrypted(replaced)
        return CallbackOutcome(redirect_to=linked_redirect())

    async def _finish_login(self, subject: str, remote_address: str) -> CallbackOutcome:
        async with self.scope.public() as repository:
            owner = await repository.identity_owner(PROVIDER_GOOGLE, subject)
        if owner is None:
            raise GoogleNotLinkedError()
        token = await self.sessions.sign_in(owner)
        await self.throttle.clear(remote_address)
        return CallbackOutcome(redirect_to=HOME_PATH, session_token=token)

    async def _revoke_encrypted(self, token_encrypted: str) -> None:
        try:
            token = self.secrets.decrypt(token_encrypted)
        except Exception:
            return
        await self.oauth.revoke(token)


__all__ = ["AuthorizationStart", "CallbackOutcome", "GoogleOAuthService", "state_hash"]
