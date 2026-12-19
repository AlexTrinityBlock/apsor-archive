"""SQL for headless runs and wake-ups: worker claims and owner-scoped writes.

``AgentRunQueueRepository`` and ``AgentWakeupQueueRepository`` run only in the
worker's maintenance session. They claim and recover rows across owners and
return ids, the owner's role, and fence tokens only, never transcript text.
``AgentWakeupRepository`` runs in the owner's RLS session and repeats the
owner predicate in SQL; it writes the notification entry, the wake-up run,
and the wake-up rows' outcome in one transaction.
"""

from collections.abc import Sequence
from datetime import datetime
from uuid import uuid4

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.agent_domain import (
    ACTIVE_RUN_STATUSES,
    KIND_USER,
    RUN_FAILED,
    RUN_RUNNING,
    EntryDraft,
)
from app.module.agent.domain.wakeup_domain import WAKEUP_DATA_KEY
from app.module.agent.model.agent_model import (
    AGENT_COMMIT_SEQUENCE,
    AgentConversationModel,
    AgentEntryModel,
    AgentRunModel,
)
from app.module.agent.model.agent_wakeup_model import (
    WAKEUP_OPEN_STATUSES,
    AgentWakeupModel,
)
from app.module.agent.protocol.wakeup_protocol import ClaimedRun, ClaimedWakeup

RUN_ORIGIN_WAKEUP = "wakeup"
INTERRUPTED_DETAIL = "The worker stopped while this run was active."

# ``app_user`` is an auth table outside RLS; the claim reads the owner's role
# and whether the account is active, never anything else.
_ACCOUNT = text("SELECT role, is_active FROM app_user WHERE id = :user_id")


async def _account(session: AsyncSession, user_id: int) -> tuple[str, bool] | None:
    row = (await session.execute(_ACCOUNT, {"user_id": user_id})).first()
    if row is None:
        return None
    return str(row[0]), bool(row[1])


class AgentRunQueueRepository:
    """Claim and recover headless runs across owners (maintenance session only)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def claim(self, now: datetime, lease_until: datetime) -> ClaimedRun | None:
        """Lease the oldest never-claimed headless run (``FOR UPDATE SKIP LOCKED``)."""
        candidate = (
            select(AgentRunModel.id)
            .where(
                AgentRunModel.headless.is_(True),
                AgentRunModel.status == RUN_RUNNING,
                AgentRunModel.attempt_token.is_(None),
            )
            .order_by(AgentRunModel.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        token = str(uuid4())
        row = (
            await self.session.execute(
                update(AgentRunModel)
                .where(AgentRunModel.id == candidate)
                .values(attempt_token=token, lease_expires_at=lease_until)
                .returning(
                    AgentRunModel.id,
                    AgentRunModel.user_id,
                    AgentRunModel.conversation_id,
                )
                .execution_options(synchronize_session=False)
            )
        ).first()
        if row is None:
            return None
        account = await _account(self.session, int(row.user_id))
        return ClaimedRun(
            run_id=int(row.id),
            user_id=int(row.user_id),
            role=account[0] if account is not None else "user",
            conversation_id=int(row.conversation_id),
            token=token,
        )

    async def recover_stale(self, now: datetime) -> list[int]:
        """Fail headless runs whose executor's lease ran out, as ``interrupted``."""
        rows = (
            await self.session.execute(
                update(AgentRunModel)
                .where(
                    AgentRunModel.headless.is_(True),
                    AgentRunModel.status == RUN_RUNNING,
                    AgentRunModel.attempt_token.is_not(None),
                    AgentRunModel.lease_expires_at < now,
                )
                .values(
                    status=RUN_FAILED,
                    error_code="interrupted",
                    error_detail=INTERRUPTED_DETAIL,
                    finished_at=now,
                    lease_expires_at=None,
                )
                .returning(AgentRunModel.id)
                .execution_options(synchronize_session=False)
            )
        ).all()
        return [int(row.id) for row in rows]


