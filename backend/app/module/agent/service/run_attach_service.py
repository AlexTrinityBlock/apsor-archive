"""Attach to a run the browser did not start: a snapshot, then live events.

The stream subscribes to the run's live channel first and reads the snapshot
second, so no event published in between is lost (one may repeat an entry the
snapshot already has; clients dedupe by entry id). It ends at a terminal
state. Because the bus is best effort, the run's status is also read again
whenever the channel has been quiet for a while, so a lost ``run_end`` still
ends the stream. Without a bus the client gets the snapshot and a
``live_unavailable`` event, and polls the entries endpoint instead.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, suppress
from typing import Any

from app.module.agent.domain.agent_domain import RUN_RUNNING, AgentStreamEvent
from app.module.agent.protocol.run_event_bus_protocol import (
    RunEventBusProtocol,
    RunEventBusUnavailable,
)
from app.module.agent.schema.agent_schema import AgentRunSchema
from app.module.agent.service.agent_service import AgentService

logger = logging.getLogger(__name__)

# Read the run's status again after this long without an event.
STATUS_CHECK_SECONDS = 5.0

_EVENT = "event"
_CLOSED = "closed"


class AgentRunAttachService:
    """One account's attach streams (the agent service is owner-bound)."""

    def __init__(
        self,
        *,
        agent_service: AgentService,
        bus: RunEventBusProtocol,
        status_check_seconds: float = STATUS_CHECK_SECONDS,
    ) -> None:
        self.agent_service = agent_service
        self.bus = bus
        self.status_check_seconds = max(0.05, status_check_seconds)

    async def check(self, conversation_id: int, run_id: int) -> AgentRunSchema:
        """Raise the ordinary 404s before a stream starts."""
        return await self.agent_service.run_status(conversation_id, run_id)

    async def stream(self, conversation_id: int, run_id: int) -> AsyncIterator[AgentStreamEvent]:
        async with AsyncExitStack() as stack:
            try:
                events = await stack.enter_async_context(self.bus.subscribe_run(run_id))
            except RunEventBusUnavailable:
                async for event in self._without_live(conversation_id, run_id):
                    yield event
                return

            snapshot = await self.agent_service.run_snapshot(conversation_id, run_id, live=True)
            yield AgentStreamEvent("snapshot", snapshot.model_dump(mode="json"))
            if snapshot.run.status != RUN_RUNNING:
                yield _run_end(run_id, snapshot.run.status)
                return

            queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

            async def pump() -> None:
                try:
                    async for item in events:
                        await queue.put((_EVENT, item))
                finally:
                    await queue.put((_CLOSED, None))

            task = asyncio.create_task(pump())
            try:
                while True:
                    try:
                        kind, item = await asyncio.wait_for(queue.get(), self.status_check_seconds)
                    except TimeoutError:
                        status = await self._status(conversation_id, run_id)
                        if status != RUN_RUNNING:
                            yield _run_end(run_id, status)
                            return
                        continue
                    if kind == _CLOSED:
                        # The subscription ended: report what the row says.
                        status = await self._status(conversation_id, run_id)
                        if status != RUN_RUNNING:
                            yield _run_end(run_id, status)
                        else:
                            yield AgentStreamEvent("live_unavailable", {"run_id": run_id})
                        return
                    name, data = item
                    yield AgentStreamEvent(name, data)
                    if name == "run_end":
                        return
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def _status(self, conversation_id: int, run_id: int) -> str:
        return (await self.agent_service.run_status(conversation_id, run_id)).status

    async def _without_live(
        self, conversation_id: int, run_id: int
    ) -> AsyncIterator[AgentStreamEvent]:
        snapshot = await self.agent_service.run_snapshot(conversation_id, run_id, live=False)
        yield AgentStreamEvent("snapshot", snapshot.model_dump(mode="json"))
        if snapshot.run.status != RUN_RUNNING:
            yield _run_end(run_id, snapshot.run.status)
        else:
            yield AgentStreamEvent("live_unavailable", {"run_id": run_id})


def _run_end(run_id: int, status: str) -> AgentStreamEvent:
    return AgentStreamEvent("run_end", {"run_id": run_id, "status": status})


__all__ = ["STATUS_CHECK_SECONDS", "AgentRunAttachService"]
