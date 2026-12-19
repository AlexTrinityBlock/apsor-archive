"""Root's Google OAuth client: read, save after a credential test, and delete.

The secret is encrypted with the deployment's secret cipher and never
returned. Saving first proves the client id and secret against Google's token
endpoint (a made-up authorization code must be refused as ``invalid_grant``,
not ``invalid_client``), with no database session open during that call.
"""

from app.module.connector.domain.google_domain import (
    PROVIDER_GOOGLE,
    OAuthClientConfig,
    RedirectUriError,
    validate_redirect_uri,
)
from app.module.connector.exception.domain_error import (
    GoogleClientSecretRequiredError,
    GoogleClientTestFailedError,
    GoogleRedirectUriInvalidError,
    GoogleUnreachableError,
)
from app.module.connector.protocol.connector_protocol import (
    ConnectorScopeProtocol,
    GoogleOAuthProtocol,
    SecretBoxProtocol,
    StoredClient,
)
from app.module.connector.schema.connector_schema import (
    GoogleClientSchema,
    GoogleClientUpdateSchema,
    GoogleSignInStatusSchema,
)
from app.shared.time import utcnow


def _schema(stored: StoredClient | None) -> GoogleClientSchema:
    if stored is None:
        return GoogleClientSchema(configured=False)
    return GoogleClientSchema(
        configured=True,
        client_id=stored.client_id,
        redirect_uri=stored.redirect_uri,
        enabled=stored.enabled,
        has_secret=bool(stored.client_secret_encrypted),
        verified_at=stored.verified_at,
        updated_at=stored.updated_at,
    )


class GoogleClientService:
    def __init__(
        self,
        *,
        scope: ConnectorScopeProtocol,
        oauth: GoogleOAuthProtocol,
        secrets: SecretBoxProtocol,
    ) -> None:
        self.scope = scope
        self.oauth = oauth
        self.secrets = secrets

    async def get(self, *, user_id: int, role: str) -> GoogleClientSchema:
        async with self.scope.user(user_id, role) as repository:
            return _schema(await repository.get_client(PROVIDER_GOOGLE))

    async def save(
        self, payload: GoogleClientUpdateSchema, *, user_id: int, role: str
    ) -> GoogleClientSchema:
        try:
            redirect_uri = validate_redirect_uri(payload.redirect_uri)
        except RedirectUriError as exc:
            raise GoogleRedirectUriInvalidError(str(exc)) from None
        async with self.scope.user(user_id, role) as repository:
            stored = await repository.get_client(PROVIDER_GOOGLE)
        secret = (payload.client_secret or "").strip()
        if not secret:
            if stored is None:
                raise GoogleClientSecretRequiredError()
            secret = self.secrets.decrypt(stored.client_secret_encrypted)
        outcome = await self.oauth.test_client(
            OAuthClientConfig(
                client_id=payload.client_id,
                client_secret=secret,
                redirect_uri=redirect_uri,
            )
        )
        if outcome == "unreachable":
            raise GoogleUnreachableError()
        if outcome != "valid":
            raise GoogleClientTestFailedError()
        async with self.scope.user(user_id, role) as repository:
            saved = await repository.upsert_client(
                PROVIDER_GOOGLE,
                client_id=payload.client_id,
                client_secret_encrypted=self.secrets.encrypt(secret),
                redirect_uri=redirect_uri,
                enabled=payload.enabled,
                verified_at=utcnow(),
            )
        return _schema(saved)

    async def delete(self, *, user_id: int, role: str) -> None:
        """Remove the client. Linked accounts stay, but nothing can use them until
        a client is configured again."""
        async with self.scope.user(user_id, role) as repository:
            await repository.delete_client(PROVIDER_GOOGLE)

    async def sign_in_status(self) -> GoogleSignInStatusSchema:
        async with self.scope.public() as repository:
            stored = await repository.get_client(PROVIDER_GOOGLE)
        return GoogleSignInStatusSchema(enabled=stored is not None and stored.enabled)


__all__ = ["GoogleClientService"]