class AgentWakeupQueueRepository:
    """Claim due wake-ups across owners (maintenance session only)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def claim(self, now: datetime, lease_until: datetime) -> ClaimedWakeup | None:
        """Lease every open wake-up of the origin run of the oldest due one."""
        free = or_(
            AgentWakeupModel.lease_expires_at.is_(None),
            AgentWakeupModel.lease_expires_at < now,
        )
        candidate = (
            await self.session.execute(
                select(
                    AgentWakeupModel.user_id,
                    AgentWakeupModel.conversation_id,
                    AgentWakeupModel.origin_run_id,
                )
                .where(
                    AgentWakeupModel.status.in_(WAKEUP_OPEN_STATUSES),
                    AgentWakeupModel.deliver_after <= now,
                    free,
                )
                .order_by(AgentWakeupModel.deliver_after, AgentWakeupModel.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).first()
        if candidate is None:
            return None
        token = str(uuid4())
        await self.session.execute(
            update(AgentWakeupModel)
            .where(
                AgentWakeupModel.user_id == candidate.user_id,
                AgentWakeupModel.origin_run_id == candidate.origin_run_id,
                AgentWakeupModel.status.in_(WAKEUP_OPEN_STATUSES),
                free,
            )
            .values(attempt_token=token, lease_expires_at=lease_until)
            .execution_options(synchronize_session=False)
        )
        account = await _account(self.session, int(candidate.user_id))
        return ClaimedWakeup(
            user_id=int(candidate.user_id),
            role=account[0] if account is not None else "user",
            active_account=account is not None and account[1],
            conversation_id=int(candidate.conversation_id),
            origin_run_id=int(candidate.origin_run_id),
            token=token,
        )


class AgentWakeupRepository:
    """One owner's wake-ups and the transcript writes that deliver them."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def owned_group(self, origin_run_id: int, token: str) -> list[AgentWakeupModel]:
        """The open wake-ups this claim still holds, locked, oldest first."""
        statement = (
            select(AgentWakeupModel)
            .where(
                AgentWakeupModel.user_id == self.user_id,
                AgentWakeupModel.origin_run_id == origin_run_id,
                AgentWakeupModel.status.in_(WAKEUP_OPEN_STATUSES),
                AgentWakeupModel.attempt_token == token,
            )
            .order_by(AgentWakeupModel.id)
            .with_for_update()
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def lock_conversation(self, conversation_id: int) -> AgentConversationModel | None:
        """The conversation, locked like a message turn locks it; ``None`` if gone."""
        conversation = (
            await self.session.execute(
                select(AgentConversationModel)
                .where(
                    AgentConversationModel.id == conversation_id,
                    AgentConversationModel.user_id == self.user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if conversation is None or conversation.deleted_at is not None:
            return None
        return conversation

    async def has_active_run(self, conversation_id: int) -> bool:
        statement = (
            select(AgentRunModel.id)
            .where(
                AgentRunModel.conversation_id == conversation_id,
                AgentRunModel.user_id == self.user_id,
                AgentRunModel.status.in_(ACTIVE_RUN_STATUSES),
            )
            .limit(1)
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def run_user_entry_id(self, run_id: int) -> int | None:
        statement = select(AgentRunModel.user_entry_id).where(
            AgentRunModel.id == run_id,
            AgentRunModel.user_id == self.user_id,
        )
        value = (await self.session.execute(statement)).scalar_one_or_none()
        return int(value) if value is not None else None

    async def last_real_user_entry(self, conversation_id: int) -> AgentEntryModel | None:
        """The newest ``pi.user`` entry the person wrote (not a wake-up notification)."""
        statement = (
            select(AgentEntryModel)
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.conversation_id == conversation_id,
                AgentEntryModel.kind == KIND_USER,
                AgentEntryModel.data[WAKEUP_DATA_KEY].is_(None),
            )
            .order_by(AgentEntryModel.id.desc())
            .limit(1)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def automatic_count_since(self, conversation_id: int, after_entry_id: int) -> int:
        """Wake-up notifications (automatic continuations) after an entry id."""
        statement = (
            select(func.count())
            .select_from(AgentEntryModel)
            .where(
                AgentEntryModel.user_id == self.user_id,
                AgentEntryModel.conversation_id == conversation_id,
                AgentEntryModel.kind == KIND_USER,
                AgentEntryModel.id > after_entry_id,
                AgentEntryModel.data[WAKEUP_DATA_KEY].is_not(None),
            )
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def append_entry(
        self,
        conversation: AgentConversationModel,
        draft: EntryDraft,
        *,
        now: datetime,
        background: bool,
    ) -> AgentEntryModel:
        """Append one entry with its own commit sequence value (no run)."""
        commit_seq = int(
            (
                await self.session.execute(
                    text("SELECT nextval(:name)"), {"name": AGENT_COMMIT_SEQUENCE.name}
                )
            ).scalar_one()
        )
        entry = AgentEntryModel(
            user_id=self.user_id,
            conversation_id=conversation.id,
            commit_seq=commit_seq,
            kind=draft.kind,
            model=draft.messages,
            data=draft.data,
            created_at=now,
        )
        self.session.add(entry)
        await self.session.flush()
        conversation.last_entry_at = entry.created_at
        conversation.updated_at = now
        if background:
            conversation.background_activity_at = now
        return entry

    async def create_wakeup_run(
        self,
        conversation_id: int,
        entry_id: int,
        *,
        now: datetime,
    ) -> AgentRunModel:
        """A headless, never-claimed run answering the notification entry."""
        run = AgentRunModel(
            user_id=self.user_id,
            conversation_id=conversation_id,
            request_id=None,
            user_entry_id=entry_id,
            purpose="message",
            origin=RUN_ORIGIN_WAKEUP,
            headless=True,
            status=RUN_RUNNING,
            last_entry_id=entry_id,
            started_at=now,
            created_at=now,
        )
        self.session.add(run)
        await self.session.flush()
        return run

    async def settle(
        self,
        rows: Sequence[AgentWakeupModel],
        *,
        status: str,
        now: datetime,
        reason: str | None = None,
        delivered_run_id: int | None = None,
    ) -> None:
        for row in rows:
            row.status = status
            row.reason = reason
            row.delivered_at = now
            row.delivered_run_id = delivered_run_id
            row.attempt_token = None
            row.lease_expires_at = None
        await self.session.flush()

    async def postpone(
        self,
        rows: Sequence[AgentWakeupModel],
        *,
        status: str,
        deliver_after: datetime,
    ) -> None:
        """Release the claim and look again at ``deliver_after``."""
        for row in rows:
            row.status = status
            row.deliver_after = deliver_after
            row.attempt_token = None
            row.lease_expires_at = None
        await self.session.flush()


__all__ = [
    "RUN_ORIGIN_WAKEUP",
    "AgentRunQueueRepository",
    "AgentWakeupQueueRepository",
    "AgentWakeupRepository",
]
