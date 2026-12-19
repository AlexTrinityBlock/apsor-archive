"""HTTP adapters for the signed-in account's connectors.

Mounted behind the stateless guard: the services open short owner-scoped
transactions instead of holding the request session.
"""

from fastapi import APIRouter, Depends, Request, Response, status

from app.dependency.auth import require_stateless_authenticated
from app.infrastructure.config.settings import Settings
from app.module.auth.schema.auth_schema import UserSchema
from app.module.connector.dependencies import (
    get_connection_service,
    get_current_session,
    get_google_oauth_service,
)
from app.module.connector.protocol.connector_protocol import CurrentSession
from app.module.connector.router.binding_cookie import set_binding_cookie
from app.module.connector.schema.connector_schema import ConnectorListSchema, GoogleLinkSchema
from app.module.connector.service.connection_service import ConnectionService
from app.module.connector.service.google_oauth_service import GoogleOAuthService

router = APIRouter(prefix="/connectors", tags=["connectors"])


@router.get("", response_model=ConnectorListSchema, operation_id="listConnectors")
async def list_connectors(
    user: UserSchema = Depends(require_stateless_authenticated),
    service: ConnectionService = Depends(get_connection_service),
) -> ConnectorListSchema:
    """The account's linked accounts (never a token), and whether root configured Google."""
    return await service.list(user_id=user.user_id, role=user.role)


@router.post("/google/link", response_model=GoogleLinkSchema, operation_id="startGoogleLink")
async def start_google_link(
    request: Request,
    response: Response,
    current: CurrentSession = Depends(get_current_session),
    service: GoogleOAuthService = Depends(get_google_oauth_service),
) -> GoogleLinkSchema:
    """Start linking the account's own Google account; the browser opens the URL."""
    response.headers["Cache-Control"] = "no-store"
    started = await service.start_link(
        user_id=current.user_id, role=current.role, impersonating=current.impersonating
    )
    settings: Settings = request.app.state.settings
    set_binding_cookie(response, started.state, settings)
    return GoogleLinkSchema(authorization_url=started.authorization_url)


@router.delete(
    "/google",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="disconnectGoogle",
)
async def disconnect_google(
    user: UserSchema = Depends(require_stateless_authenticated),
    service: ConnectionService = Depends(get_connection_service),
) -> Response:
    """Forget the linked Google account and ask Google to revoke its token."""
    await service.disconnect_google(user_id=user.user_id, role=user.role)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
