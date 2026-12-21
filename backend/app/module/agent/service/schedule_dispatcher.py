"""The schedule dispatcher: fire due schedules into their conversations.

It runs in the dedicated worker and reuses the wake-up path: one notification
entry appended to the schedule's conversation and one headless run
(``origin = schedule``) that the headless-run executor drives with the
account's full toolset.

One cycle claims one due schedule under a lease (maintenance session, ids and
a fence token only), then, in the owner's own session:

1. **Conversation.** Each schedule owns one conversation, titled with its
   name. If it was deleted, a new one is created first (in its own sessions,
   before the firing transaction) and its id is stored.
2. **Active run.** A ``running`` run postpones the firing by ``retry`` (the
   schedule is not advanced; it fires once when the run ends). A ``waiting``
   run is settled as cancelled and its pending approvals expire with the
   reason ``newer_run``: the new firing wins.
3. **Missed firings** coalesce: one firing stands for every occurrence that
   came while the worker was away (``merged_count``), and ``next_run_at``
   jumps to the next occurrence strictly after now. A ``once`` schedule has
   none, so its firing switches it off.
4. **Quota.** An account out of chat allowance gets a visible notice and no
   run; the firing is recorded with ``usage_limit_exceeded``.
5. Otherwise the notification entry, the headless run, and the advanced
   schedule commit in one transaction, so a schedule fires exactly once.

A "Run now" request fires the same way but never moves ``next_run_at``. A
disabled account's schedules do not fire: a due occurrence is skipped.
"""

import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.agent_domain import (
    CONVERSATION_ACTIVE,
    KIND_NOTICE,
    KIND_USER,
    RUN_RUNNING,
    EntryDraft,
)
from app.module.agent.domain.schedule_domain import (
    EXPIRED_NEWER_RUN,
    NOTICE_SCHEDULE_FAILED,
    RECURRENCE_ONCE,
    RUN_ORIGIN_SCHEDULE,
    SCHEDULE_DATA_KEY,
    Recurrence,
    count_occurrences,
    history_item,
    next_occurrence,
    render_notification,
    schedule_data,
    utc_offset_minutes,
    with_history,
)
from app.module.agent.domain.time_context_domain import current_time_block
from app.module.agent.exception.domain_error import AgentUsageLimitExceededError
from app.module.agent.model.agent_model import AgentConversationModel
from app.module.agent.model.agent_schedule_model import AgentScheduleModel
from app.module.agent.protocol.schedule_protocol import (
    AgentScheduleQueueProtocol,
    AgentScheduleRepositoryProtocol,
    ClaimedSchedule,
    ScheduleConversationFactory,
)
from app.module.agent.protocol.usage_quota_protocol import AgentQuotaProtocol
from app.module.agent.protocol.wakeup_protocol import AgentWakeupRepositoryProtocol
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
OwnerScope = Callable[[int, str], AbstractAsyncContextManager[AsyncSession]]
QueueFactory = Callable[[AsyncSession], AgentScheduleQueueProtocol]
RepositoryFactory = Callable[[AsyncSession, int], AgentScheduleRepositoryProtocol]
TranscriptFactory = Callable[[AsyncSession, int], AgentWakeupRepositoryProtocol]
QuotaFactory = Callable[[int], AgentQuotaProtocol]

STATUS_FIRED = "fired"
STATUS_USAGE_LIMIT = "usage_limit_exceeded"
STATUS_POSTPONED = "postponed"
STATUS_SKIPPED = "skipped"
STATUS_ACCOUNT_DISABLED = "account_disabled"
STATUS_LOST = "lost"
# Schedules handled per cycle at most.
SCHEDULES_PER_CYCLE = 20


@dataclass(frozen=True)
class ScheduleOutcome:
    """What one claimed schedule became (tests and logs)."""

    status: str
    run_id: int | None = None
    entry_id: int | None = None
    conversation_id: int | None = None


def recurrence_of(schedule: AgentScheduleModel) -> Recurrence:
    return Recurrence(
        kind=schedule.recurrence,
        time_zone=schedule.time_zone,
        time_of_day=schedule.time_of_day,
        weekdays=schedule.weekdays,
        interval_minutes=schedule.interval_minutes,
        anchor=schedule.anchor_at,
        run_date=schedule.run_date,
    )


