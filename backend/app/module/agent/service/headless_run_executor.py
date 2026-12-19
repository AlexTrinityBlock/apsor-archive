"""Headless agent runs: the same turn loop, driven by the worker with no browser.

A wake-up (or any future server-side cause) creates an ``agent_run`` with
``headless = true`` and no attempt token. This executor, a loop in the
dedicated worker, claims such a run once in a maintenance session (ids and a
fence token only), builds the owner's ``AgentService`` outside any HTTP
request, and drives ``stream_turn`` exactly as the SSE endpoint does: the
same approvals, quotas, tool registry, MCP, compaction, and append-only
transcript. Every ``AgentStreamEvent`` is published, best effort, on the
run's live channel for the attach endpoint.

While it runs, a heartbeat renews the lease (fenced by the attempt token) and
reads ``abort_requested``; a stop request cancels the loop task, which settles
the run as ``cancelled`` exactly like a client disconnect. A run whose lease
runs out (the worker died) is failed as ``interrupted`` by
``recover_stale``; it is never re-run, because a step may have half-happened.

A run that pauses for approval ends here as ``waiting``. The person resumes it
through the ordinary approval endpoints, which run the rest request-bound.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.agent_domain import RUN_CANCELLED, RUN_FAILED, AgentStreamEvent
from app.module.agent.exception.domain_error import (
    AgentConversationNotFoundError,
    AgentError,
    AgentNotConfiguredError,
    AgentRunNotFoundError,
    AgentUsageLimitExceededError,
    ModelNotAssignedError,
    ProviderInactiveError,
)
from app.module.agent.protocol.run_event_bus_protocol import RunEventBusProtocol
from app.module.agent.protocol.wakeup_protocol import AgentRunQueueProtocol, ClaimedRun
from app.module.agent.service.agent_service import AgentService
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
RunQueueFactory = Callable[[AsyncSession], AgentRunQueueProtocol]
# Builds the owner's agent service for one conversation, outside any request.
ServiceFactory = Callable[[int, str, int], Awaitable[AgentService]]

_START_ERROR_CODES: tuple[tuple[type[AgentError], str], ...] = (
    (ModelNotAssignedError, "model_not_assigned"),
    (ProviderInactiveError, "provider_inactive"),
    (AgentNotConfiguredError, "agent_not_configured"),
    (AgentUsageLimitExceededError, "usage_limit_exceeded"),
    (AgentConversationNotFoundError, "agent_conversation_not_found"),
    (AgentRunNotFoundError, "agent_run_not_found"),
)


def _start_error_code(exc: AgentError) -> str:
    for kind, code in _START_ERROR_CODES:
        if isinstance(exc, kind):
            return code
    return "agent_error"


class HeadlessRunExecutor:
    """Claim headless runs and drive each through the ordinary turn loop."""

    def __init__(
        self,
        *,
        maintenance_scope: SessionScope,
        queue: RunQueueFactory,
        service_factory: ServiceFactory,
        bus: RunEventBusProtocol,
        lease: timedelta,
        poll_seconds: float = 1.0,
        concurrency: int = 4,
    ) -> None:
        self.maintenance_scope = maintenance_scope
        self.queue = queue
        self.service_factory = service_factory
        self.bus = bus
        self.lease = lease
        self.poll_seconds = max(0.05, poll_seconds)
        self.concurrency = max(1, concurrency)
        # Seconds between two lease renewals (and abort checks).
        self.heartbeat_seconds = max(0.2, min(1.0, lease.total_seconds() / 3))
        self._nudge = asyncio.Event()

    def nudge(self) -> None:
        """Look for a new run now instead of at the next poll (in-process hint)."""
        self._nudge.set()

    # ----- loop ---------------------------------------------------------

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        logger.info("headless agent run executor started")
        tasks: set[asyncio.Task[None]] = set()
        try:
            while stop_event is None or not stop_event.is_set():
                try:
                    await self.recover_stale()
                    while len(tasks) < self.concurrency:
                        claimed = await self._claim()
                        if claimed is None:
                            break
                        task = asyncio.create_task(
                            self.process(claimed), name=f"headless-run-{claimed.run_id}"
                        )
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("headless run cycle failed")
                await self._wait(stop_event)
        finally:
            for task in list(tasks):
                task.cancel()
            for task in list(tasks):
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def _wait(self, stop_event: asyncio.Event | None) -> None:
        self._nudge.clear()
        waiters = [asyncio.ensure_future(self._nudge.wait())]
        if stop_event is not None:
            waiters.append(asyncio.ensure_future(stop_event.wait()))
        try:
            await asyncio.wait(waiters, timeout=self.poll_seconds, return_when="FIRST_COMPLETED")
        finally:
            for waiter in waiters:
                waiter.cancel()

    async def run_once(self) -> bool:
        """Recover, then run at most one claimable run to its end (tests, ``--once``)."""
        await self.recover_stale()
        claimed = await self._claim()
        if claimed is None:
            return False
        await self.process(claimed)
        return True

    async def drain(self, max_runs: int = 20) -> int:
        ran = 0
        for _ in range(max(1, max_runs)):
            if not await self.run_once():
                break
            ran += 1
        return ran

    async def _claim(self) -> ClaimedRun | None:
        now = utcnow()
        async with self.maintenance_scope() as session:
            return await self.queue(session).claim(now, now + self.lease)

    async def recover_stale(self) -> int:
        async with self.maintenance_scope() as session:
            failed = await self.queue(session).recover_stale(utcnow())
        for run_id in failed:
            logger.warning("headless run lease expired run_id=%s now=failed", run_id)
            await self.bus.publish_run_event(
                run_id, "run_end", {"run_id": run_id, "status": RUN_FAILED}
            )
        return len(failed)

    # ----- one run ------------------------------------------------------

    async def process(self, claimed: ClaimedRun) -> None:
        run_id = claimed.run_id
        try:
            service = await self.service_factory(
                claimed.user_id, claimed.role, claimed.conversation_id
            )
        except Exception:
            logger.exception("headless run could not be composed run_id=%s", run_id)
            return
        try:
            turn = await service.begin_headless(claimed.conversation_id, run_id)
        except AgentError as exc:
            code = _start_error_code(exc)
            logger.info("headless run could not start run_id=%s code=%s", run_id, code)
            await service.fail_headless(claimed.conversation_id, run_id, code=code, detail=str(exc))
            await self._publish(
                run_id, AgentStreamEvent("error", {"code": code, "detail": str(exc)})
            )
            await self._publish(
                run_id, AgentStreamEvent("run_end", {"run_id": run_id, "status": RUN_FAILED})
            )
            await self._release(service, claimed)
            return

        logger.info(
            "headless run started run_id=%s conversation_id=%s",
            run_id,
            claimed.conversation_id,
        )
        ended = False

        async def pump() -> None:
            nonlocal ended
            async for event in service.stream_turn(turn):
                if event.event == "run_end":
                    ended = True
                await self._publish(run_id, event)

        task = asyncio.create_task(pump(), name=f"headless-run-loop-{run_id}")
        heartbeat = asyncio.create_task(
            self._heartbeat(service, claimed, task), name=f"headless-run-lease-{run_id}"
        )
        try:
            with suppress(asyncio.CancelledError):
                await task
        except Exception:
            # The loop settles its own failures; this is only a safety net.
            logger.exception("headless run loop raised run_id=%s", run_id)
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            if task.cancelled() and not ended:
                await self._publish(
                    run_id,
                    AgentStreamEvent("run_end", {"run_id": run_id, "status": RUN_CANCELLED}),
                )
            await self._release(service, claimed)
        logger.info("headless run ended run_id=%s", run_id)

    async def _heartbeat(
        self,
        service: AgentService,
        claimed: ClaimedRun,
        task: asyncio.Task[None],
    ) -> None:
        """Renew the lease; cancel the loop on a stop request or a lost lease."""
        while not task.done():
            await asyncio.sleep(self.heartbeat_seconds)
            try:
                held, abort = await service.repository.renew_headless_lease(
                    claimed.run_id, claimed.token, until=utcnow() + self.lease
                )
            except Exception as exc:
                logger.warning(
                    "headless run lease renewal failed run_id=%s (%s)",
                    claimed.run_id,
                    type(exc).__name__,
                )
                continue
            if not held:
                # Settled meanwhile (the loop finished, or recovery failed it).
                if not task.done():
                    logger.info("headless run no longer held run_id=%s", claimed.run_id)
                    task.cancel()
                return
            if abort:
                logger.info("headless run stop requested run_id=%s", claimed.run_id)
                task.cancel()
                return

    async def _release(self, service: AgentService, claimed: ClaimedRun) -> None:
        try:
            await service.repository.release_headless_run(
                claimed.conversation_id, claimed.run_id, claimed.token, now=utcnow()
            )
        except Exception as exc:
            logger.warning(
                "headless run release failed run_id=%s (%s)", claimed.run_id, type(exc).__name__
            )

    async def _publish(self, run_id: int, event: AgentStreamEvent) -> None:
        try:
            await self.bus.publish_run_event(run_id, event.event, event.data)
        except Exception as exc:  # the bus must never fail a run
            logger.warning("headless run publish failed run_id=%s (%s)", run_id, type(exc).__name__)


__all__ = ["HeadlessRunExecutor"]
