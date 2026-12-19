"""Ephemeral live view of a headless agent run (Valkey pub/sub port).

The worker publishes every ``AgentStreamEvent`` of a headless run to one
channel per run; the API's attach endpoint subscribes and forwards them to the
browser. Nothing here is durable: the transcript and ``agent_run`` stay the
source of truth, a lost event costs a UI update, and the client falls back to
polling the entries endpoint.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol


class RunEventBusUnavailable(RuntimeError):
    """Live run events are not available (no bus, or the subscription failed)."""


class RunEventBusProtocol(Protocol):
    """Publish and subscribe to one agent run's transport events."""

    async def publish_run_event(self, run_id: int, event: str, data: dict[str, Any]) -> None:
        """Publish one event. Implementations must never raise."""
        ...

    def subscribe_run(
        self,
        run_id: int,
    ) -> AbstractAsyncContextManager[AsyncIterator[tuple[str, dict[str, Any]]]]:
        """Open one dedicated subscription; raises ``RunEventBusUnavailable``."""
        ...


class NullRunEventBus:
    """No live view: publishing is a no-op and subscribing is unavailable."""

    async def publish_run_event(self, run_id: int, event: str, data: dict[str, Any]) -> None:
        del run_id, event, data

    def subscribe_run(
        self,
        run_id: int,
    ) -> AbstractAsyncContextManager[AsyncIterator[tuple[str, dict[str, Any]]]]:
        raise RunEventBusUnavailable(f"Live events are unavailable for run {run_id}.")


__all__ = ["NullRunEventBus", "RunEventBusProtocol", "RunEventBusUnavailable"]
