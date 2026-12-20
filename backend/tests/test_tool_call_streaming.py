"""Streamed tool-call argument fragments: providers, the fallback wrapper, and SSE.

Every chat client notifies its ``ChatStreamListener`` of tool-call argument
fragments (``on_tool_call_delta``); the agent turns them into display-only
``tool_call_delta`` SSE events. The provider tests run the official SDKs over
mock transports; the agent tests drive the real turn loop through
``FakeChatGenerator``. No live provider is contacted. The Gemini Interactions
path is covered in ``test_gemini_client.py``.
"""

import asyncio
import json
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.infrastructure.ai.anthropic_client import AnthropicClient
from app.infrastructure.ai.deepseek_client import DeepSeekClient
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatStreamListener,
    ToolCallDelta,
)
from app.module.agent.service import agent_service as agent_service_module
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_calls_result,
)
from app.module.knowledge.exception.domain_error import AiProviderError
from tests.anthropic_transport import install_anthropic_transport
from tests.openai_transport import install_openai_transport, sse_response


class _Recorder(ChatStreamListener):
    def __init__(self) -> None:
        self.text: list[str] = []
        self.calls: list[ToolCallDelta] = []

    async def on_text(self, delta: str) -> None:
        self.text.append(delta)

    async def on_tool_call_delta(self, delta: ToolCallDelta) -> None:
        self.calls.append(delta)


def _arguments_by_call(deltas: list[ToolCallDelta]) -> dict[int, str]:
    joined: dict[int, str] = {}
    for delta in deltas:
        joined[delta.index] = joined.get(delta.index, "") + delta.arguments
    return joined


# ---------------------------------------------------------------------------
# OpenAI SDK chat path (DeepSeek, OpenAI, OpenAI-compatible)
# ---------------------------------------------------------------------------


def test_openai_sdk_streams_tool_call_argument_fragments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def chunk(delta: dict[str, Any], finish: str | None = None) -> str:
        return "data: " + json.dumps(
            {"model": "deepseek-flash", "choices": [{"delta": delta, "finish_reason": finish}]}
        )

    def call(index: int, **function: str) -> dict[str, Any]:
        entry: dict[str, Any] = {"index": index, "function": function}
        if "name" in function:
            entry["id"] = f"call_{index}"
            entry["type"] = "function"
        return {"tool_calls": [entry]}

    lines = (
        chunk({"content": "Checking."}),
        chunk(call(0, name="run_code", arguments="")),
        chunk(call(0, arguments='{"code": "pri')),
        chunk(call(0, arguments='nt(1)"}')),
        chunk(call(1, name="search", arguments='{"q":')),
        chunk(call(1, arguments=' "x"}'), finish="tool_calls"),
        "data: [DONE]",
    )
    install_openai_transport(monkeypatch, lambda _request: sse_response(lines))
    client = DeepSeekClient(
        api_key="test-key",
        base_url="https://example.invalid",
        model="deepseek-flash",
        timeout_seconds=5.0,
        max_tokens=1_000,
        temperature=0.0,
    )
    recorder = _Recorder()
    result = asyncio.run(
        client.complete_chat([{"role": "user", "content": "Hi"}], [], listener=recorder)
    )

    assert recorder.text == ["Checking."]
    assert recorder.calls == [
        ToolCallDelta(0, "run_code", ""),
        ToolCallDelta(0, None, '{"code": "pri'),
        ToolCallDelta(0, None, 'nt(1)"}'),
        ToolCallDelta(1, "search", '{"q":'),
        ToolCallDelta(1, None, ' "x"}'),
    ]
    joined = _arguments_by_call(recorder.calls)
    # The fragments add up to exactly the arguments the result carries, at
    # the same positions.
    assert [call.raw_arguments for call in result.tool_calls] == [joined[0], joined[1]]
    assert result.tool_calls[0].arguments == {"code": "print(1)"}
    assert result.tool_calls[1].name == "search"


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------


def _anthropic_sse(events: list[dict[str, Any]]) -> httpx2.Response:
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body.encode()
    )


def test_anthropic_streams_input_json_fragments(monkeypatch: pytest.MonkeyPatch) -> None:
    def tool_block(index: int, call_id: str, name: str, *parts: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = [
            {
                "type": "content_block_start",
                "index": index,
                "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}},
            }
        ]
        events.extend(
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "input_json_delta", "partial_json": part},
            }
            for part in parts
        )
        events.append({"type": "content_block_stop", "index": index})
        return events

    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": "claude-sonnet-5",
                "usage": {"input_tokens": 10},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Looking."},
        },
        {"type": "content_block_stop", "index": 0},
        *tool_block(1, "toolu_a", "run_code", '{"code": ', '"x = 1"}'),
        *tool_block(2, "toolu_b", "search", '{"q": "y"}'),
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 9},
        },
        {"type": "message_stop"},
    ]
    install_anthropic_transport(monkeypatch, lambda _request: _anthropic_sse(events))
    client = AnthropicClient(
        api_key="test-key",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-5",
        timeout_seconds=5.0,
        max_tokens=2_000,
        chat_max_tokens=8_000,
    )
    recorder = _Recorder()
    result = asyncio.run(
        client.complete_chat([{"role": "user", "content": "Hi"}], [], listener=recorder)
    )

    # Positions count tool calls only (the text block is not one).
    assert recorder.calls == [
        ToolCallDelta(0, "run_code", ""),
        ToolCallDelta(0, None, '{"code": '),
        ToolCallDelta(0, None, '"x = 1"}'),
        ToolCallDelta(1, "search", ""),
        ToolCallDelta(1, None, '{"q": "y"}'),
    ]
    joined = _arguments_by_call(recorder.calls)
    assert [call.raw_arguments for call in result.tool_calls] == [joined[0], joined[1]]
    assert [call.name for call in result.tool_calls] == ["run_code", "search"]


