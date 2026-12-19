"""Live events of headless agent runs: Valkey pub/sub, or in-process queues.

``ValkeyRunEventBus`` reuses the cache URL. Every subscription owns its own
``PubSub`` connection, exactly like the ingestion progress bus. Nothing is
durable; a failure is logged by exception type only and never fails a run.

``InMemoryRunEventBus`` serves a single process (the API's opt-in worker dev
mode and the tests), where the worker loops and the attach endpoint share one
event loop.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.client import PubSub

from app.module.agent.protocol.run_event_bus_protocol import (
    NullRunEventBus,
    RunEventBusProtocol,
    RunEventBusUnavailable,
)

logger = logging.getLogger(__name__)

RUN_CHANNEL_PREFIX = "apsor:agent-run:events:"
# Events one slow in-process subscriber may hold before newer ones are dropped.
_QUEUE_LIMIT = 2_000


def run_channel(run_id: int) -> str:
    """Return the one channel name for an agent run."""
    return f"{RUN_CHANNEL_PREFIX}{run_id}"


def _encode(event: str, data: dict[str, Any]) -> str:
    return json.dumps({"event": event, "data": data}, ensure_ascii=False, separators=(",", ":"))


def _decode(raw: object) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(raw, (str, bytes)):
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    event, data = value.get("event"), value.get("data")
    if not isinstance(event, str) or not isinstance(data, dict):
        return None
    return event, data


class ValkeyRunEventBus:
    """Publish and subscribe to agent run events on Valkey."""

    def __init__(self, url: str) -> None:
        self._client = Redis.from_url(url, decode_responses=True)

    async def publish_run_event(self, run_id: int, event: str, data: dict[str, Any]) -> None:
        try:
            await self._client.publish(run_channel(run_id), _encode(event, data))
        except Exception as exc:
            logger.warning(
                "Could not publish agent run event run_id=%d (%s)", run_id, type(exc).__name__
            )

    @asynccontextmanager
    async def subscribe_run(
        self,
        run_id: int,
    ) -> AsyncIterator[AsyncIterator[tuple[str, dict[str, Any]]]]:
        pubsub = self._client.pubsub()
        try:
            await pubsub.subscribe(run_channel(run_id))
        except Exception as exc:
            with suppress(Exception):
                await pubsub.aclose()
            raise RunEventBusUnavailable("Could not subscribe to the run's events.") from exc
        try:
            yield self._events(pubsub)
        finally:
            with suppress(Exception):
                await pubsub.aclose()

    async def _events(self, pubsub: PubSub) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                decoded = _decode(message.get("data"))
                if decoded is not None:
                    yield decoded
        except Exception as exc:
            logger.warning("Agent run subscription ended (%s)", type(exc).__name__)

    async def close(self) -> None:
        with suppress(Exception):
            await self._client.aclose()


class InMemoryRunEventBus:
    """One process's run events, fanned out to in-process subscriber queues."""

    def __init__(self) -> None:
        self._subscribers: dict[int, set[asyncio.Queue[tuple[str, dict[str, Any]]]]] = {}

    async def publish_run_event(self, run_id: int, event: str, data: dict[str, Any]) -> None:
        # A JSON round trip gives every subscriber its own copy, as Valkey would.
        decoded = _decode(_encode(event, data))
        if decoded is None:
            return
        for queue in list(self._subscribers.get(run_id, ())):
            with suppress(asyncio.QueueFull):
                queue.put_nowait(decoded)

    @asynccontextmanager
    async def subscribe_run(
        self,
        run_id: int,
    ) -> AsyncIterator[AsyncIterator[tuple[str, dict[str, Any]]]]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(_QUEUE_LIMIT)
        self._subscribers.setdefault(run_id, set()).add(queue)
        try:
            yield self._events(queue)
        finally:
            subscribers = self._subscribers.get(run_id)
            if subscribers is not None:
                subscribers.discard(queue)
                if not subscribers:
                    self._subscribers.pop(run_id, None)

    @staticmethod
    async def _events(
        queue: asyncio.Queue[tuple[str, dict[str, Any]]],
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        while True:
            yield await queue.get()

    async def close(self) -> None:
        self._subscribers.clear()


def build_run_event_bus(cache_url: str, *, single_process: bool) -> RunEventBusProtocol:
    """Valkey when configured; in-process queues only when the worker runs in the API."""
    normalized = cache_url.strip().lower()
    if normalized and normalized not in {"memory://", "none"}:
        return ValkeyRunEventBus(cache_url)
    if single_process:
        return InMemoryRunEventBus()
    return NullRunEventBus()


__all__ = [
    "RUN_CHANNEL_PREFIX",
    "InMemoryRunEventBus",
    "ValkeyRunEventBus",
    "build_run_event_bus",
    "run_channel",
]
