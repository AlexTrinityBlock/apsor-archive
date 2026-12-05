"""Owner-scoped reads over immutable conversation entries.

The history indexer and the ``history_message`` tool both need the same narrow
view of a transcript: a user or assistant message (or a compaction summary),
its conversation metadata, and a few adjacent user/assistant messages.
Entries and conversations stay in the agent slice; only the search windows live
in the shared knowledge chunk table.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, literal, literal_column, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.agent_domain import KIND_ASSISTANT, KIND_COMPACTION
from app.module.agent.domain.compaction_summary_domain import SEARCHABLE_SUMMARY_SOURCES
from app.module.agent.domain.history_domain import (
    HISTORY_INDEXED_KINDS,
    HISTORY_MESSAGE_KINDS,
)
from app.module.agent.model.agent_model import AgentConversationModel, AgentEntryModel
from app.shared.text_grep import LIKE_ESCAPE, like_pattern

# The provider-facing text of a user or assistant message, as
# ``entry_message_text`` reads it: a string ``content``, or the ``text`` of
# each text part (a part with no ``type`` or ``type: "text"``). Tool calls,
# tool-call arguments, image parts, and UI-only ``data`` are never searched.
_STRING_CONTENT_PATH = (
    '$[*] ? (@."role" == "user" || @."role" == "assistant")'
    '."content" ? (@.type() == "string")'
)
_PART_TEXT_PATH = (
    '$[*] ? (@."role" == "user" || @."role" == "assistant")'
    '."content"[*] ? (@.type() == "object" && (!exists(@."type") || @."type" == "text"))'
    '."text" ? (@.type() == "string")'
)
# A full-summary part has no provider text; its body lives in ``data``.
_FULL_SUMMARY_PATH = '$."full_summary" ? (@.type() == "string")'


def _outside_compaction_turn() -> ColumnElement[bool]:
    """Leave out the replies of a compaction turn (the agent writing to itself).

    They carry ``data.compaction_run_id``; their note is searchable through the
    compaction boundary, which carries the same key and is kept. A copy a
    compaction carried past its boundary (``data.carried_from_entry_id``) is
    left out too: its original is found instead. A NULL or non-object
    ``data`` keeps the row.
    """
    return and_(
        or_(
            AgentEntryModel.kind == KIND_COMPACTION,
            func.coalesce(AgentEntryModel.data["compaction_run_id"].astext, "") == "",
        ),
        func.coalesce(AgentEntryModel.data["carried_from_entry_id"].astext, "") == "",
    )


class AgentHistoryRepository:
    """One owner's transcript reads inside one caller-owned session."""

    def __init__(self, session: AsyncSession, *, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def get_entries(self, entry_ids: list[int]) -> list[AgentEntryModel]:
        """Load immutable entries by id in ascending order."""
        if not entry_ids:
            return []
        statement = (
            select(AgentEntryModel)
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.id.in_(entry_ids),
                AgentEntryModel.kind.in_(HISTORY_INDEXED_KINDS),
            )
            .order_by(AgentEntryModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def get_entries_with_conversations(
        self,
        entry_ids: list[int],
    ) -> list[tuple[AgentEntryModel, AgentConversationModel]]:
        """Load entries together with their non-deleted conversation."""
        if not entry_ids:
            return []
        statement = (
            select(AgentEntryModel, AgentConversationModel)
            .join(
                AgentConversationModel,
                and_(
                    AgentConversationModel.id == AgentEntryModel.conversation_id,
                    AgentConversationModel.user_id == AgentEntryModel.user_id,
                ),
            )
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.id.in_(entry_ids),
                AgentEntryModel.kind.in_(HISTORY_INDEXED_KINDS),
                AgentConversationModel.deleted_at.is_(None),
            )
            .order_by(AgentEntryModel.id)
        )
        return [
            (entry, conversation)
            for entry, conversation in (await self.session.execute(statement)).all()
        ]

    async def recent_assistant_entries(
        self,
        limit: int,
    ) -> list[tuple[AgentEntryModel, AgentConversationModel]]:
        """Return the newest assistant entries of live conversations, newest first."""
        statement = (
            select(AgentEntryModel, AgentConversationModel)
            .join(
                AgentConversationModel,
                and_(
                    AgentConversationModel.id == AgentEntryModel.conversation_id,
                    AgentConversationModel.user_id == AgentEntryModel.user_id,
                ),
            )
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.kind == KIND_ASSISTANT,
                AgentConversationModel.deleted_at.is_(None),
                _outside_compaction_turn(),
            )
            .order_by(AgentEntryModel.id.desc())
            .limit(limit)
        )
        return [
            (entry, conversation)
            for entry, conversation in (await self.session.execute(statement)).all()
        ]

    async def assistant_entries_by(
        self,
        speaker_ref: str,
        *,
        start: datetime,
        end: datetime,
        limit: int,
        newest_first: bool = False,
    ) -> list[tuple[AgentEntryModel, AgentConversationModel]]:
        """Return one librarian's replies in ``[start, end)``, oldest first.

        A reply's speaker is the ``data.speaker.ref`` stamped when it was saved.
        ``newest_first`` keeps the ``limit`` most recent replies (still returned
        oldest first) instead of the earliest ones.
        """
        order = (
            (AgentEntryModel.created_at.desc(), AgentEntryModel.id.desc())
            if newest_first
            else (AgentEntryModel.created_at, AgentEntryModel.id)
        )
        statement = (
            select(AgentEntryModel, AgentConversationModel)
            .join(
                AgentConversationModel,
                and_(
                    AgentConversationModel.id == AgentEntryModel.conversation_id,
                    AgentConversationModel.user_id == AgentEntryModel.user_id,
                ),
            )
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.kind == KIND_ASSISTANT,
                AgentConversationModel.deleted_at.is_(None),
                _outside_compaction_turn(),
                AgentEntryModel.data["speaker"]["ref"].astext == speaker_ref,
                AgentEntryModel.created_at >= start,
                AgentEntryModel.created_at < end,
            )
            .order_by(*order)
            .limit(limit)
        )
        rows = [
            (entry, conversation)
            for entry, conversation in (await self.session.execute(statement)).all()
        ]
        if newest_first:
            rows.reverse()
        return rows

    async def get_message(
        self,
        entry_id: int,
    ) -> tuple[AgentEntryModel, AgentConversationModel] | None:
        """Load one live user/assistant message and its conversation."""
        statement = (
            select(AgentEntryModel, AgentConversationModel)
            .join(
                AgentConversationModel,
                and_(
                    AgentConversationModel.id == AgentEntryModel.conversation_id,
                    AgentConversationModel.user_id == AgentEntryModel.user_id,
                ),
            )
            .where(
                AgentEntryModel.id == entry_id,
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.kind.in_(HISTORY_INDEXED_KINDS),
                AgentConversationModel.deleted_at.is_(None),
            )
        )
        row = (await self.session.execute(statement)).first()
        return None if row is None else (row[0], row[1])

    async def get_neighbors(
        self,
        *,
        conversation_id: int,
        entry_id: int,
        before: int,
        after: int,
    ) -> tuple[list[AgentEntryModel], list[AgentEntryModel]]:
        """Return adjacent user/assistant messages in chronological order.

        Compaction summaries are never neighbours: they restate the messages
        around them.
        """
        before_rows: list[AgentEntryModel] = []
        if before > 0:
            statement = (
                select(AgentEntryModel)
                .where(
                    AgentEntryModel.user_id == self.user_id,
                    AgentEntryModel.conversation_id == conversation_id,
                    AgentEntryModel.kind.in_(HISTORY_MESSAGE_KINDS),
                    _outside_compaction_turn(),
                    AgentEntryModel.id < entry_id,
                )
                .order_by(AgentEntryModel.id.desc())
                .limit(before)
            )
            before_rows = list((await self.session.execute(statement)).scalars().all())
            before_rows.reverse()

        after_rows: list[AgentEntryModel] = []
        if after > 0:
            statement = (
                select(AgentEntryModel)
                .where(
                    AgentEntryModel.user_id == self.user_id,
                    AgentEntryModel.conversation_id == conversation_id,
                    AgentEntryModel.kind.in_(HISTORY_MESSAGE_KINDS),
                    _outside_compaction_turn(),
                    AgentEntryModel.id > entry_id,
                )
                .order_by(AgentEntryModel.id.asc())
                .limit(after)
            )
            after_rows = list((await self.session.execute(statement)).scalars().all())
        return before_rows, after_rows

    async def grep_messages(
        self,
        needles: Sequence[str],
        *,
        limit: int,
        exclude_conversation_id: int | None = None,
        speaker_ref: str | None = None,
        since: datetime | None = None,
    ) -> list[tuple[AgentEntryModel, AgentConversationModel]]:
        """Return the newest live messages whose text contains any of ``needles``.

        Each needle is a literal, case-insensitive substring: ``%``, ``_``, and
        the escape character are escaped, and every pattern is a bound
        parameter of one ``ILIKE ... OR ILIKE ...`` predicate over the message
        text extracted from the immutable ``model`` JSON, so a model can
        neither inject SQL nor turn a term into a wildcard. Only user and
        assistant entries and model-written compaction summaries of
        non-deleted conversations are searched (the rows ``history_message``
        reads; a compaction can match on its copied request log, which the
        service drops because its summary text does not contain the term);
        ``exclude_conversation_id`` leaves out the conversation that is
        asking. ``speaker_ref`` keeps only the replies one librarian said,
        from ``since`` on. RLS still applies. At most
        ``limit`` rows come back, newest first.
        """
        if not needles or limit <= 0:
            return []
        texts = func.jsonb_array_elements_text(
            func.jsonb_path_query_array(
                AgentEntryModel.model,
                literal(_STRING_CONTENT_PATH, JSONPATH),
            )
            .op("||")(
                func.jsonb_path_query_array(
                    AgentEntryModel.model,
                    literal(_PART_TEXT_PATH, JSONPATH),
                )
            )
            .op("||")(
                # ``data`` may be NULL; ``||`` with NULL would drop every text.
                func.coalesce(
                    func.jsonb_path_query_array(
                        AgentEntryModel.data,
                        literal(_FULL_SUMMARY_PATH, JSONPATH),
                    ),
                    literal_column("'[]'::jsonb"),
                )
            )
        ).table_valued("value")
        matches = or_(
            *(texts.c.value.ilike(like_pattern(needle), escape=LIKE_ESCAPE) for needle in needles)
        )
        filters = [
            AgentEntryModel.user_id == self.user_id,
            AgentEntryModel.kind.in_(HISTORY_INDEXED_KINDS),
            AgentEntryModel.model.is_not(None),
            AgentConversationModel.deleted_at.is_(None),
            # A compaction is searchable only when a model wrote its summary
            # (the rows the history indexer windows); a compaction turn's own
            # replies are not.
            or_(
                AgentEntryModel.kind != KIND_COMPACTION,
                AgentEntryModel.data["summary_source"].astext.in_(SEARCHABLE_SUMMARY_SOURCES),
            ),
            _outside_compaction_turn(),
            select(literal(1)).select_from(texts).where(matches).exists(),
        ]
        if exclude_conversation_id is not None:
            filters.append(AgentEntryModel.conversation_id != exclude_conversation_id)
        if speaker_ref is not None:
            filters.append(AgentEntryModel.kind == KIND_ASSISTANT)
            filters.append(AgentEntryModel.data["speaker"]["ref"].astext == speaker_ref)
        if since is not None:
            filters.append(AgentEntryModel.created_at >= since)
        statement = (
            select(AgentEntryModel, AgentConversationModel)
            .join(
                AgentConversationModel,
                and_(
                    AgentConversationModel.id == AgentEntryModel.conversation_id,
                    AgentConversationModel.user_id == AgentEntryModel.user_id,
                ),
            )
            .where(*filters)
            .order_by(AgentEntryModel.id.desc())
            .limit(limit)
        )
        return [
            (entry, conversation)
            for entry, conversation in (await self.session.execute(statement)).all()
        ]

    async def conversation_entry_ids(self, conversation_id: int) -> list[int]:
        """Return every indexable entry id in one conversation.

        The conversation may already be soft-deleted; this is used to retire
        its search windows.
        """
        statement = (
            select(AgentEntryModel.id)
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.conversation_id == conversation_id,
                AgentEntryModel.kind.in_(HISTORY_INDEXED_KINDS),
            )
            .order_by(AgentEntryModel.id)
        )
        return [int(entry_id) for entry_id in (await self.session.execute(statement)).scalars()]


__all__ = ["AgentHistoryRepository"]