# ---------------------------------------------------------------------------
# FallbackTextGenerator
# ---------------------------------------------------------------------------


class _ArgumentsThenFail:
    """A chat client that streams one tool-call fragment, then fails."""

    configured = True
    model_name = "fake-primary"
    max_output_tokens = 512

    def __init__(self, *, fail: bool = True) -> None:
        self.fail = fail
        self.calls = 0

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        del messages, tools, model, stream
        self.calls += 1
        if listener is not None:
            await listener.on_tool_call_delta(ToolCallDelta(0, "run_code", '{"code"'))
        if self.fail:
            raise AiProviderError("primary dropped", retryable=True)
        return ChatResult(text="", model=self.model_name)


class _Backup:
    configured = True
    model_name = "fake-backup"
    max_output_tokens = 512

    def __init__(self) -> None:
        self.calls = 0

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        del messages, tools, model, stream, listener
        self.calls += 1
        return ChatResult(text="backup", model=self.model_name)


def test_fallback_forwards_tool_deltas_and_counts_them_as_output() -> None:
    primary = _ArgumentsThenFail()
    backup = _Backup()
    generator = FallbackTextGenerator([("primary", primary), ("backup", backup)])
    recorder = _Recorder()

    with pytest.raises(AiProviderError):
        asyncio.run(
            generator.complete_chat(
                [{"role": "user", "content": "hi"}], [], stream=True, listener=recorder
            )
        )

    # The fragment reached the caller, so a backup would duplicate output.
    assert recorder.calls == [ToolCallDelta(0, "run_code", '{"code"')]
    assert backup.calls == 0


def test_fallback_without_a_listener_still_fails_over() -> None:
    primary = _ArgumentsThenFail()
    backup = _Backup()
    generator = FallbackTextGenerator([("primary", primary), ("backup", backup)])

    result = asyncio.run(generator.complete_chat([{"role": "user", "content": "hi"}], []))

    assert result.text == "backup"
    assert result.endpoint == "backup"
    assert backup.calls == 1


# ---------------------------------------------------------------------------
# Agent SSE
# ---------------------------------------------------------------------------


def _new_conversation(client: TestClient) -> int:
    response = client.post("/api/v1/agent/conversations", json={"title": "Tool deltas"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in body.split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) < 2 or not lines[0].startswith("event: "):
            continue
        events.append((lines[0].removeprefix("event: "), json.loads(lines[1][len("data: ") :])))
    return events


def test_agent_streams_tool_call_deltas_before_the_tool_events(client: TestClient) -> None:
    fake = FakeChatGenerator(
        [
            tool_calls_result(
                [("calculate", {"expression": "1 + 1"}), ("calculate", {"expression": "2 * 3"})],
                call_ids=["call_a", "call_b"],
                text="Let me compute.",
            ),
            text_result("Done."),
        ],
        chunk_size=8,
    )
    fake.stream_tool_arguments = True
    client.app.state.agent_chat_generator = fake
    conversation_id = _new_conversation(client)

    response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Compute twice."},
    )
    assert response.status_code == 200, response.text
    events = _events(response.text)
    names = [name for name, _data in events]

    deltas = [data for name, data in events if name == "tool_call_delta"]
    assert deltas
    for data in deltas:
        assert set(data) == {"call_index", "name", "arguments_delta"}
    # The name rides on each call's first fragment only.
    assert [data["name"] for data in deltas if data["name"] is not None] == [
        "calculate",
        "calculate",
    ]
    joined: dict[int, str] = {}
    for data in deltas:
        joined[data["call_index"]] = joined.get(data["call_index"], "") + data["arguments_delta"]
    assert json.loads(joined[0]) == {"expression": "1 + 1"}
    assert json.loads(joined[1]) == {"expression": "2 * 3"}

    # Every fragment precedes the step's message_end and tool events, and the
    # tool_start numbering matches call_index.
    last_delta = max(index for index, name in enumerate(names) if name == "tool_call_delta")
    assert last_delta < names.index("message_end")
    assert last_delta < names.index("tool_start")
    starts = [data for name, data in events if name == "tool_start"]
    assert [(data["parallel_index"], data["tool_call_id"]) for data in starts] == [
        (0, "call_a"),
        (1, "call_b"),
    ]

    # Display only: the fragments are never stored.
    detail = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    assert "tool_call_delta" not in json.dumps(detail)
    assert "arguments_delta" not in json.dumps(detail)


class _DeltaThenTransientFailure(FakeChatGenerator):
    """The first attempt streams a tool-call fragment and fails; the retry answers."""

    calls = 0

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        self.calls += 1
        if self.calls == 1:
            if listener is not None:
                await listener.on_tool_call_delta(ToolCallDelta(0, "calculate", '{"expr'))
            raise AiProviderError("HTTP 503", status_code=503, retryable=True)
        return await super().complete_chat(
            messages, tools, model=model, stream=stream, listener=listener
        )


def test_a_retry_after_a_tool_delta_discards_the_preview(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_service_module, "retry_delay", lambda error: 0.0)
    fake = _DeltaThenTransientFailure([text_result("Recovered.")])
    client.app.state.agent_chat_generator = fake
    conversation_id = _new_conversation(client)

    response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Try once more."},
    )
    assert response.status_code == 200, response.text
    events = _events(response.text)
    names = [name for name, _data in events]
    assert names.index("tool_call_delta") < names.index("step_retry")
    retry = next(data for name, data in events if name == "step_retry")
    assert retry["discarded"] is True
    assert fake.calls == 2
