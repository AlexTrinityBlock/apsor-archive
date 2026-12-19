"""The wake-up dispatcher: deliver finished background work back to the agent.

It runs in the dedicated worker and knows nothing of how the work was done:
the producer (a trigger on ``url_download``) records one ``agent_wakeup`` row
per finished job, and the dispatcher only reads those rows and asks the
background-work probe what the origin run still has running.

One cycle claims every open wake-up of one origin run under one lease
(maintenance session, ids only), then, in the owner's own session:

1. **Barrier.** While another job of that run is still running, the rows wait
   (``waiting_barrier``) until the producer releases them or the TTL
   (download timeout plus a margin) runs out; then what finished is delivered
   and the rest is reported as timed out.
2. **Active run.** While the conversation has a running or waiting run of any
   kind, the rows wait ``retry`` seconds (no busy loop).
3. **Cap.** Counting automatic continuations since the person's last real
   message, the ``max_per_chain``-th one is not run: a visible notice is
   appended instead (no model call) and the rows become ``capped``.
4. **Quota.** An account out of chat allowance gets a notice and ``failed``.
5. Otherwise one notification entry is appended (append-only; the person's
   intervening message, if any, marks the delivery ``merged``) and a headless
   run (``origin = wakeup``) is created in the same transaction; the executor
   then runs it.

Every notice and notification also carries the results in ``model``, so the
agent sees them at the person's next turn even when it was not woken.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.agent_domain import KIND_NOTICE, KIND_USER, EntryDraft
from app.module.agent.domain.time_context_domain import current_time_block
from app.module.agent.domain.wakeup_domain import (
    NOTICE_WAKEUP_CAPPED,
    NOTICE_WAKEUP_FAILED,
    WAKEUP_DATA_KEY,
    WAKEUP_INSTRUCTION,
    WAKEUP_MERGED_INSTRUCTION,
    WAKEUP_PAUSED_INSTRUCTION,
    WakeupResult,
    render_notification,
    result_from_payload,
    timed_out_result,
    wakeup_data,
)
from app.module.agent.exception.domain_error import AgentUsageLimitExceededError
from app.module.agent.model.agent_wakeup_model import (
    WAKEUP_CANCELED,
    WAKEUP_CAPPED,
    WAKEUP_DELIVERED,
    WAKEUP_FAILED,
    WAKEUP_MERGED,
    WAKEUP_PENDING,
    WAKEUP_WAITING_BARRIER,
)
from app.module.agent.protocol.usage_quota_protocol import AgentQuotaProtocol
from app.module.agent.protocol.wakeup_protocol import (
    AgentWakeupQueueProtocol,
    AgentWakeupRepositoryProtocol,
    BackgroundWorkProbeProtocol,
    ClaimedWakeup,
    UnfinishedWork,
)
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
OwnerScope = Callable[[int, str], AbstractAsyncContextManager[AsyncSession]]
WakeupQueueFactory = Callable[[AsyncSession], AgentWakeupQueueProtocol]
WakeupRepositoryFactory = Callable[[AsyncSession, int], AgentWakeupRepositoryProtocol]
ProbeFactory = Callable[[int, str], BackgroundWorkProbeProtocol]
QuotaFactory = Callable[[int], AgentQuotaProtocol]

# Why a wake-up ended without a run (``agent_wakeup.reason``).
REASON_MAX_PER_CHAIN = "max_per_chain"
REASON_USAGE_LIMIT = "usage_limit_exceeded"
REASON_CONVERSATION_UNAVAILABLE = "conversation_unavailable"
REASON_ACCOUNT_DISABLED = "account_disabled"
REASON_DISABLED = "wakeups_disabled"
# Rows claimed per cycle at most (each is one origin run's whole group).
GROUPS_PER_CYCLE = 20


@dataclass(frozen=True)
class DispatchOutcome:
    """What one claimed group became (tests and logs)."""

    status: str
    run_id: int | None = None
    entry_id: int | None = None


class WakeupDispatcher:
    """Deliver due wake-ups: wait at the barrier and for active runs, cap, run."""

    def __init__(
        self,
        *,
        maintenance_scope: SessionScope,
        owner_scope: OwnerScope,
        queue: WakeupQueueFactory,
        repository: WakeupRepositoryFactory,
        probe: ProbeFactory,
        quota: QuotaFactory,
        max_per_chain: int,
        barrier_ttl: timedelta,
        retry: timedelta,
        lease: timedelta,
        server_timezone: str,
        enabled: bool = True,
        poll_seconds: float = 2.0,
        on_run_created: Callable[[], None] | None = None,
    ) -> None:
        self.maintenance_scope = maintenance_scope
        self.owner_scope = owner_scope
        self.queue = queue
        self.repository = repository
        self.probe = probe
        self.quota = quota
        self.max_per_chain = max(1, max_per_chain)
        self.barrier_ttl = barrier_ttl
        self.retry = retry
        self.lease = lease
        self.server_timezone = server_timezone
        self.enabled = enabled
        self.poll_seconds = max(0.05, poll_seconds)
        self.on_run_created = on_run_created
        self._nudge = asyncio.Event()

    def nudge(self) -> None:
        """Look for due wake-ups now instead of at the next poll (in-process hint)."""
        self._nudge.set()

    # ----- loop ---------------------------------------------------------

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("agent wake-up dispatcher started")
        while stop_event is None or not stop_event.is_set():
            try:
                await self.drain(GROUPS_PER_CYCLE)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("agent wake-up cycle failed")
            self._nudge.clear()
            waiters = [asyncio.ensure_future(self._nudge.wait())]
            if stop_event is not None:
                waiters.append(asyncio.ensure_future(stop_event.wait()))
            try:
                await asyncio.wait(
                    waiters, timeout=self.poll_seconds, return_when="FIRST_COMPLETED"
                )
            finally:
                for waiter in waiters:
                    waiter.cancel()

    async def drain(self, max_groups: int = GROUPS_PER_CYCLE) -> list[DispatchOutcome]:
        """Dispatch due groups until none is due (or ``max_groups`` were handled)."""
        outcomes: list[DispatchOutcome] = []
        for _ in range(max(1, max_groups)):
            outcome = await self.run_once()
            if outcome is None:
                break
            outcomes.append(outcome)
        return outcomes

    async def run_once(self) -> DispatchOutcome | None:
        """Claim and dispatch one due group; ``None`` when nothing is due."""
        now = utcnow()
        async with self.maintenance_scope() as session:
            claimed = await self.queue(session).claim(now, now + self.lease)
        if claimed is None:
            return None
        try:
            outcome = await self.dispatch(claimed)
        except Exception:
            # The lease runs out and another cycle claims the rows again.
            logger.exception(
                "agent wake-up dispatch failed origin_run_id=%s", claimed.origin_run_id
            )
            return DispatchOutcome(status="error")
        logger.info(
            "agent wake-up dispatched origin_run_id=%s conversation_id=%s status=%s run_id=%s",
            claimed.origin_run_id,
            claimed.conversation_id,
            outcome.status,
            outcome.run_id,
        )
        if outcome.run_id is not None and self.on_run_created is not None:
            self.on_run_created()
        return outcome

    # ----- one group ----------------------------------------------------

    async def dispatch(self, claimed: ClaimedWakeup) -> DispatchOutcome:
        if not self.enabled or not claimed.active_account:
            reason = REASON_DISABLED if not self.enabled else REASON_ACCOUNT_DISABLED
            return await self._cancel(claimed, reason)

        # Reads outside the delivery transaction; each opens its own session.
        unfinished = list(
            await self.probe(claimed.user_id, claimed.role).unfinished(claimed.origin_run_id)
        )
        chat_allowed = await self.quota(claimed.user_id).chat_allowed()

        now = utcnow()
        async with self.owner_scope(claimed.user_id, claimed.role) as session:
            repository = self.repository(session, claimed.user_id)
            rows = await repository.owned_group(claimed.origin_run_id, claimed.token)
            if not rows:
                return DispatchOutcome(status="lost")

            deadline = min(row.created_at for row in rows) + self.barrier_ttl
            if unfinished and now < deadline:
                await repository.postpone(
                    rows, status=WAKEUP_WAITING_BARRIER, deliver_after=deadline
                )
                return DispatchOutcome(status=WAKEUP_WAITING_BARRIER)

            conversation = await repository.lock_conversation(claimed.conversation_id)
            if conversation is None or conversation.status != "active":
                await repository.settle(
                    rows, status=WAKEUP_CANCELED, now=now, reason=REASON_CONVERSATION_UNAVAILABLE
                )
                return DispatchOutcome(status=WAKEUP_CANCELED)

            if await repository.has_active_run(conversation.id):
                await repository.postpone(
                    rows, status=WAKEUP_PENDING, deliver_after=now + self.retry
                )
                return DispatchOutcome(status="postponed")

            results = [result_from_payload(row.payload or {}) for row in rows]
            results.extend(_timed_out(unfinished))
            last_user = await repository.last_real_user_entry(conversation.id)
            last_user_id = last_user.id if last_user is not None else 0
            origin_entry_id = await repository.run_user_entry_id(claimed.origin_run_id) or 0
            merged = last_user_id > origin_entry_id
            count = await repository.automatic_count_since(conversation.id, last_user_id)
            ids = [row.id for row in rows]

            if count >= self.max_per_chain:
                entry = await repository.append_entry(
                    conversation,
                    _notice_draft(
                        NOTICE_WAKEUP_CAPPED,
                        results,
                        data=wakeup_data(
                            wakeup_ids=ids,
                            origin_run_id=claimed.origin_run_id,
                            results=results,
                            merged=merged,
                            count=count,
                            max_per_chain=self.max_per_chain,
                        ),
                    ),
                    now=now,
                    background=True,
                )
                await repository.settle(
                    rows, status=WAKEUP_CAPPED, now=now, reason=REASON_MAX_PER_CHAIN
                )
                return DispatchOutcome(status=WAKEUP_CAPPED, entry_id=entry.id)

            data = wakeup_data(
                wakeup_ids=ids,
                origin_run_id=claimed.origin_run_id,
                results=results,
                merged=merged,
                count=count + 1,
                max_per_chain=self.max_per_chain,
            )
            if not chat_allowed:
                entry = await repository.append_entry(
                    conversation,
                    _notice_draft(
                        NOTICE_WAKEUP_FAILED,
                        results,
                        data=data,
                        error_code=REASON_USAGE_LIMIT,
                        error_detail=AgentUsageLimitExceededError.DETAIL,
                    ),
                    now=now,
                    background=True,
                )
                await repository.settle(
                    rows, status=WAKEUP_FAILED, now=now, reason=REASON_USAGE_LIMIT
                )
                return DispatchOutcome(status=WAKEUP_FAILED, entry_id=entry.id)

            clock = last_user.data if last_user is not None else None
            client_timezone, client_offset = _client_clock(clock)
            entry_data: dict[str, object] = {
                WAKEUP_DATA_KEY: data,
                "client_timezone": client_timezone,
                "client_utc_offset_minutes": client_offset,
                "time_context": current_time_block(
                    now=now,
                    client_timezone=client_timezone,
                    client_utc_offset_minutes=client_offset,
                    server_timezone=self.server_timezone,
                ),
            }
            instruction = WAKEUP_MERGED_INSTRUCTION if merged else WAKEUP_INSTRUCTION
            entry = await repository.append_entry(
                conversation,
                EntryDraft(
                    kind=KIND_USER,
                    messages=[
                        {
                            "role": "user",
                            "content": render_notification(results, instruction=instruction),
                        }
                    ],
                    data=dict(entry_data),
                ),
                now=now,
                background=False,
            )
            run = await repository.create_wakeup_run(conversation.id, entry.id, now=now)
            status = WAKEUP_MERGED if merged else WAKEUP_DELIVERED
            await repository.settle(rows, status=status, now=now, delivered_run_id=run.id)
            return DispatchOutcome(status=status, run_id=run.id, entry_id=entry.id)

    async def _cancel(self, claimed: ClaimedWakeup, reason: str) -> DispatchOutcome:
        now = utcnow()
        async with self.owner_scope(claimed.user_id, claimed.role) as session:
            repository = self.repository(session, claimed.user_id)
            rows = await repository.owned_group(claimed.origin_run_id, claimed.token)
            if rows:
                await repository.settle(rows, status=WAKEUP_CANCELED, now=now, reason=reason)
        return DispatchOutcome(status=WAKEUP_CANCELED)


def _client_clock(data: object) -> tuple[str | None, int | None]:
    """The person's clock as their last message reported it."""
    if not isinstance(data, dict):
        return None, None
    timezone = data.get("client_timezone")
    offset = data.get("client_utc_offset_minutes")
    return (
        timezone if isinstance(timezone, str) and timezone else None,
        offset if isinstance(offset, int) and not isinstance(offset, bool) else None,
    )


def _timed_out(unfinished: Sequence[UnfinishedWork]) -> list[WakeupResult]:
    return [
        timed_out_result(download_id=work.download_id, url=work.url, path=work.path)
        for work in unfinished
    ]


def _notice_draft(
    reason: str,
    results: Sequence[WakeupResult],
    *,
    data: dict[str, object],
    error_code: str | None = None,
    error_detail: str | None = None,
) -> EntryDraft:
    """A visible notice that also hands the agent the results at the next turn."""
    notice: dict[str, object] = {"reason": reason, WAKEUP_DATA_KEY: data}
    if reason == NOTICE_WAKEUP_CAPPED:
        notice["count"] = data.get("count")
        notice["max_per_chain"] = data.get("max_per_chain")
    if error_code is not None:
        notice["error_code"] = error_code
        notice["error_detail"] = error_detail
    return EntryDraft(
        kind=KIND_NOTICE,
        messages=[
            {
                "role": "user",
                "content": render_notification(results, instruction=WAKEUP_PAUSED_INSTRUCTION),
            }
        ],
        data=notice,
    )


__all__ = ["DispatchOutcome", "WakeupDispatcher"]
