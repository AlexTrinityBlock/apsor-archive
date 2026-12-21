"""The signed-in account's connections: list them, and disconnect Google.

Disconnecting removes the connection and the sign-in identity in one
transaction, then asks Google to revoke the refresh token. Revocation is best
effort: the token is gone from the archive either way.
"""

import logging

from app.module.connector.domain.google_domain import (
    PROVIDER_GOOGLE,
    SCOPE_CALENDAR,
    SCOPE_CONTACTS,
    SCOPE_GMAIL,
    has_scope,
)
from app.module.connector.protocol.connector_protocol import (
    ConnectorScopeProtocol,
    GoogleOAuthProtocol,
    SecretBoxProtocol,
    StoredConnection,
)
from app.module.connector.schema.connector_schema import (
    ConnectorConnectionSchema,
    ConnectorListSchema,
)

logger = logging.getLogger(__name__)


def _schema(connection: StoredConnection) -> ConnectorConnectionSchema:
    return ConnectorConnectionSchema(
        provider="google",
        account_label=connection.account_label,
        scopes=list(connection.scopes),
        status=connection.status,  # type: ignore[arg-type]
        last_error_code=connection.last_error_code,
        connected_at=connection.connected_at,
        gmail_enabled=has_scope(connection.scopes, SCOPE_GMAIL),
        calendar_enabled=has_scope(connection.scopes, SCOPE_CALENDAR),
        contacts_enabled=has_scope(connection.scopes, SCOPE_CONTACTS),
    )


class ConnectionService:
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

    async def list(self, *, user_id: int, role: str) -> ConnectorListSchema:
        async with self.scope.user(user_id, role) as repository:
            client = await repository.get_client(PROVIDER_GOOGLE)
            connections = await repository.list_connections(user_id)
        return ConnectorListSchema(
            google_configured=client is not None and client.enabled,
            connections=[_schema(item) for item in connections],
        )

    async def disconnect_google(self, *, user_id: int, role: str) -> None:
        """Forget the Google account; idempotent."""
        async with self.scope.user(user_id, role) as repository:
            connection = await repository.get_connection(user_id, PROVIDER_GOOGLE)
            await repository.delete_connection(user_id, PROVIDER_GOOGLE)
            await repository.delete_identity(user_id, PROVIDER_GOOGLE)
        if connection is None or not connection.refresh_token_encrypted:
            return
        try:
            token = self.secrets.decrypt(connection.refresh_token_encrypted)
        except Exception:
            logger.warning("a disconnected google token could not be decrypted to revoke")
            return
        if not await self.oauth.revoke(token):
            logger.info("google did not confirm a token revocation on disconnect")


__all__ = ["ConnectionService"]
