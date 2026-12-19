"""Aggregate the connector routers."""

from app.module.connector.router.connector_router import router
from app.module.connector.router.google_auth_router import router as google_auth_router
from app.module.connector.router.google_client_router import router as google_client_router

__all__ = ["google_auth_router", "google_client_router", "router"]
