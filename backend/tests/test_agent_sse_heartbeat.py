"""SSE framing for agent turns: heartbeats while quiet, order, and cleanup."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.module.agent.domain.agent_domain import AgentStreamEvent
from app.module.agent.router.conversation_router import SSE_HEARTBEAT_FRAME, _sse


async def _collect(stream: AsyncIterator[str]) -> list[str]:
    return [frame async for frame in stream]


def test_quiet_source_gets_comment_heartbeats_between_events() -> None:
    async def source() -> AsyncIterator[AgentStreamEvent]:
        yield AgentStreamEvent("run_start", {"run_id": 1})
        await asyncio.sleep(0.08)
        yield AgentStreamEvent("run_end", {"run_id": 1, "status": "completed"})

    frames = asyncio.run(_collect(_sse(source(), heartbeat_seconds=0.02)))

    assert frames[0] == 'event: run_start\ndata: {"run_id":1}\n\n'
    assert frames[-1] == (
        'event: run_end\ndata: {"run_id":1,"status":"completed"}\n\n'
    )
    beats = frames[1:-1]
    assert beats
    assert all(frame == SSE_HEARTBEAT_FRAME for frame in beats)
    assert SSE_HEARTBEAT_FRAME.startswith(":")


def test_busy_source_sends_no_heartbeat() -> None:
    async def source() -> AsyncIterator[AgentStreamEvent]:
        for index in range(3):
            yield AgentStreamEvent("message_delta", {"delta": str(index)})

    frames = asyncio.run(_collect(_sse(source(), heartbeat_seconds=5)))

    assert SSE_HEARTBEAT_FRAME not in frames
    assert len(frames) == 3


def test_source_error_propagates() -> None:
    async def source() -> AsyncIterator[AgentStreamEvent]:
        yield AgentStreamEvent("run_start", {"run_id": 1})
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(_collect(_sse(source(), heartbeat_seconds=5)))


def test_closing_the_response_cancels_the_source() -> None:
    cancelled = asyncio.Event()

    async def source() -> AsyncIterator[AgentStreamEvent]:
        try:
            yield AgentStreamEvent("run_start", {"run_id": 1})
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def run() -> None:
        stream = _sse(source(), heartbeat_seconds=5)
        first = await anext(stream)
        assert first.startswith("event: run_start")
        await asyncio.sleep(0)
        await stream.aclose()  # type: ignore[attr-defined]
        assert cancelled.is_set()

    asyncio.run(run())
