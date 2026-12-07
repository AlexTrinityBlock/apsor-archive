"""SQL for the one-time move of retired chat images into the archive."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database
from app.module.agent.domain.agent_domain import KIND_COMPACTION, KIND_USER
from app.module.agent.model.agent_model import AgentEntryModel
from app.module.agent.model.chat_upload_backfill_model import (
    BACKFILL_MOVED,
    BACKFILL_PENDING,
    ChatUploadBackfillModel,
)


async def open_backfill_refs(
    database: Database,
    *,
    after_id: int,
    limit: int,
) -> list[tuple[int, int]]:
    """``(id, user_id)`` of rows still to move, across owners (ids only).

    The maintenance session reads no archive content; every row is then
    handled in its owner's own session.
    """
    async with database.maintenance_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT id, user_id FROM chat_upload_backfill "
                    "WHERE status IN (:pending, :moved) AND id > :after_id "
                    "ORDER BY id LIMIT :limit"
                ),
                {
                    "pending": BACKFILL_PENDING,
                    "moved": BACKFILL_MOVED,
                    "after_id": after_id,
                    "limit": limit,
                },
            )
        ).all()
    return [(int(row[0]), int(row[1])) for row in rows]


def _rewritten(items: list[Any], attachment_id: int, item: Mapping[str, Any]) -> list[Any]:
    """The item list with the retired id's item replaced by the archive file's."""
    return [
        dict(item)
        if isinstance(old, dict) and old.get("id") == attachment_id and "file_id" not in old
        else old
        for old in items
    ]


class ChatUploadBackfillRepository:
    """One owner's ledger rows and the transcript entries that name them."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def lock(self, row_id: int) -> ChatUploadBackfillModel | None:
        """Lock one row; ``None`` when another worker holds it or it is gone."""
        statement = (
            select(ChatUploadBackfillModel)
            .where(
                ChatUploadBackfillModel.id == row_id,
                ChatUploadBackfillModel.user_id == self.user_id,
            )
            .with_for_update(skip_locked=True)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def rewrite_entries(self, attachment_id: int, item: Mapping[str, Any]) -> int:
        """Replace the retired id's item in every entry that names it.

        A compaction that carried the message's images names it too. A
        rewritten item no longer has the old ``id``, so a repeat changes nothing.
        """
        probe = [{"id": attachment_id}]
        rows = (
            await self.session.execute(
                select(AgentEntryModel.id, AgentEntryModel.data).where(
                    AgentEntryModel.user_id == self.user_id,
                    AgentEntryModel.kind.in_((KIND_USER, KIND_COMPACTION)),
                    AgentEntryModel.data["attachments"].contains(probe),
                )
            )
        ).all()
        changed = 0
        for entry_id, data in rows:
            if not isinstance(data, dict) or not isinstance(data.get("attachments"), list):
                continue
            items = _rewritten(data["attachments"], attachment_id, item)
            if items == data["attachments"]:
                continue
            await self.session.execute(
                update(AgentEntryModel)
                .where(AgentEntryModel.id == entry_id, AgentEntryModel.user_id == self.user_id)
                .values(data={**data, "attachments": items})
            )
            changed += 1
        return changed


__all__ = ["ChatUploadBackfillRepository", "open_backfill_refs"]
