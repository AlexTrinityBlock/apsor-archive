"""Root-only HTTP adapters for the deployment's Google OAuth client.

Mounted behind a stateless root guard: saving runs a credential test against
Google's token endpoint, and no request session is held across it.
"""

from fastapi import APIRouter, Depends, Response, status

from app.module.auth.schema.auth_schema import UserSchema
from app.module.connector.dependencies import get_google_client_service, require_stateless_root
from app.module.connector.schema.connector_schema import (
    GoogleClientSchema,
    GoogleClientUpdateSchema,
)
from app.module.connector.service.google_client_service import GoogleClientService

router = APIRouter(prefix="/connectors/google/client", tags=["connectors"])


@router.get("", response_model=GoogleClientSchema, operation_id="getGoogleClient")
async def get_google_client(
    root: UserSchema = Depends(require_stateless_root),
    service: GoogleClientService = Depends(get_google_client_service),
) -> GoogleClientSchema:
    """The configured client (never its secret; ``has_secret`` says one is stored)."""
    return await service.get(user_id=root.user_id, role=root.role)


@router.put("", response_model=GoogleClientSchema, operation_id="saveGoogleClient")
async def save_google_client(
    payload: GoogleClientUpdateSchema,
    root: UserSchema = Depends(require_stateless_root),
    service: GoogleClientService = Depends(get_google_client_service),
) -> GoogleClientSchema:
    """Test the client against Google, then save it. A blank secret keeps the stored one."""
    return await service.save(payload, user_id=root.user_id, role=root.role)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT, operation_id="deleteGoogleClient")
async def delete_google_client(
    root: UserSchema = Depends(require_stateless_root),
    service: GoogleClientService = Depends(get_google_client_service),
) -> Response:
    """Remove the client: Google sign-in and the Google tools stop until it is set again."""
    await service.delete(user_id=root.user_id, role=root.role)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
