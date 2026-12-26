"""SQL for daily schedules: the worker's cross-owner claim and owner-scoped rows.

``AgentScheduleQueueRepository`` runs only in the worker's maintenance session
and returns ids, the owner's role, whether the account is active, and a fence
token, never a schedule's name or instruction. ``AgentScheduleRepository``
runs in the owner's RLS session (the API request, or the dispatcher's owner
transaction) and repeats the owner predicate in SQL.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.agent_domain import (
    ACTIVE_RUN_STATUSES,
    CONVERSATION_ACTIVE,
    RUN_WAITING,
)
from app.module.agent.domain.schedule_domain import EXPIRED_SCHEDULE_DELETED
from app.module.agent.model.agent_model import (
    AgentConversationModel,
    AgentEntryModel,
    AgentRunModel,
)
from app.module.agent.model.agent_schedule_model import AgentScheduleModel
from app.module.agent.protocol.schedule_protocol import (
    ClaimedSchedule,
    ScheduleRunFacts,
    ScheduleRunState,
)
from app.module.agent.repository.agent_repository import cancel_waiting_run

# ``app_user`` is an auth table outside RLS; the claim reads the owner's role
# and whether the account is active, never anything else.
_ACCOUNT = text("SELECT role, is_active FROM app_user WHERE id = :user_id")
# One transaction-local lock per account serializes creates against the limit.
_ACCOUNT_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('agent_schedule:' || :id, 0))")


class AgentScheduleQueueRepository:
    """Claim due schedules across owners (maintenance session only)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def claim(self, now: datetime, lease_until: datetime) -> ClaimedSchedule | None:
        """Lease the most overdue due schedule (``FOR UPDATE SKIP LOCKED``).

        A schedule is due when it is enabled and ``next_run_at`` has come, or a
        Run now request waits; a postponed one waits for ``retry_after``.
        """
        due = or_(
            (AgentScheduleModel.enabled.is_(True)) & (AgentScheduleModel.next_run_at <= now),
            AgentScheduleModel.run_now_requested_at <= now,
        )
        candidate = (
            await self.session.execute(
                select(AgentScheduleModel.id, AgentScheduleModel.user_id)
                .where(
                    due,
                    or_(
                        AgentScheduleModel.retry_after.is_(None),
                        AgentScheduleModel.retry_after <= now,
                    ),
                    or_(
                        AgentScheduleModel.lease_expires_at.is_(None),
                        AgentScheduleModel.lease_expires_at < now,
                    ),
                )
                .order_by(
                    func.least(
                        AgentScheduleModel.next_run_at, AgentScheduleModel.run_now_requested_at
                    ),
                    AgentScheduleModel.id,
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).first()
        if candidate is None:
            return None
        token = str(uuid4())
        await self.session.execute(
            update(AgentScheduleModel)
            .where(AgentScheduleModel.id == candidate.id)
            .values(attempt_token=token, lease_expires_at=lease_until)
            .execution_options(synchronize_session=False)
        )
        account = (await self.session.execute(_ACCOUNT, {"user_id": candidate.user_id})).first()
        return ClaimedSchedule(
            schedule_id=int(candidate.id),
            user_id=int(candidate.user_id),
            role=str(account[0]) if account is not None else "user",
            active_account=account is not None and bool(account[1]),
            token=token,
        )


class AgentScheduleRepository:
    """One owner's schedules and the run rows they touch."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    # ----- the API -----------------------------------------------------

    async def list_owned(self) -> list[AgentScheduleModel]:
        statement = (
            select(AgentScheduleModel)
            .where(AgentScheduleModel.user_id == self.user_id)
            .order_by(AgentScheduleModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def count(self) -> int:
        statement = select(func.count()).where(AgentScheduleModel.user_id == self.user_id)
        return int((await self.session.execute(statement)).scalar_one())

    async def lock_account(self) -> None:
        """Serialize this account's creates until the transaction ends."""
        await self.session.execute(_ACCOUNT_LOCK, {"id": str(self.user_id)})

    async def get(self, schedule_id: int, *, lock: bool = False) -> AgentScheduleModel | None:
        statement = select(AgentScheduleModel).where(
            AgentScheduleModel.id == schedule_id,
            AgentScheduleModel.user_id == self.user_id,
        )
        if lock:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def add(self, schedule: AgentScheduleModel) -> AgentScheduleModel:
        schedule.user_id = self.user_id
        self.session.add(schedule)
        await self.session.flush()
        return schedule

    async def delete(self, schedule: AgentScheduleModel) -> None:
        await self.session.delete(schedule)
        await self.session.flush()

    async def rename_conversation(self, conversation_id: int, title: str, *, now: datetime) -> None:
        await self.session.execute(
            update(AgentConversationModel)
            .where(
                AgentConversationModel.id == conversation_id,
                AgentConversationModel.user_id == self.user_id,
                AgentConversationModel.deleted_at.is_(None),
            )
            .values(title=title, updated_at=now)
            .execution_options(synchronize_session=False)
        )

    async def set_conversation_endpoint(
        self, conversation_id: int, endpoint_id: int | None
    ) -> None:
        """Mirror the schedule's chosen endpoint onto its conversation."""
        await self.session.execute(
            update(AgentConversationModel)
            .where(
                AgentConversationModel.id == conversation_id,
                AgentConversationModel.user_id == self.user_id,
            )
            .values(chat_provider_config_id=endpoint_id)
            .execution_options(synchronize_session=False)
        )

    async def expire_schedule_runs(self, schedule_id: int, *, now: datetime) -> list[int]:
        """Cancel the schedule's waiting runs; their approvals expire (``schedule_deleted``)."""
        runs = (
            (
                await self.session.execute(
                    select(AgentRunModel)
                    .where(
                        AgentRunModel.user_id == self.user_id,
                        AgentRunModel.schedule_id == schedule_id,
                        AgentRunModel.status == RUN_WAITING,
                    )
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        expired: list[int] = []
        for run in runs:
            expired += await cancel_waiting_run(
                self.session,
                run,
                user_id=self.user_id,
                now=now,
                detail="The schedule was deleted.",
                expired_reason=EXPIRED_SCHEDULE_DELETED,
            )
        await self.session.flush()
        return expired

    async def run_states(self, run_ids: Sequence[int]) -> dict[int, ScheduleRunState]:
        if not run_ids:
            return {}
        rows = await self.session.execute(
            select(AgentRunModel.id, AgentRunModel.status, AgentRunModel.error_code).where(
                AgentRunModel.user_id == self.user_id,
                AgentRunModel.id.in_(list(run_ids)),
            )
        )
        return {
            int(row.id): ScheduleRunState(status=str(row.status), error_code=row.error_code)
            for row in rows
        }

    async def run_facts(self, run_id: int) -> ScheduleRunFacts | None:
        """The run's origin and the browser zone on its message; ``None`` when not found."""
        row = (
            await self.session.execute(
                select(AgentRunModel.origin, AgentEntryModel.data)
                .outerjoin(
                    AgentEntryModel,
                    (AgentEntryModel.id == AgentRunModel.user_entry_id)
                    & (AgentEntryModel.user_id == AgentRunModel.user_id),
                )
                .where(AgentRunModel.id == run_id, AgentRunModel.user_id == self.user_id)
            )
        ).first()
        if row is None:
            return None
        data = row.data if isinstance(row.data, dict) else {}
        zone = data.get("client_timezone")
        return ScheduleRunFacts(
            origin=str(row.origin),
            client_timezone=zone if isinstance(zone, str) and zone else None,
        )

    # ----- the dispatcher ----------------------------------------------

    async def held(self, schedule_id: int, token: str, *, lock: bool) -> AgentScheduleModel | None:
        """The schedule while this claim still holds it; ``None`` once lost."""
        statement = select(AgentScheduleModel).where(
            AgentScheduleModel.id == schedule_id,
            AgentScheduleModel.user_id == self.user_id,
            AgentScheduleModel.attempt_token == token,
        )
        if lock:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def conversation_available(self, conversation_id: int) -> bool:
        statement = select(AgentConversationModel.id).where(
            AgentConversationModel.id == conversation_id,
            AgentConversationModel.user_id == self.user_id,
            AgentConversationModel.deleted_at.is_(None),
            AgentConversationModel.status == CONVERSATION_ACTIVE,
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def active_run(self, conversation_id: int) -> AgentRunModel | None:
        """The conversation's running or waiting run, locked; ``None`` when idle."""
        statement = (
            select(AgentRunModel)
            .where(
                AgentRunModel.conversation_id == conversation_id,
                AgentRunModel.user_id == self.user_id,
                AgentRunModel.status.in_(ACTIVE_RUN_STATUSES),
            )
            .order_by(AgentRunModel.id.desc())
            .limit(1)
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def expire_waiting_run(
        self, run: AgentRunModel, *, now: datetime, reason: str
    ) -> list[int]:
        expired = await cancel_waiting_run(
            self.session,
            run,
            user_id=self.user_id,
            now=now,
            detail="A newer run of the schedule started.",
            expired_reason=reason,
        )
        await self.session.flush()
        return expired

    async def release(
        self,
        schedule: AgentScheduleModel,
        *,
        retry_after: datetime | None = None,
    ) -> None:
        """End the claim; a postponed firing looks again at ``retry_after``."""
        schedule.attempt_token = None
        schedule.lease_expires_at = None
        schedule.retry_after = retry_after
        await self.session.flush()

    async def record_firing(
        self,
        schedule: AgentScheduleModel,
        *,
        now: datetime,
        next_run_at: datetime | None,
        conversation_id: int | None,
        history: list[dict[str, Any]] | None,
    ) -> None:
        """Advance the schedule and end the claim, in the firing's transaction.

        No next occurrence (a ``once`` schedule that has fired) switches it off.
        """
        schedule.next_run_at = next_run_at
        if next_run_at is None:
            schedule.enabled = False
        schedule.run_now_requested_at = None
        schedule.retry_after = None
        schedule.attempt_token = None
        schedule.lease_expires_at = None
        if conversation_id is not None:
            if conversation_id != schedule.conversation_id:
                # A new conversation starts with the schedule's chosen endpoint.
                await self.session.execute(
                    update(AgentConversationModel)
                    .where(
                        AgentConversationModel.id == conversation_id,
                        AgentConversationModel.user_id == schedule.user_id,
                    )
                    .values(chat_provider_config_id=schedule.chat_provider_config_id)
                    .execution_options(synchronize_session=False)
                )
            schedule.conversation_id = conversation_id
        if history is not None:
            schedule.history = history
        await self.session.flush()


__all__ = ["AgentScheduleQueueRepository", "AgentScheduleRepository"]
