"""Public HTTP adapters for Google sign-in and the OAuth callback.

These routes run before anyone is signed in. ``start`` and ``callback`` are
browser navigations: they answer with a 302 to Google or to a fixed internal
path, never with a body, and the callback's error codes come from an
allowlist, so neither can be turned into an open redirect.
"""

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse

from app.infrastructure.config.settings import Settings
from app.module.auth.dependencies import get_cookie_token
from app.module.auth.router.session_cookie import set_session_cookie
from app.module.connector.dependencies import (
    get_google_client_service,
    get_google_oauth_service,
)
from app.module.connector.domain.google_domain import PURPOSE_LOGIN, error_redirect
from app.module.connector.exception.domain_error import ConnectorError
from app.module.connector.router.binding_cookie import (
    BINDING_COOKIE,
    clear_binding_cookie,
    set_binding_cookie,
)
from app.module.connector.schema.connector_schema import GoogleSignInStatusSchema
from app.module.connector.service.google_client_service import GoogleClientService
from app.module.connector.service.google_oauth_service import GoogleOAuthService

router = APIRouter(tags=["connectors"])

_FOUND = 302
_REDIRECT_RESPONSES: dict[int | str, dict[str, str]] = {
    _FOUND: {"description": "Redirect to Google or to a fixed page of the app."}
}


def _remote_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _redirect(location: str) -> RedirectResponse:
    response = RedirectResponse(location, status_code=_FOUND)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get(
    "/auth/google/status",
    response_model=GoogleSignInStatusSchema,
    operation_id="getGoogleSignInStatus",
)
async def get_google_sign_in_status(
    service: GoogleClientService = Depends(get_google_client_service),
) -> GoogleSignInStatusSchema:
    """Whether the sign-in page offers "Sign in with Google"."""
    return await service.sign_in_status()


@router.get(
    "/auth/google/start",
    operation_id="startGoogleSignIn",
    response_class=RedirectResponse,
    status_code=_FOUND,
    responses=_REDIRECT_RESPONSES,
)
async def start_google_sign_in(
    request: Request,
    service: GoogleOAuthService = Depends(get_google_oauth_service),
) -> RedirectResponse:
    """Send the browser to Google to sign in with an already linked Google account."""
    try:
        started = await service.start_login(remote_address=_remote_address(request))
    except ConnectorError as exc:
        return _redirect(error_redirect(PURPOSE_LOGIN, exc.code))
    response = _redirect(started.authorization_url)
    settings: Settings = request.app.state.settings
    set_binding_cookie(response, started.state, settings)
    return response


@router.get(
    "/connectors/google/callback",
    operation_id="googleOAuthCallback",
    response_class=RedirectResponse,
    status_code=_FOUND,
    responses=_REDIRECT_RESPONSES,
)
async def google_oauth_callback(
    request: Request,
    state: str | None = Query(default=None, max_length=512),
    code: str | None = Query(default=None, max_length=4096),
    error: str | None = Query(default=None, max_length=256),
    session_token: str | None = Depends(get_cookie_token),
    service: GoogleOAuthService = Depends(get_google_oauth_service),
) -> RedirectResponse:
    """Finish a link or a sign-in, then return to a fixed page of the app."""
    outcome = await service.callback(
        state=state,
        code=code,
        error=error,
        binding=request.cookies.get(BINDING_COOKIE),
        session_token=session_token,
        remote_address=_remote_address(request),
    )
    settings: Settings = request.app.state.settings
    response = _redirect(outcome.redirect_to)
    clear_binding_cookie(response, settings)
    if outcome.session_token is not None:
        set_session_cookie(response, outcome.session_token, settings)
    return response
