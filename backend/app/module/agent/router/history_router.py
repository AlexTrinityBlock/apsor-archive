"""HTTP adapter for one cited past conversation message."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.dependency.auth import require_authenticated
from app.module.agent.dependencies import get_history_message_service
from app.module.agent.schema.agent_schema import (
    AgentHistoryMessageSchema,
    AgentHistoryRole,
    AgentSummaryView,
)
from app.module.agent.service.history_message_service import AgentHistoryMessageService

router = APIRouter(
    prefix="/history",
    tags=["agent"],
    dependencies=[Depends(require_authenticated)],
)


@router.get(
    "/{entry_id}",
    response_model=AgentHistoryMessageSchema,
    operation_id="getAgentHistoryMessage",
)
async def get_history_message(
    entry_id: Annotated[int, Path(ge=1)],
    history_message_service: AgentHistoryMessageService = Depends(
        get_history_message_service
    ),
) -> AgentHistoryMessageSchema:
    """Return one message or compaction summary for a ``[history:id]`` citation.

    A compaction carries its view (display summary or full-summary part) and,
    for a part, its position and the ids of the parts around it.

    Missing, deleted, and another account's entries all use the same 404
    contract, and the endpoint deliberately returns no neighbouring messages.
    """
    read = await history_message_service.read_message(entry_id, message_range=0)
    message = read.target
    return AgentHistoryMessageSchema(
        entry_id=message.entry_id,
        conversation_id=message.conversation_id,
        conversation_title=message.conversation_title,
        role=_role(message.role),
        created_at=message.created_at,
        content=message.content,
        summary_view=_view(message.summary_view),
        complete=message.complete,
        full_summary_part_ids=list(message.full_summary_part_ids),
        compaction_entry_id=message.compaction_entry_id,
        part=message.part,
        parts=message.parts,
        previous_part_id=message.previous_part_id,
        next_part_id=message.next_part_id,
    )


def _view(view: str | None) -> AgentSummaryView | None:
    if view == "display_summary":
        return "display_summary"
    if view == "full_summary":
        return "full_summary"
    return None


def _role(role: str) -> AgentHistoryRole:
    if role == "user":
        return "user"
    if role == "compaction":
        return "compaction"
    return "assistant"
