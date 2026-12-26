"""Read what one conversation adds to its account's endpoint assignment.

A conversation either chose an endpoint itself or, when a daily schedule owns
it, follows the schedule's choice. The read runs in the owner's session, so
row-level security confines it to the account's own rows.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.ai.user_models import ConversationRoute
from app.module.agent.model.agent_model import AgentApprovalModel, AgentConversationModel
from app.module.agent.model.agent_schedule_model import AgentScheduleModel


async def load_conversation_route(
    session: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
) -> ConversationRoute:
    """Return the conversation's chosen endpoint and whether a schedule owns it.

    A missing conversation resolves to the plain primary route; the request
    that named it fails later with its own not-found error.
    """
    chosen = await session.scalar(
        select(AgentConversationModel.chat_provider_config_id).where(
            AgentConversationModel.id == conversation_id,
            AgentConversationModel.user_id == user_id,
        )
    )
    schedule = (
        await session.execute(
            select(AgentScheduleModel.chat_provider_config_id)
            .where(
                AgentScheduleModel.conversation_id == conversation_id,
                AgentScheduleModel.user_id == user_id,
            )
            .order_by(AgentScheduleModel.id)
            .limit(1)
        )
    ).one_or_none()
    if schedule is not None:
        return ConversationRoute(endpoint_id=schedule[0], scheduled=True)
    return ConversationRoute(endpoint_id=chosen)


async def approval_conversation_id(
    session: AsyncSession,
    *,
    user_id: int,
    approval_id: int,
) -> int | None:
    """Return the conversation an approval belongs to, or ``None``."""
    return await session.scalar(
        select(AgentApprovalModel.conversation_id).where(
            AgentApprovalModel.id == approval_id,
            AgentApprovalModel.user_id == user_id,
        )
    )
