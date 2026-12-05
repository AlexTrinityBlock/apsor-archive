"""Root-only HTTP adapters for the MCP LAN allowlist."""

from fastapi import APIRouter, Depends, Response, status

from app.module.mcp.dependencies import get_mcp_lan_service
from app.module.mcp.schema.mcp_schema import McpLanHostCreateSchema, McpLanHostSchema
from app.module.mcp.service.mcp_lan_service import McpLanService
from app.shared.types.list_response import ListResponseSchema

router = APIRouter(prefix="/admin/mcp/lan-hosts", tags=["mcp"])


@router.get(
    "",
    response_model=ListResponseSchema[McpLanHostSchema],
    operation_id="listMcpLanHosts",
)
async def list_mcp_lan_hosts(
    service: McpLanService = Depends(get_mcp_lan_service),
) -> ListResponseSchema[McpLanHostSchema]:
    items = await service.list_hosts()
    return ListResponseSchema[McpLanHostSchema](
        total_results=len(items),
        start_index=1,
        items_per_page=len(items),
        resources=items,
    )


@router.post(
    "",
    response_model=McpLanHostSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createMcpLanHost",
)
async def create_mcp_lan_host(
    payload: McpLanHostCreateSchema,
    service: McpLanService = Depends(get_mcp_lan_service),
) -> McpLanHostSchema:
    """Allow MCP servers on one local host name, address, or private network."""
    return await service.add_host(payload)


@router.delete(
    "/{host_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteMcpLanHost",
)
async def delete_mcp_lan_host(
    host_id: int,
    service: McpLanService = Depends(get_mcp_lan_service),
) -> Response:
    await service.delete_host(host_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ["router"]
