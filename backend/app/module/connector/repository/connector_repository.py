"""SQL for connectors. Row-level security decides what each transaction may touch.

``connector_oauth_client`` is read-all/root-write and ``connector_connection``
owner-only; ``auth_identity`` and ``connector_oauth_state`` are outside RLS
like the other sign-in tables, so every method that touches them names the
account or the state hash explicitly.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import cast

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.connector.domain.google_domain import CONNECTION_ACTIVE, CONNECTION_ERROR, Purpose
from app.module.connector.model.connector_model import (
    AuthIdentityModel,
    ConnectorConnectionModel,
    ConnectorOAuthClientModel,
    ConnectorOAuthStateModel,
)
from app.module.connector.protocol.connector_protocol import (
    PendingState,
    StoredClient,
    StoredConnection,
)


def _client(row: ConnectorOAuthClientModel) -> StoredClient:
    return StoredClient(
        client_id=row.client_id,
        client_secret_encrypted=row.client_secret_encrypted,
        redirect_uri=row.redirect_uri,
        enabled=row.enabled,
        verified_at=row.verified_at,
        updated_at=row.updated_at,
    )


def _connection(row: ConnectorConnectionModel) -> StoredConnection:
    return StoredConnection(
        user_id=row.user_id,
        external_account_id=row.external_account_id,
        account_label=row.account_label,
        scopes=tuple(row.scopes or ()),
        refresh_token_encrypted=row.refresh_token_encrypted,
        status=row.status,
        last_error_code=row.last_error_code,
        connected_at=row.connected_at,
    )


class ConnectorRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # -- OAuth client (global) ----------------------------------------------

    async def get_client(self, provider: str) -> StoredClient | None:
        row = await self.session.scalar(
            select(ConnectorOAuthClientModel).where(ConnectorOAuthClientModel.provider == provider)
        )
        return _client(row) if row is not None else None

    async def upsert_client(
        self,
        provider: str,
        *,
        client_id: str,
        client_secret_encrypted: str,
        redirect_uri: str,
        enabled: bool,
        verified_at: datetime,
    ) -> StoredClient:
        values = {
            "client_id": client_id,
            "client_secret_encrypted": client_secret_encrypted,
            "redirect_uri": redirect_uri,
            "enabled": enabled,
            "verified_at": verified_at,
            "updated_at": verified_at,
        }
        statement = (
            insert(ConnectorOAuthClientModel)
            .values(provider=provider, created_at=verified_at, **values)
            .on_conflict_do_update(constraint="uq_connector_oauth_client_provider", set_=values)
            .returning(ConnectorOAuthClientModel)
        )
        row = (await self.session.execute(statement)).scalar_one()
        return _client(row)

    async def delete_client(self, provider: str) -> bool:
        result = await self.session.execute(
            delete(ConnectorOAuthClientModel)
            .where(ConnectorOAuthClientModel.provider == provider)
            .returning(ConnectorOAuthClientModel.id)
        )
        return result.scalar_one_or_none() is not None

    # -- per-account connection (owner-only) ---------------------------------

    async def get_connection(self, user_id: int, provider: str) -> StoredConnection | None:
        row = await self.session.scalar(
            select(ConnectorConnectionModel).where(
                ConnectorConnectionModel.user_id == user_id,
                ConnectorConnectionModel.provider == provider,
            )
        )
        return _connection(row) if row is not None else None

    async def list_connections(self, user_id: int) -> list[StoredConnection]:
        rows = await self.session.scalars(
            select(ConnectorConnectionModel)
            .where(ConnectorConnectionModel.user_id == user_id)
            .order_by(ConnectorConnectionModel.provider)
        )
        return [_connection(row) for row in rows]

    async def save_connection(
        self,
        user_id: int,
        provider: str,
        *,
        external_account_id: str,
        account_label: str,
        scopes: Sequence[str],
        refresh_token_encrypted: str,
        now: datetime,
    ) -> None:
        values = {
            "external_account_id": external_account_id,
            "account_label": account_label,
            "scopes": list(scopes),
            "refresh_token_encrypted": refresh_token_encrypted,
            "status": CONNECTION_ACTIVE,
            "last_error_code": None,
            "connected_at": now,
            "updated_at": now,
        }
        await self.session.execute(
            insert(ConnectorConnectionModel)
            .values(user_id=user_id, provider=provider, created_at=now, **values)
            .on_conflict_do_update(constraint="uq_connector_connection_user_provider", set_=values)
        )

    async def mark_connection_error(
        self, user_id: int, provider: str, *, code: str, now: datetime
    ) -> None:
        await self.session.execute(
            update(ConnectorConnectionModel)
            .where(
                ConnectorConnectionModel.user_id == user_id,
                ConnectorConnectionModel.provider == provider,
            )
            .values(status=CONNECTION_ERROR, last_error_code=code, updated_at=now)
        )

    async def delete_connection(self, user_id: int, provider: str) -> bool:
        result = await self.session.execute(
            delete(ConnectorConnectionModel)
            .where(
                ConnectorConnectionModel.user_id == user_id,
                ConnectorConnectionModel.provider == provider,
            )
            .returning(ConnectorConnectionModel.id)
        )
        return result.scalar_one_or_none() is not None

    # -- sign-in identity (outside RLS) --------------------------------------

    async def identity_owner(self, provider: str, subject: str) -> int | None:
        owner = await self.session.scalar(
            select(AuthIdentityModel.user_id).where(
                AuthIdentityModel.provider == provider,
                AuthIdentityModel.subject == subject,
            )
        )
        return int(owner) if owner is not None else None

    async def save_identity(self, user_id: int, provider: str, subject: str) -> None:
        await self.session.execute(
            insert(AuthIdentityModel)
            .values(user_id=user_id, provider=provider, subject=subject)
            .on_conflict_do_update(
                constraint="uq_auth_identity_user_provider", set_={"subject": subject}
            )
        )

    async def delete_identity(self, user_id: int, provider: str) -> None:
        await self.session.execute(
            delete(AuthIdentityModel).where(
                AuthIdentityModel.user_id == user_id,
                AuthIdentityModel.provider == provider,
            )
        )

    # -- pending authorization requests (outside RLS) ------------------------

    async def add_state(
        self,
        *,
        state_hash: str,
        provider: str,
        purpose: Purpose,
        user_id: int | None,
        code_verifier_encrypted: str,
        nonce: str,
        expires_at: datetime,
    ) -> None:
        self.session.add(
            ConnectorOAuthStateModel(
                state_hash=state_hash,
                provider=provider,
                purpose=purpose,
                user_id=user_id,
                code_verifier_encrypted=code_verifier_encrypted,
                nonce=nonce,
                expires_at=expires_at,
            )
        )
        await self.session.flush()

    async def consume_state(
        self, state_hash: str, provider: str, *, now: datetime
    ) -> PendingState | None:
        """Mark the state used and return it; ``None`` if unknown, used, or expired.

        One ``UPDATE ... RETURNING`` makes the state single use even when two
        callbacks race.
        """
        row = (
            await self.session.execute(
                update(ConnectorOAuthStateModel)
                .where(
                    ConnectorOAuthStateModel.state_hash == state_hash,
                    ConnectorOAuthStateModel.provider == provider,
                    ConnectorOAuthStateModel.consumed_at.is_(None),
                    ConnectorOAuthStateModel.expires_at > now,
                )
                .values(consumed_at=now)
                .returning(
                    ConnectorOAuthStateModel.purpose,
                    ConnectorOAuthStateModel.user_id,
                    ConnectorOAuthStateModel.code_verifier_encrypted,
                    ConnectorOAuthStateModel.nonce,
                )
            )
        ).first()
        if row is None:
            return None
        return PendingState(
            purpose=cast(Purpose, row.purpose),
            user_id=row.user_id,
            code_verifier_encrypted=row.code_verifier_encrypted,
            nonce=row.nonce,
        )

    async def delete_stale_states(self, *, before: datetime) -> int:
        result = await self.session.execute(
            delete(ConnectorOAuthStateModel)
            .where(ConnectorOAuthStateModel.expires_at < before)
            .returning(ConnectorOAuthStateModel.id)
        )
        return len(result.all())


__all__ = ["ConnectorRepository"]
