"""Read one past conversation message and its immediate neighbours."""

from datetime import datetime

from app.infrastructure.database.session import Database
from app.module.agent.domain.agent_domain import KIND_USER
from app.module.agent.domain.companion_persona_domain import entry_speaker
from app.module.agent.domain.history_domain import (
    HISTORY_MESSAGE_NEIGHBOR_LIMIT,
    HistoryMessage,
    HistoryMessageRead,
    entry_message_text,
)
from app.module.agent.exception.domain_error import AgentHistoryMessageNotFoundError
from app.module.agent.model.agent_model import AgentConversationModel, AgentEntryModel
from app.module.agent.repository.history_repository import AgentHistoryRepository


def _message(entry: AgentEntryModel, conversation: AgentConversationModel) -> HistoryMessage:
    role = "user" if entry.kind == KIND_USER else "assistant"
    speaker = entry_speaker(entry.data) if role == "assistant" else None
    return HistoryMessage(
        entry_id=entry.id,
        conversation_id=conversation.id,
        conversation_title=conversation.title,
        role=role,
        created_at=entry.created_at,
        content=entry_message_text(entry.kind, entry.model),
        speaker_ref=speaker["ref"] if speaker else None,
        speaker_name=(speaker["name"] or None) if speaker else None,
    )


class AgentHistoryMessageService:
    """Owner-bound reads for the ``history_message`` agent tool.

    The service opens one short owner-scoped session per call; it never reads
    another account's transcript and never returns a soft-deleted conversation.
    """

    def __init__(
        self,
        *,
        database: Database,
        user_id: int,
        role: str,
    ) -> None:
        self.database = database
        self.user_id = user_id
        self.role = role

    async def read_message(
        self,
        message_id: int,
        *,
        message_range: int = 1,
    ) -> HistoryMessageRead:
        """Read one message and at most ``message_range`` neighbours on each side."""
        bounded_range = max(0, min(int(message_range), HISTORY_MESSAGE_NEIGHBOR_LIMIT))
        async with self.database.user_session(self.user_id, self.role) as session:
            repository = AgentHistoryRepository(session, user_id=self.user_id)
            row = await repository.get_message(message_id)
            if row is None:
                raise AgentHistoryMessageNotFoundError(message_id)
            entry, conversation = row
            before_rows, after_rows = await repository.get_neighbors(
                conversation_id=conversation.id,
                entry_id=entry.id,
                before=bounded_range,
                after=bounded_range,
            )
            return HistoryMessageRead(
                target=_message(entry, conversation),
                before=[
                    message
                    for message in (_message(item, conversation) for item in before_rows)
                    if message.content
                ],
                after=[
                    message
                    for message in (_message(item, conversation) for item in after_rows)
                    if message.content
                ],
            )

    async def read_messages(self, entry_ids: list[int]) -> list[HistoryMessage]:
        """Read several messages by id (owner-scoped, live conversations only)."""
        if not entry_ids:
            return []
        async with self.database.user_session(self.user_id, self.role) as session:
            rows = await AgentHistoryRepository(
                session,
                user_id=self.user_id,
            ).get_entries_with_conversations(entry_ids)
            return [
                message
                for message in (_message(entry, conversation) for entry, conversation in rows)
                if message.content
            ]

    async def recent_replies(self, limit: int) -> list[HistoryMessage]:
        """Return the most recent assistant replies (any conversation), newest first."""
        if limit <= 0:
            return []
        async with self.database.user_session(self.user_id, self.role) as session:
            rows = await AgentHistoryRepository(
                session,
                user_id=self.user_id,
            ).recent_assistant_entries(limit)
            return [
                message
                for message in (_message(entry, conversation) for entry, conversation in rows)
                if message.content
            ]

    async def replies_by(
        self,
        speaker_ref: str,
        *,
        start: datetime,
        end: datetime,
        limit: int,
        newest_first: bool = False,
    ) -> list[HistoryMessage]:
        """Return one librarian's replies in ``[start, end)``, oldest first.

        ``newest_first`` keeps the ``limit`` most recent ones.
        """
        if limit <= 0:
            return []
        async with self.database.user_session(self.user_id, self.role) as session:
            rows = await AgentHistoryRepository(
                session,
                user_id=self.user_id,
            ).assistant_entries_by(
                speaker_ref,
                start=start,
                end=end,
                limit=limit,
                newest_first=newest_first,
            )
            return [
                message
                for message in (_message(entry, conversation) for entry, conversation in rows)
                if message.content
            ]


__all__ = ["AgentHistoryMessageService"]