class ScheduleDispatcher:
    """Fire due schedules: wait for running runs, then append and run."""

    def __init__(
        self,
        *,
        maintenance_scope: SessionScope,
        owner_scope: OwnerScope,
        queue: QueueFactory,
        repository: RepositoryFactory,
        transcript: TranscriptFactory,
        quota: QuotaFactory,
        conversations: ScheduleConversationFactory,
        retry: timedelta,
        lease: timedelta,
        server_timezone: str,
        poll_seconds: float = 2.0,
        on_run_created: Callable[[], None] | None = None,
    ) -> None:
        self.maintenance_scope = maintenance_scope
        self.owner_scope = owner_scope
        self.queue = queue
        self.repository = repository
        self.transcript = transcript
        self.quota = quota
        self.conversations = conversations
        self.retry = retry
        self.lease = lease
        self.server_timezone = server_timezone
        self.poll_seconds = max(0.05, poll_seconds)
        self.on_run_created = on_run_created

    # ----- loop ---------------------------------------------------------

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("agent schedule dispatcher started")
        while stop_event is None or not stop_event.is_set():
            try:
                await self.drain(SCHEDULES_PER_CYCLE)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("agent schedule cycle failed")
            if stop_event is None:
                await asyncio.sleep(self.poll_seconds)
                continue
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                pass

    async def drain(self, max_schedules: int = SCHEDULES_PER_CYCLE) -> list[ScheduleOutcome]:
        """Fire due schedules until none is due (or ``max_schedules`` were handled)."""
        outcomes: list[ScheduleOutcome] = []
        for _ in range(max(1, max_schedules)):
            outcome = await self.run_once()
            if outcome is None:
                break
            outcomes.append(outcome)
        return outcomes

    async def run_once(self) -> ScheduleOutcome | None:
        """Claim and fire one due schedule; ``None`` when nothing is due."""
        now = utcnow()
        async with self.maintenance_scope() as session:
            claimed = await self.queue(session).claim(now, now + self.lease)
        if claimed is None:
            return None
        try:
            outcome = await self.dispatch(claimed)
        except Exception:
            # The lease runs out and a later cycle claims the schedule again.
            logger.exception("agent schedule dispatch failed schedule_id=%s", claimed.schedule_id)
            return ScheduleOutcome(status="error")
        logger.info(
            "agent schedule dispatched schedule_id=%s status=%s run_id=%s conversation_id=%s",
            claimed.schedule_id,
            outcome.status,
            outcome.run_id,
            outcome.conversation_id,
        )
        if outcome.run_id is not None and self.on_run_created is not None:
            self.on_run_created()
        return outcome

    # ----- one schedule -------------------------------------------------

    async def dispatch(self, claimed: ClaimedSchedule) -> ScheduleOutcome:
        if not claimed.active_account:
            return await self._skip_disabled_account(claimed)

        # Reads and the conversation's creation happen before the firing
        # transaction; each opens its own session, so none is nested.
        chat_allowed = await self.quota(claimed.user_id).chat_allowed()
        async with self.owner_scope(claimed.user_id, claimed.role) as session:
            repository = self.repository(session, claimed.user_id)
            snapshot = await repository.held(claimed.schedule_id, claimed.token, lock=False)
            if snapshot is None:
                return ScheduleOutcome(status=STATUS_LOST)
            current = snapshot.conversation_id
            available = current is not None and await repository.conversation_available(current)
            title, locale = snapshot.name, snapshot.locale
        created: int | None = None
        if not available:
            created = await self.conversations(
                claimed.user_id, claimed.role, title=title, locale=locale
            )

        now = utcnow()
        async with self.owner_scope(claimed.user_id, claimed.role) as session:
            repository = self.repository(session, claimed.user_id)
            transcript = self.transcript(session, claimed.user_id)
            schedule = await repository.held(claimed.schedule_id, claimed.token, lock=True)
            if schedule is None:
                return ScheduleOutcome(status=STATUS_LOST)
            due_at = schedule.next_run_at if schedule.enabled else None
            requested = schedule.run_now_requested_at
            # A regular occurrence that is due wins (and absorbs a pending Run now).
            timed = due_at is not None and due_at <= now
            manual = not timed and requested is not None and requested <= now
            scheduled_for = due_at if timed else requested
            if scheduled_for is None or not (timed or manual):
                # Edited or paused since the claim: nothing is due any more.
                await repository.release(schedule)
                return ScheduleOutcome(status=STATUS_SKIPPED)

            conversation = await _first_active(transcript, [schedule.conversation_id, created])
            if conversation is None:
                await repository.release(schedule, retry_after=now + self.retry)
                return ScheduleOutcome(status=STATUS_POSTPONED)

            run = await repository.active_run(conversation.id)
            expired_run_id: int | None = None
            expired_ids: list[int] = []
            if run is not None:
                if run.status == RUN_RUNNING:
                    await repository.release(schedule, retry_after=now + self.retry)
                    return ScheduleOutcome(status=STATUS_POSTPONED, conversation_id=conversation.id)
                expired_ids = await repository.expire_waiting_run(
                    run, now=now, reason=EXPIRED_NEWER_RUN
                )
                expired_run_id = run.id

            recurrence = recurrence_of(schedule)
            next_run_at = schedule.next_run_at
            merged_count = 0
            if timed:
                merged_count = count_occurrences(recurrence, scheduled_for, now)
                next_run_at = _after_firing(recurrence, now)

            data = schedule_data(
                schedule_id=schedule.id,
                name=schedule.name,
                scheduled_for=scheduled_for,
                time_zone=schedule.time_zone,
                manual=manual,
                merged_count=merged_count,
                expired_run_id=expired_run_id,
                expired_approval_ids=expired_ids,
            )
            if not chat_allowed:
                entry = await transcript.append_entry(
                    conversation,
                    EntryDraft(
                        kind=KIND_NOTICE,
                        messages=[],
                        data={
                            "reason": NOTICE_SCHEDULE_FAILED,
                            "error_code": STATUS_USAGE_LIMIT,
                            "error_detail": AgentUsageLimitExceededError.DETAIL,
                            SCHEDULE_DATA_KEY: data,
                        },
                    ),
                    now=now,
                    background=True,
                )
                await repository.record_firing(
                    schedule,
                    now=now,
                    next_run_at=next_run_at,
                    conversation_id=conversation.id,
                    history=with_history(
                        schedule.history,
                        history_item(
                            at=now,
                            scheduled_for=scheduled_for,
                            manual=manual,
                            merged_count=merged_count,
                            entry_id=entry.id,
                            conversation_id=conversation.id,
                            run_id=None,
                            error_code=STATUS_USAGE_LIMIT,
                        ),
                    ),
                )
                return ScheduleOutcome(
                    status=STATUS_USAGE_LIMIT, entry_id=entry.id, conversation_id=conversation.id
                )

            entry = await transcript.append_entry(
                conversation,
                EntryDraft(
                    kind=KIND_USER,
                    messages=[
                        {
                            "role": "user",
                            "content": render_notification(
                                name=schedule.name,
                                instruction=schedule.instruction,
                                scheduled_for=scheduled_for,
                                time_zone=schedule.time_zone,
                                manual=manual,
                                merged_count=merged_count,
                                expired_approvals=len(expired_ids),
                            ),
                        }
                    ],
                    data=self._entry_data(data, schedule.time_zone, now),
                ),
                now=now,
                # Every firing marks the conversation unread, even when the
                # run later finds nothing new.
                background=True,
            )
            created_run = await transcript.create_wakeup_run(
                conversation.id,
                entry.id,
                now=now,
                origin=RUN_ORIGIN_SCHEDULE,
                schedule_id=schedule.id,
            )
            await repository.record_firing(
                schedule,
                now=now,
                next_run_at=next_run_at,
                conversation_id=conversation.id,
                history=with_history(
                    schedule.history,
                    history_item(
                        at=now,
                        scheduled_for=scheduled_for,
                        manual=manual,
                        merged_count=merged_count,
                        entry_id=entry.id,
                        conversation_id=conversation.id,
                        run_id=created_run.id,
                        error_code=None,
                    ),
                ),
            )
            return ScheduleOutcome(
                status=STATUS_FIRED,
                run_id=created_run.id,
                entry_id=entry.id,
                conversation_id=conversation.id,
            )

    def _entry_data(
        self, data: dict[str, object], time_zone: str, now: datetime
    ) -> dict[str, object]:
        """``data.schedule`` plus the clock in the schedule's own time zone."""
        offset = utc_offset_minutes(time_zone, now)
        return {
            SCHEDULE_DATA_KEY: data,
            "client_timezone": time_zone,
            "client_utc_offset_minutes": offset,
            "time_context": current_time_block(
                now=now,
                client_timezone=time_zone,
                client_utc_offset_minutes=offset,
                server_timezone=self.server_timezone,
            ),
        }

    async def _skip_disabled_account(self, claimed: ClaimedSchedule) -> ScheduleOutcome:
        """A disabled account's due occurrence is skipped, never fired."""
        now = utcnow()
        async with self.owner_scope(claimed.user_id, claimed.role) as session:
            repository = self.repository(session, claimed.user_id)
            schedule = await repository.held(claimed.schedule_id, claimed.token, lock=True)
            if schedule is None:
                return ScheduleOutcome(status=STATUS_LOST)
            next_run_at = schedule.next_run_at
            if schedule.enabled and next_run_at is not None and next_run_at <= now:
                next_run_at = _after_firing(recurrence_of(schedule), now)
            await repository.record_firing(
                schedule,
                now=now,
                next_run_at=next_run_at,
                conversation_id=None,
                history=None,
            )
        return ScheduleOutcome(status=STATUS_ACCOUNT_DISABLED)


def _after_firing(recurrence: Recurrence, now: datetime) -> datetime | None:
    """The next occurrence once a due one fired or was skipped; a once schedule has none."""
    if recurrence.kind == RECURRENCE_ONCE:
        return None
    return next_occurrence(recurrence, now)


async def _first_active(
    transcript: AgentWakeupRepositoryProtocol, ids: list[int | None]
) -> AgentConversationModel | None:
    """The first of ``ids`` that is a live, active conversation, locked."""
    for conversation_id in ids:
        if conversation_id is None:
            continue
        conversation = await transcript.lock_conversation(conversation_id)
        if conversation is not None and conversation.status == CONVERSATION_ACTIVE:
            return conversation
    return None


__all__ = ["ScheduleDispatcher", "ScheduleOutcome", "recurrence_of"]
