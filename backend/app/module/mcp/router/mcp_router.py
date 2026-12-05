"""HTTP adapters for the MCP Library (one account's own servers).

Mounted behind the stateless guard: a connection test can take up to 20 s
of network time, and the services open short owner-scoped transactions
instead of holding the request session.
"""

from fastapi import APIRouter, Depends, Response, status

from app.module.mcp.dependencies import get_mcp_server_service
from app.module.mcp.schema.mcp_schema import (
    McpConfigParseRequestSchema,
    McpConfigParseSchema,
    McpConnectionInputSchema,
    McpServerDetailSchema,
    McpServerPatchSchema,
    McpServerSchema,
    McpTestRequestSchema,
    McpTestResultSchema,
    McpToolApprovalSchema,
    McpToolPermissionSchema,
)
from app.module.mcp.service.mcp_server_service import McpServerService
from app.shared.types.list_response import ListResponseSchema

router = APIRouter(prefix="/mcp", tags=["mcp"])


@router.get(
    "/servers",
    response_model=ListResponseSchema[McpServerSchema],
    operation_id="listMcpServers",
)
async def list_mcp_servers(
    service: McpServerService = Depends(get_mcp_server_service),
) -> ListResponseSchema[McpServerSchema]:
    """List the acting account's MCP servers."""
    items = await service.list_servers()
    return ListResponseSchema[McpServerSchema](
        total_results=len(items),
        start_index=1,
        items_per_page=len(items),
        resources=items,
    )


@router.post(
    "/config/parse",
    response_model=McpConfigParseSchema,
    operation_id="parseMcpConfig",
)
async def parse_mcp_config(
    payload: McpConfigParseRequestSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpConfigParseSchema:
    """Read a pasted ``.mcp.json`` without connecting or executing anything."""
    return service.parse_config(payload.config_json)


@router.post(
    "/servers/test",
    response_model=McpTestResultSchema,
    operation_id="testMcpConnection",
)
async def test_mcp_connection(
    payload: McpTestRequestSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpTestResultSchema:
    """Connect, finish the MCP handshake, and list tools without saving."""
    return await service.test_connection(payload)


@router.post(
    "/servers",
    response_model=McpServerDetailSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createMcpServer",
)
async def create_mcp_server(
    payload: McpConnectionInputSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    """Test the connection server-side and save it only when it passes."""
    return await service.create_server(payload)


@router.get(
    "/servers/{server_id}",
    response_model=McpServerDetailSchema,
    operation_id="getMcpServer",
)
async def get_mcp_server(
    server_id: int,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    return await service.get_server(server_id)


@router.put(
    "/servers/{server_id}",
    response_model=McpServerDetailSchema,
    operation_id="updateMcpServer",
)
async def update_mcp_server(
    server_id: int,
    payload: McpConnectionInputSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    """Replace the connection; it is tested again and saved only when it passes."""
    return await service.update_server(server_id, payload)


@router.patch(
    "/servers/{server_id}",
    response_model=McpServerDetailSchema,
    operation_id="patchMcpServer",
)
async def patch_mcp_server(
    server_id: int,
    payload: McpServerPatchSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    """Rename, enable or disable, or change "ask before tools that change things"."""
    return await service.patch_server(server_id, payload)


@router.delete(
    "/servers/{server_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteMcpServer",
)
async def delete_mcp_server(
    server_id: int,
    service: McpServerService = Depends(get_mcp_server_service),
) -> Response:
    """Delete a server, its tools, and its stored keys."""
    await service.delete_server(server_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/servers/{server_id}/refresh",
    response_model=McpServerDetailSchema,
    operation_id="refreshMcpServer",
)
async def refresh_mcp_server(
    server_id: int,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    """Test a saved server again and reload its tools; changed tools need review."""
    return await service.refresh_server(server_id)


@router.put(
    "/servers/{server_id}/tools/{tool_name}/permission",
    response_model=McpServerDetailSchema,
    operation_id="setMcpToolPermission",
)
async def set_mcp_tool_permission(
    server_id: int,
    tool_name: str,
    payload: McpToolPermissionSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    """Set one tool to Allow, Ask, or Off."""
    return await service.set_tool_permission(server_id, tool_name, payload.permission)


@router.post(
    "/servers/{server_id}/tools/approve",
    response_model=McpServerDetailSchema,
    operation_id="approveMcpTools",
)
async def approve_mcp_tools(
    server_id: int,
    payload: McpToolApprovalSchema,
    service: McpServerService = Depends(get_mcp_server_service),
) -> McpServerDetailSchema:
    """Approve new or changed tool definitions so the assistant may use them.

    Each item names a tool and the definition hash the person reviewed; if any
    is no longer the current pending definition, nothing is approved (409
    ``mcp_tool_changed``).
    """
    return await service.approve_tools(
        server_id, [(item.name, item.definition_hash) for item in payload.tools]
    )


__all__ = ["router"]
