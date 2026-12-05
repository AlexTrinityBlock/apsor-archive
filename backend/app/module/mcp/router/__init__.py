"""Aggregate the MCP Library routers."""

from app.module.mcp.router.mcp_lan_router import router as lan_router
from app.module.mcp.router.mcp_router import router

__all__ = ["lan_router", "router"]
