"""Root-managed LAN allowlist for MCP servers on the home network."""

from app.module.mcp.domain.address_domain import parse_lan_pattern
from app.module.mcp.exception.domain_error import (
    McpLanHostExistsError,
    McpLanHostInvalidError,
    McpLanHostNotFoundError,
)
from app.module.mcp.model.mcp_model import McpLanHostModel
from app.module.mcp.protocol.mcp_protocol import McpLanRepositoryProtocol
from app.module.mcp.schema.mcp_schema import McpLanHostCreateSchema, McpLanHostSchema
from app.shared.time import utcnow


class McpLanService:
    """CRUD over ``mcp_lan_host``; the route is root-only and RLS repeats it."""

    def __init__(self, repository: McpLanRepositoryProtocol) -> None:
        self.repository = repository

    async def list_hosts(self) -> list[McpLanHostSchema]:
        return [McpLanHostSchema.model_validate(row) for row in await self.repository.list_hosts()]

    async def add_host(self, payload: McpLanHostCreateSchema) -> McpLanHostSchema:
        try:
            pattern = parse_lan_pattern(payload.pattern)
        except ValueError as exc:
            raise McpLanHostInvalidError() from exc
        if await self.repository.find_pattern(pattern.raw) is not None:
            raise McpLanHostExistsError()
        row = await self.repository.add_host(
            McpLanHostModel(pattern=pattern.raw, note=payload.note.strip(), created_at=utcnow())
        )
        return McpLanHostSchema.model_validate(row)

    async def delete_host(self, host_id: int) -> None:
        row = await self.repository.get_host(host_id)
        if row is None:
            raise McpLanHostNotFoundError()
        await self.repository.delete_host(row)


__all__ = ["McpLanService"]
