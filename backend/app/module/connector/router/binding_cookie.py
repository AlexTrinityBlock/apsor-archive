"""The short-lived cookie that ties an OAuth callback to the browser that started it."""

from fastapi import Response

from app.infrastructure.config.settings import Settings
from app.module.connector.domain.google_domain import CALLBACK_PATH, STATE_TTL

BINDING_COOKIE = "apsor_google_oauth"


def set_binding_cookie(response: Response, state: str, settings: Settings) -> None:
    """HttpOnly, sent only to the callback path, gone after ten minutes."""
    response.set_cookie(
        key=BINDING_COOKIE,
        value=state,
        max_age=int(STATE_TTL.total_seconds()),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path=CALLBACK_PATH,
    )


def clear_binding_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=BINDING_COOKIE,
        path=CALLBACK_PATH,
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


__all__ = ["BINDING_COOKIE", "clear_binding_cookie", "set_binding_cookie"]
