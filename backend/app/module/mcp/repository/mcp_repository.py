"""SQL for the MCP Library.

``McpServerRepository`` is constructed for one account and only ever runs in
that account's RLS-scoped session; every statement also repeats the owner
predicate. ``McpLanRepository`` reads and writes the global allowlist.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.mcp.domain.tool_domain import ToolDefinition, default_permission
from app.module.mcp.model.mcp_model import McpLanHostModel, McpServerModel, McpServerToolModel


class McpServerRepository:
    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def list_servers(self) -> Sequence[McpServerModel]:
        result = await self.session.scalars(
            select(McpServerModel)
            .where(McpServerModel.user_id == self.user_id)
            .order_by(McpServerModel.display_name, McpServerModel.id)
        )
        return result.all()

    async def get_server(self, server_id: int) -> McpServerModel | None:
        return await self.session.scalar(
            select(McpServerModel).where(
                McpServerModel.user_id == self.user_id,
                McpServerModel.id == server_id,
            )
        )

    async def lock_server(self, server_id: int) -> McpServerModel | None:
        """Read one server row with ``FOR UPDATE``.

        The row lock is the per-server mutex: tool refreshes and approvals of
        one server take it first, so they apply one after another and a
        concurrent refresh never inserts the same new tool twice.
        """
        return await self.session.scalar(
            select(McpServerModel)
            .where(
                McpServerModel.user_id == self.user_id,
                McpServerModel.id == server_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def lock_tools(self, server_id: int) -> Sequence[McpServerToolModel]:
        result = await self.session.scalars(
            select(McpServerToolModel)
            .where(
                McpServerToolModel.user_id == self.user_id,
                McpServerToolModel.server_id == server_id,
            )
            .order_by(McpServerToolModel.position)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.all()

    async def get_server_by_slug(self, slug: str) -> McpServerModel | None:
        return await self.session.scalar(
            select(McpServerModel).where(
                McpServerModel.user_id == self.user_id,
                McpServerModel.slug == slug,
            )
        )

    async def slugs(self) -> set[str]:
        result = await self.session.scalars(
            select(McpServerModel.slug).where(McpServerModel.user_id == self.user_id)
        )
        return set(result.all())

    async def count_servers(self) -> int:
        value = await self.session.scalar(
            select(func.count())
            .select_from(McpServerModel)
            .where(McpServerModel.user_id == self.user_id)
        )
        return int(value or 0)

    async def add_server(self, server: McpServerModel) -> McpServerModel:
        server.user_id = self.user_id
        self.session.add(server)
        await self.session.flush()
        return server

    async def delete_server(self, server: McpServerModel) -> None:
        await self.session.execute(
            delete(McpServerModel).where(
                McpServerModel.user_id == self.user_id,
                McpServerModel.id == server.id,
            )
        )

    async def list_tools(self, server_ids: Sequence[int]) -> Sequence[McpServerToolModel]:
        if not server_ids:
            return []
        result = await self.session.scalars(
            select(McpServerToolModel)
            .where(
                McpServerToolModel.user_id == self.user_id,
                McpServerToolModel.server_id.in_(list(server_ids)),
            )
            .order_by(McpServerToolModel.server_id, McpServerToolModel.position)
        )
        return result.all()

    async def get_tool(self, server_id: int, name: str) -> McpServerToolModel | None:
        return await self.session.scalar(
            select(McpServerToolModel).where(
                McpServerToolModel.user_id == self.user_id,
                McpServerToolModel.server_id == server_id,
                McpServerToolModel.name == name,
            )
        )

    async def replace_tools(
        self,
        server: McpServerModel,
        tools: Sequence[ToolDefinition],
        *,
        approve_all: bool,
        now: datetime,
    ) -> None:
        """Reconcile stored tools with a fresh listing.

        Unchanged definitions keep their approval and permission. A changed
        definition keeps the permission but becomes ``pending``; a new tool is
        ``pending`` with the default permission. ``approve_all`` (the first
        save, after the person saw the list) approves everything. Tools the
        server no longer lists are removed. The server row and its tool rows
        are locked first, so a concurrent approval or refresh waits.
        """
        await self.lock_server(server.id)
        existing = {tool.name: tool for tool in await self.lock_tools(server.id)}
        listed: set[str] = set()
        for position, definition in enumerate(tools):
            listed.add(definition.name)
            row = existing.get(definition.name)
            if row is None:
                row = McpServerToolModel(
                    user_id=self.user_id,
                    server_id=server.id,
                    name=definition.name,
                    permission=default_permission(definition.read_only),
                    approved_hash=None,
                    created_at=now,
                )
                self.session.add(row)
            row.position = position
            if row.definition_hash != definition.definition_hash or approve_all:
                row.title = definition.title
                row.description = definition.description
                row.input_schema = definition.input_schema
                row.output_schema = definition.output_schema
                row.annotations = definition.annotations
                row.definition_hash = definition.definition_hash
                row.updated_at = now
            if approve_all:
                row.approved_hash = definition.definition_hash
            row.state = "active" if row.approved_hash == row.definition_hash else "pending"
        gone = [tool.id for name, tool in existing.items() if name not in listed]
        if gone:
            await self.session.execute(
                delete(McpServerToolModel).where(
                    McpServerToolModel.user_id == self.user_id,
                    McpServerToolModel.id.in_(gone),
                )
            )
        await self.session.flush()

    async def store_tool_embedding(
        self,
        server_id: int,
        name: str,
        *,
        definition_hash: str,
        embedding: Sequence[float],
        model: str,
    ) -> bool:
        """Store one tool's search vector if its definition is still ``definition_hash``.

        Returns whether a row was written. A refresh that changed the
        definition meanwhile makes the vector stale, so the write is skipped.
        ``updated_at`` (the definition's timestamp) is left alone.
        """
        result = await self.session.execute(
            update(McpServerToolModel)
            .where(
                McpServerToolModel.user_id == self.user_id,
                McpServerToolModel.server_id == server_id,
                McpServerToolModel.name == name,
                McpServerToolModel.definition_hash == definition_hash,
            )
            .values(
                embedding=list(embedding),
                embedding_model=model,
                embedding_hash=definition_hash,
            )
            .execution_options(synchronize_session=False)
        )
        return bool(getattr(result, "rowcount", 0))

    async def touch(self, server: McpServerModel, **values: Any) -> None:
        for key, value in values.items():
            setattr(server, key, value)
        await self.session.flush()


class McpLanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_hosts(self) -> Sequence[McpLanHostModel]:
        result = await self.session.scalars(
            select(McpLanHostModel).order_by(McpLanHostModel.pattern)
        )
        return result.all()

    async def get_host(self, host_id: int) -> McpLanHostModel | None:
        return await self.session.get(McpLanHostModel, host_id)

    async def find_pattern(self, pattern: str) -> McpLanHostModel | None:
        return await self.session.scalar(
            select(McpLanHostModel).where(McpLanHostModel.pattern == pattern)
        )

    async def add_host(self, host: McpLanHostModel) -> McpLanHostModel:
        self.session.add(host)
        await self.session.flush()
        return host

    async def delete_host(self, host: McpLanHostModel) -> None:
        await self.session.delete(host)
        await self.session.flush()


__all__ = ["McpLanRepository", "McpServerRepository"]
