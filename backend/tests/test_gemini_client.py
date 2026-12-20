"""Offline contract tests for the native Gemini adapter on the Interactions API.

``GeminiClient`` hands the official ``google-genai`` SDK an ``httpx2`` client
built by ``gemini_client._http_client``; the tests wrap that function so the
production client (no redirects, no telemetry header) runs over
``httpx2.MockTransport``, and the SDK's own ``client.aio.interactions`` builds
every request and parses every response and SSE stream. No test opens a
socket. The cases cover stateless request building (steps, tools, thinking),
streamed text, thought summaries, and function-call argument fragments,
thought-signature round trips (including transcripts the earlier
``generate_content`` adapter stored), usage, JSON mode, effort mapping, the
mapping of SDK errors onto the failover errors, and the absence of SDK
retries.
"""

import asyncio
import base64
import json
import logging
import os
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from app.infrastructure.ai import gemini_client
from app.infrastructure.ai.gemini_client import GeminiClient
from app.infrastructure.ai.gemini_vision import GeminiVisionExtractor
from app.infrastructure.ai.provider_factory import ProviderFactory
from app.infrastructure.config.settings import Settings
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatStreamListener,
    ChatToolCall,
    ToolCallDelta,
)
from app.module.agent.service.agent_service import _assistant_message
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
)

KEY = "gemini-test-secret-key-0000"
_PRODUCTION_HTTP_CLIENT = gemini_client._http_client
Handler = Callable[[httpx2.Request], httpx2.Response]
INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"


@pytest.fixture(autouse=True)
def _fresh_learned_state() -> None:
    gemini_client._CAP_UNSUPPORTED.clear()
    gemini_client._THINKING_UNSUPPORTED.clear()
    gemini_client._ARGUMENT_STREAM_UNSUPPORTED.clear()


def _install(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx2.Request]:
    """Route every SDK request through ``handler``; return the requests seen."""
    seen: list[httpx2.Request] = []

    def recording(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    def factory(**options: Any) -> httpx2.AsyncClient:
        return _PRODUCTION_HTTP_CLIENT(transport=httpx2.MockTransport(recording), **options)

    monkeypatch.setattr(gemini_client, "_http_client", factory)
    return seen


def _client(**overrides: Any) -> GeminiClient:
    options: dict[str, Any] = {
        "api_key": KEY,
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-4-carbon",
        "timeout_seconds": 5.0,
        "max_tokens": 2000,
        "chat_max_tokens": None,
    }
    options.update(overrides)
    return GeminiClient(**options)


def _interaction(
    steps: list[dict[str, Any]],
    *,
    status: str = "completed",
    usage: dict[str, int] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "int-1",
        "status": status,
        "model": "gemini-4-carbon",
        "steps": steps,
    }
    if usage is not None:
        body["usage"] = usage
    body.update(extra)
    return body


def _text_step(text: str) -> dict[str, Any]:
    return {"type": "model_output", "content": [{"type": "text", "text": text}]}


def _ok(steps: list[dict[str, Any]], **options: Any) -> Handler:
    return lambda _request: httpx2.Response(200, json=_interaction(steps, **options))


def _sse(events: list[dict[str, Any]]) -> httpx2.Response:
    body = "".join(
        f"event: {event['event_type']}\ndata: {json.dumps(event)}\n\n" for event in events
    )
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body.encode()
    )


def _created() -> dict[str, Any]:
    return {
        "event_type": "interaction.created",
        "interaction": {"id": "int-1", "status": "in_progress", "model": "gemini-4-carbon"},
    }


def _completed(status: str = "completed", usage: dict[str, int] | None = None) -> dict[str, Any]:
    interaction: dict[str, Any] = {"id": "int-1", "status": status}
    if usage is not None:
        interaction["usage"] = usage
    return {"event_type": "interaction.completed", "interaction": interaction}


def _body(request: httpx2.Request) -> dict[str, Any]:
    parsed = json.loads(request.content)
    assert isinstance(parsed, dict)
    return parsed


def _error(status: int, message: str, state: str, **extra: Any) -> httpx2.Response:
    error: dict[str, Any] = {"code": status, "message": message, "status": state}
    error.update(extra)
    return httpx2.Response(status, json={"error": error})


class _Recorder(ChatStreamListener):
    def __init__(self) -> None:
        self.text: list[str] = []
        self.reasoning: list[str] = []
        self.calls: list[ToolCallDelta] = []

    async def on_text(self, delta: str) -> None:
        self.text.append(delta)

    async def on_reasoning(self, delta: str) -> None:
        self.reasoning.append(delta)

    async def on_tool_call_delta(self, delta: ToolCallDelta) -> None:
        self.calls.append(delta)


SEARCH_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search",
        "description": "Search the archive.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 1}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}


# ---------------------------------------------------------------------------
# Text and JSON
# ---------------------------------------------------------------------------


def test_complete_text_request_shape_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch,
        _ok(
            [_text_step("Hello")],
            usage={
                "total_input_tokens": 10,
                "total_cached_tokens": 4,
                "total_output_tokens": 3,
                "total_thought_tokens": 2,
                "total_tokens": 15,
            },
        ),
    )
    result = asyncio.run(_client(reasoning_effort="low").complete_text("System.", "Hi"))

    assert result.text == "Hello"
    assert result.model == "gemini-4-carbon"
    assert result.usage["prompt_tokens"] == 10
    assert result.usage["cached_tokens"] == 4
    assert result.usage["prompt_cache_hit_tokens"] == 4
    assert result.usage["input_tokens"] == 6
    assert result.usage["completion_tokens"] == 5
    assert result.usage["reasoning_tokens"] == 2
    assert result.usage["total_tokens"] == 15
    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == INTERACTIONS_URL
    assert request.headers["x-goog-api-key"] == KEY
    # The SDK's host-describing telemetry header is dropped.
    assert "x-goog-api-client" not in request.headers
    body = _body(request)
    # Stateless: nothing is stored server-side and nothing is chained.
    assert body["store"] is False
    assert "previous_interaction_id" not in body
    assert "background" not in body
    assert "stream" not in body
    assert body["model"] == "gemini-4-carbon"
    assert body["input"] == [{"type": "user_input", "content": [{"type": "text", "text": "Hi"}]}]
    assert body["system_instruction"] == "System."
    # Background calls do not ask for thought summaries.
    assert body["generation_config"] == {"max_output_tokens": 2000, "thinking_level": "low"}
    assert "tools" not in body
    assert "response_mime_type" not in body


def test_complete_json_uses_the_json_mime_type(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _ok([_text_step('{"ok": true}')]))
    result = asyncio.run(_client().complete_json("Extract.", "text"))

    assert json.loads(result.text) == {"ok": True}
    assert _body(seen[0])["response_mime_type"] == "application/json"


def test_invalid_json_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _ok([_text_step("not json")]))
    with pytest.raises(AiProviderError, match="invalid JSON"):
        asyncio.run(_client().complete_json("Extract.", "text"))


def test_versioned_base_url_resolves_to_the_same_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(monkeypatch, _ok([_text_step("OK")]))
    asyncio.run(
        _client(base_url="https://generativelanguage.googleapis.com/v1beta/").complete_text(
            "s", "u"
        )
    )
    assert str(seen[0].url) == INTERACTIONS_URL


def test_probe_accepts_a_reply_that_thinking_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _ok([{"type": "thought"}], status="incomplete"))
    result = asyncio.run(_client().probe(max_tokens=16))

    assert result.text == ""
    assert _body(seen[0])["generation_config"]["max_output_tokens"] == 16


def test_text_without_output_at_the_cap_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, _ok([], status="incomplete"))
    with pytest.raises(AiOutputLimitError):
        asyncio.run(_client().complete_text("s", "u"))


def test_brief_sends_the_lowest_effort_and_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _ok([_text_step("ctx")]))
    client = _client(reasoning_effort="high", brief_reasoning_effort="low")
    asyncio.run(client.complete_brief("s", "u", max_tokens=120))

    config = _body(seen[0])["generation_config"]
    assert config == {"max_output_tokens": 120, "thinking_level": "low"}


# ---------------------------------------------------------------------------
# Effort -> thinking_level
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "effort", "level"),
    [
        ("gemini-4-carbon", "medium", "medium"),
        ("gemini-helium", "MINIMAL", "minimal"),
        ("gemini-4-neon", "xhigh", "xhigh"),
        ("models/gemini-2.5-flash-lite", "low", "low"),
        ("gemini-2.5-pro", "high", "high"),
    ],
)
def test_effort_maps_onto_thinking_level(model: str, effort: str, level: str) -> None:
    assert gemini_client._thinking_level(model, effort) == level


@pytest.mark.parametrize("effort", ["", None, "max", "none", "2048"])
def test_empty_or_inexpressible_effort_is_omitted(effort: str | None) -> None:
    # Interactions has no token budget: ``none`` and numbers are omitted.
    assert gemini_client._thinking_level("gemini-2.5-flash", effort) is None


def test_chat_asks_for_thought_summaries_without_a_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(monkeypatch, _ok([_text_step("ok")]))
    asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    # Non-streaming chat with no tools: no argument streaming switch.
    assert _body(seen[0])["generation_config"] == {"thinking_summaries": "auto"}


# ---------------------------------------------------------------------------
# Chat translation
# ---------------------------------------------------------------------------


def test_messages_and_tools_translate_to_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _ok([_text_step("Done.")]))
    png = base64.b64encode(b"\x89PNG-bytes").decode("ascii")
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are the librarian."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Look at this"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png}"}},
            ],
        },
        {
            "role": "assistant",
            "content": "Searching.",
            "tool_calls": [
                {
                    "id": "call_a",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"query": "cats"}'},
                    "extra_content": {
                        "google": {"thought_signature": base64.b64encode(b"sig-a").decode()}
                    },
                },
                {
                    "id": "call_b",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"query": "dogs"}'},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "call_a", "name": "search", "content": "cat result"},
        {
            "role": "tool",
            "tool_call_id": "call_b",
            "content": [
                {"type": "text", "text": "dog result"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png}"}},
            ],
        },
        {"role": "system", "content": "<agent_status>step 2</agent_status>"},
    ]
    result = asyncio.run(_client().complete_chat(messages, [SEARCH_TOOL]))
    assert result.text == "Done."

    body = _body(seen[0])
    assert body["store"] is False
    assert "previous_interaction_id" not in body
    assert body["system_instruction"] == "You are the librarian."
    steps = body["input"]
    assert [step["type"] for step in steps] == [
        "user_input",
        "model_output",
        "thought",
        "function_call",
        "function_call",
        "function_result",
        "function_result",
        "user_input",
    ]
    user = steps[0]["content"]
    assert user[0] == {"type": "text", "text": "Look at this"}
    assert user[1]["type"] == "image"
    assert user[1]["mime_type"] == "image/png"
    assert base64.b64decode(user[1]["data"]) == b"\x89PNG-bytes"

    assert steps[1]["content"] == [{"type": "text", "text": "Searching."}]
    # The stored signature becomes a thought step right before its call.
    assert base64.b64decode(steps[2]["signature"]) == b"sig-a"
    assert steps[3] == {
        "type": "function_call",
        "id": "call_a",
        "name": "search",
        "arguments": {"query": "cats"},
    }
    # A parallel call has no signature of its own and gets none.
    assert steps[4]["arguments"] == {"query": "dogs"}

    # Every result comes first, together; the tool's image and the later
    # status block follow them in one user step.
    assert steps[5] == {
        "type": "function_result",
        "call_id": "call_a",
        "name": "search",
        "result": "cat result",
    }
    assert steps[6]["name"] == "search"
    assert steps[6]["result"] == "dog result"
    tail = steps[7]["content"]
    assert tail[0] == {"type": "text", "text": '<tool_image call_id="call_b" />'}
    assert tail[1]["type"] == "image"
    assert tail[2] == {"type": "text", "text": "<agent_status>step 2</agent_status>"}

    # The JSON Schema passes through unchanged.
    assert body["tools"] == [
        {
            "type": "function",
            "name": "search",
            "description": "Search the archive.",
            "parameters": SEARCH_TOOL["function"]["parameters"],
        }
    ]
    assert body["generation_config"]["thinking_summaries"] == "auto"


def test_a_call_without_a_signature_gets_the_documented_skip_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(monkeypatch, _ok([_text_step("ok")]))
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Hi"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "toolu_x", "function": {"name": "search", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_x", "content": "r"},
    ]
    asyncio.run(_client().complete_chat(messages, [SEARCH_TOOL]))
    steps = _body(seen[0])["input"]
    assert steps[1] == {"type": "thought", "signature": "skip_thought_signature_validator"}
    assert steps[2]["type"] == "function_call"

    # Gemini 2.5 does not validate signatures; nothing is invented there.
    seen.clear()
    asyncio.run(_client(model="gemini-2.5-flash").complete_chat(messages, [SEARCH_TOOL]))
    assert [step["type"] for step in _body(seen[0])["input"]] == [
        "user_input",
        "function_call",
        "function_result",
    ]


def test_a_generate_content_transcript_still_replays(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rows the earlier adapter stored (generated ids, signatures) keep working."""
    seen = _install(monkeypatch, _ok([_text_step("ok")]))
    signature = b"old-signature"
    stored = {
        "role": "assistant",
        "content": "Let me look.",
        "tool_calls": [
            {
                "id": "call_gm_0123456789abcdef",
                "type": "function",
                "function": {"name": "search", "arguments": '{"query":"cats"}'},
                "extra_content": {
                    "google": {"thought_signature": base64.b64encode(signature).decode()}
                },
            }
        ],
    }
    reply = {
        "role": "assistant",
        "content": "Answer.",
        "extra_content": {
            "google": {"thought_signature": base64.urlsafe_b64encode(b"reply").decode()}
        },
    }
    asyncio.run(
        _client().complete_chat(
            [
                {"role": "user", "content": "Find cats"},
                stored,
                {"role": "tool", "tool_call_id": "call_gm_0123456789abcdef", "content": "a cat"},
                reply,
                {"role": "user", "content": "More"},
            ],
            [SEARCH_TOOL],
        )
    )
    steps = _body(seen[0])["input"]
    assert [step["type"] for step in steps] == [
        "user_input",
        "model_output",
        "thought",
        "function_call",
        "function_result",
        "thought",
        "model_output",
        "user_input",
    ]
    assert base64.b64decode(steps[2]["signature"]) == signature
    # A generated id is a valid Interactions id; call and result still match.
    assert steps[3]["id"] == steps[4]["call_id"] == "call_gm_0123456789abcdef"
    assert base64.b64decode(steps[5]["signature"]) == b"reply"


def test_conversation_must_end_on_a_user_turn() -> None:
    with pytest.raises(AiProviderError, match="prefill"):
        asyncio.run(
            _client().complete_chat(
                [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
                [],
            )
        )


# ---------------------------------------------------------------------------
# Streaming, tool calls, and signature round trip
# ---------------------------------------------------------------------------


def test_stream_deltas_tool_calls_and_signature_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signature = b"opaque-signature-bytes"
    encoded = base64.b64encode(signature).decode("ascii")
    seen = _install(
        monkeypatch,
        lambda _request: _sse(
            [
                _created(),
                {"event_type": "step.start", "index": 0, "step": {"type": "thought"}},
                {
                    "event_type": "step.delta",
                    "index": 0,
                    "delta": {
                        "type": "thought_summary",
                        "content": {"type": "text", "text": "Thinking about it"},
                    },
                },
                {
                    "event_type": "step.delta",
                    "index": 0,
                    "delta": {"type": "thought_signature", "signature": encoded},
                },
                {"event_type": "step.stop", "index": 0},
                {"event_type": "step.start", "index": 1, "step": {"type": "model_output"}},
                {
                    "event_type": "step.delta",
                    "index": 1,
                    "delta": {"type": "text", "text": "Let me look."},
                },
                {"event_type": "step.stop", "index": 1},
                {"event_type": "step.start", "index": 2, "step": {"type": "thought"}},
                {
                    "event_type": "step.delta",
                    "index": 2,
                    "delta": {"type": "thought_signature", "signature": encoded},
                },
                {"event_type": "step.stop", "index": 2},
                {
                    "event_type": "step.start",
                    "index": 3,
                    "step": {
                        "type": "function_call",
                        "id": "fc_1",
                        "name": "search",
                        "arguments": {},
                    },
                },
                {
                    "event_type": "step.delta",
                    "index": 3,
                    "delta": {"type": "arguments_delta", "arguments": '{"query":'},
                },
                {
                    "event_type": "step.delta",
                    "index": 3,
                    "delta": {"type": "arguments_delta", "arguments": ' "cats"}'},
                },
                {"event_type": "step.stop", "index": 3},
                {
                    "event_type": "step.start",
                    "index": 4,
                    "step": {
                        "type": "function_call",
                        "id": "fc_2",
                        "name": "search",
                        "arguments": {"query": "x"},
                    },
                },
                {"event_type": "step.stop", "index": 4},
                _completed(
                    "requires_action",
                    usage={
                        "total_input_tokens": 7,
                        "total_cached_tokens": 2,
                        "total_output_tokens": 4,
                        "total_thought_tokens": 3,
                        "total_tokens": 14,
                    },
                ),
            ]
        ),
    )
    recorder = _Recorder()
    result = asyncio.run(
        _client().complete_chat(
            [{"role": "user", "content": "Find cats"}], [SEARCH_TOOL], listener=recorder
        )
    )

    body = _body(seen[0])
    assert body["stream"] is True
    assert body["store"] is False
    assert body["generation_config"]["stream_function_call_arguments"] is True
    assert recorder.text == ["Let me look."]
    assert recorder.reasoning == ["Thinking about it"]
    assert recorder.calls == [
        ToolCallDelta(0, "search", ""),
        ToolCallDelta(0, None, '{"query":'),
        ToolCallDelta(0, None, ' "cats"}'),
        ToolCallDelta(1, "search", ""),
    ]
    assert result.text == "Let me look."
    assert result.reasoning == "Thinking about it"
    assert result.finish_reason == "tool_calls"
    assert result.usage["reasoning_tokens"] == 3
    assert result.usage["cached_tokens"] == 2
    assert result.usage["prompt_tokens"] == 7
    assert result.usage["completion_tokens"] == 7
    first, second = result.tool_calls
    assert first.call_id == "fc_1"
    assert first.name == "search"
    assert first.arguments == {"query": "cats"}
    assert first.raw_arguments == '{"query":"cats"}'
    assert first.parse_error is None
    assert first.extra_content == {"google": {"thought_signature": encoded}}
    # The streamed arguments were empty, so the step's own arguments count.
    assert second.arguments == {"query": "x"}
    assert second.extra_content is None
    # The first thought's signature belongs to the reply text it preceded.
    assert result.extra_content == {"google": {"thought_signature": encoded}}

    # The agent stores the calls with their signatures; the next request
    # sends each back as a thought step in the place it came from.
    stored = _assistant_message(result)
    assert stored["tool_calls"][0]["extra_content"] == first.extra_content
    replay = json.loads(json.dumps(stored))
    follow_up = _install(monkeypatch, _ok([_text_step("Found.")]))
    asyncio.run(
        _client().complete_chat(
            [
                {"role": "user", "content": "Find cats"},
                replay,
                {"role": "tool", "tool_call_id": "fc_1", "content": "a cat"},
                {"role": "tool", "tool_call_id": "fc_2", "content": "x"},
            ],
            [SEARCH_TOOL],
        )
    )
    steps = _body(follow_up[0])["input"]
    assert [step["type"] for step in steps] == [
        "user_input",
        "thought",
        "model_output",
        "thought",
        "function_call",
        "function_call",
        "function_result",
        "function_result",
    ]
    assert base64.b64decode(steps[1]["signature"]) == signature
    assert base64.b64decode(steps[3]["signature"]) == signature
    assert steps[4]["id"] == "fc_1"
    assert [step["call_id"] for step in steps[6:]] == ["fc_1", "fc_2"]


def test_invalid_streamed_arguments_are_a_parse_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _sse(
            [
                _created(),
                {
                    "event_type": "step.start",
                    "index": 0,
                    "step": {
                        "type": "function_call",
                        "id": "fc",
                        "name": "search",
                        "arguments": {},
                    },
                },
                {
                    "event_type": "step.delta",
                    "index": 0,
                    "delta": {"type": "arguments_delta", "arguments": '{"query": '},
                },
                {"event_type": "step.stop", "index": 0},
                _completed("requires_action"),
            ]
        ),
    )
    result = asyncio.run(
        _client().complete_chat([{"role": "user", "content": "Q"}], [SEARCH_TOOL], stream=True)
    )
    call = result.tool_calls[0]
    assert call.parse_error is not None
    assert call.raw_arguments == '{"query": '


def test_a_reply_signature_is_kept_and_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    encoded = base64.b64encode(b"reply-sig").decode()
    _install(monkeypatch, _ok([{"type": "thought", "signature": encoded}, _text_step("Answer.")]))
    result = asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    assert result.extra_content == {"google": {"thought_signature": encoded}}
    stored = _assistant_message(result)
    assert stored["extra_content"] == result.extra_content

    _, steps = gemini_client.translate_messages(
        [{"role": "user", "content": "Q"}, stored, {"role": "user", "content": "More"}],
        model="gemini-4-carbon",
    )
    assert steps[1] == {"type": "thought", "signature": b"reply-sig"}
    assert steps[2] == {"type": "model_output", "content": [{"type": "text", "text": "Answer."}]}


def test_stream_without_completion_is_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _sse(
            [
                _created(),
                {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
                {"event_type": "step.delta", "index": 0, "delta": {"type": "text", "text": "x"}},
            ]
        ),
    )
    with pytest.raises(AiProviderError, match="truncated") as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], [], stream=True))
    assert raised.value.retryable is True


def test_a_stream_error_event_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _sse(
            [
                _created(),
                {
                    "event_type": "error",
                    "error": {"code": "resource_exhausted", "message": "quota"},
                },
            ]
        ),
    )
    with pytest.raises(AiProviderError, match="stream error") as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], [], stream=True))
    assert raised.value.retryable is True
    assert raised.value.provider_error_code == "resource_exhausted"


def test_a_malformed_stream_event_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=b"data: {broken\n\n"
        ),
    )
    with pytest.raises(AiProviderError, match="malformed stream") as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], [], stream=True))
    assert raised.value.retryable is True


def test_a_raising_listener_is_not_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _sse(
            [
                _created(),
                {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
                {
                    "event_type": "step.delta",
                    "index": 0,
                    "delta": {"type": "text", "text": "hello"},
                },
                {"event_type": "step.stop", "index": 0},
                _completed(),
            ]
        ),
    )

    class ListenerError(Exception):
        pass

    class Exploding(ChatStreamListener):
        async def on_text(self, delta: str) -> None:
            raise ListenerError

    with pytest.raises(ListenerError):
        asyncio.run(
            _client().complete_chat([{"role": "user", "content": "Q"}], [], listener=Exploding())
        )


# ---------------------------------------------------------------------------
# Empty, blocked, and limited responses
# ---------------------------------------------------------------------------


def test_chat_at_the_cap_without_output_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        _ok(
            [{"type": "thought", "summary": [{"type": "text", "text": "deep thought"}]}],
            status="incomplete",
        ),
    )
    with pytest.raises(AiOutputLimitError) as raised:
        asyncio.run(
            _client(chat_max_tokens=500).complete_chat([{"role": "user", "content": "Q"}], [])
        )
    assert raised.value.reasoning_chars == len("deep thought")


def test_text_at_the_cap_finishes_with_length(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _ok([_text_step("partial")], status="incomplete"))
    result = asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    assert result.finish_reason == "length"


def test_an_empty_completion_is_an_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _ok([]))
    with pytest.raises(AiEmptyResponseError):
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))


def test_a_safety_block_is_a_clear_non_retryable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        _ok([], status="failed", errors=[{"code": "SAFETY", "message": "Blocked for safety."}]),
    )
    with pytest.raises(AiProviderError, match="withheld the response") as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    assert raised.value.retryable is False
    assert raised.value.provider_error_code == "SAFETY"


def test_a_failed_interaction_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        _ok([], status="failed", errors=[{"code": "MALFORMED_FUNCTION_CALL", "message": "bad"}]),
    )
    with pytest.raises(AiProviderError, match="without an answer") as raised:
        asyncio.run(_client().complete_text("s", "u"))
    assert raised.value.retryable is True
    assert raised.value.provider_error_code == "MALFORMED_FUNCTION_CALL"


# ---------------------------------------------------------------------------
# Errors and retries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "state", "retryable"),
    [
        (429, "RESOURCE_EXHAUSTED", True),
        (500, "INTERNAL", True),
        (503, "UNAVAILABLE", True),
        (403, "PERMISSION_DENIED", False),
        (404, "NOT_FOUND", False),
    ],
)
def test_status_errors_are_one_request_and_a_provider_error(
    monkeypatch: pytest.MonkeyPatch, status: int, state: str, retryable: bool
) -> None:
    seen = _install(monkeypatch, lambda _request: _error(status, "upstream said no", state))
    for stream in (False, True):
        seen.clear()
        with pytest.raises(AiProviderError) as raised:
            asyncio.run(
                _client().complete_chat([{"role": "user", "content": "Q"}], [], stream=stream)
            )
        error = raised.value
        assert not isinstance(error, AiContextWindowError)
        assert error.status_code == status
        assert error.retryable is retryable
        assert error.provider_error_type == state
        assert error.provider_error_message == "upstream said no"
        # The SDK's own retries are off: exactly one request.
        assert len(seen) == 1


def test_retry_after_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(
            429,
            headers={"retry-after": "7"},
            json={"error": {"code": 429, "message": "slow down", "status": "RESOURCE_EXHAUSTED"}},
        ),
    )
    with pytest.raises(AiProviderError) as raised:
        asyncio.run(_client().complete_text("s", "u"))
    assert raised.value.retry_after_seconds == 7


def test_a_bad_key_is_classified_as_an_auth_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _error(
            400,
            "API key not valid. Please pass a valid API key.",
            "INVALID_ARGUMENT",
            details=[
                {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}
            ],
        ),
    )
    with pytest.raises(AiProviderError) as raised:
        asyncio.run(_client().complete_text("s", "u"))
    assert raised.value.provider_error_code == "invalid_api_key"
    assert raised.value.category == "provider_auth_failed"


def test_a_prompt_too_long_is_a_context_window_error(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch,
        lambda _request: _error(
            400,
            "The input token count (2000000) exceeds the maximum number of tokens "
            "allowed (1048576).",
            "INVALID_ARGUMENT",
        ),
    )
    with pytest.raises(AiContextWindowError):
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (httpx2.ConnectError("connection refused"), True),
        (httpx2.ReadTimeout("read timed out"), True),
        (httpx2.UnsupportedProtocol("bad scheme"), False),
    ],
)
def test_transport_failures_are_network_errors(
    monkeypatch: pytest.MonkeyPatch, error: httpx2.HTTPError, retryable: bool
) -> None:
    attempts: list[int] = []

    def handler(_request: httpx2.Request) -> httpx2.Response:
        attempts.append(1)
        raise error

    _install(monkeypatch, handler)
    for stream in (False, True):
        attempts.clear()
        with pytest.raises(AiProviderError, match="network error") as raised:
            asyncio.run(
                _client().complete_chat([{"role": "user", "content": "Q"}], [], stream=stream)
            )
        assert raised.value.retryable is retryable
        assert raised.value.provider_error_type == type(error).__name__
        assert len(attempts) == 1


def test_a_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch,
        lambda _request: httpx2.Response(307, headers={"location": "https://elsewhere.example"}),
    )
    with pytest.raises(AiProviderError) as raised:
        asyncio.run(_client().complete_text("s", "u"))
    assert raised.value.status_code == 307
    assert len(seen) == 1
    assert seen[0].url.host == "generativelanguage.googleapis.com"


def test_an_unparsable_body_is_a_malformed_response(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(
            200, headers={"content-type": "application/json"}, content=b"{not json"
        ),
    )
    with pytest.raises(AiProviderError, match="malformed") as raised:
        asyncio.run(_client().complete_text("s", "u"))
    assert raised.value.retryable is True


def test_a_rejected_cap_is_resent_once_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if "max_output_tokens" in _body(request).get("generation_config", {}):
            return _error(400, "max_output_tokens is out of range", "INVALID_ARGUMENT")
        return httpx2.Response(200, json=_interaction([_text_step("OK")]))

    seen = _install(monkeypatch, handler)
    client = _client(chat_max_tokens=900_000)
    result = asyncio.run(client.complete_chat([{"role": "user", "content": "Q"}], []))
    assert result.text == "OK"
    assert len(seen) == 2
    # Remembered: the next call omits the cap from the start.
    assert client.max_output_tokens == 0
    asyncio.run(client.complete_chat([{"role": "user", "content": "Q"}], []))
    assert len(seen) == 3


def test_a_rejected_thinking_config_is_resent_once_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if "thinking_summaries" in _body(request).get("generation_config", {}):
            return _error(400, "Thinking is not supported for this model.", "INVALID_ARGUMENT")
        return httpx2.Response(200, json=_interaction([_text_step("OK")]))

    seen = _install(monkeypatch, handler)
    result = asyncio.run(
        _client(model="gemma-4").complete_chat([{"role": "user", "content": "Q"}], [])
    )
    assert result.text == "OK"
    assert len(seen) == 2


def test_rejected_argument_streaming_is_resent_once_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if "stream_function_call_arguments" in _body(request).get("generation_config", {}):
            return _error(
                400, "stream_function_call_arguments is not supported", "INVALID_ARGUMENT"
            )
        return _sse(
            [
                _created(),
                {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
                {"event_type": "step.delta", "index": 0, "delta": {"type": "text", "text": "OK"}},
                {"event_type": "step.stop", "index": 0},
                _completed(),
            ]
        )

    seen = _install(monkeypatch, handler)
    result = asyncio.run(
        _client().complete_chat([{"role": "user", "content": "Q"}], [SEARCH_TOOL], stream=True)
    )
    assert result.text == "OK"
    assert len(seen) == 2


def test_the_key_never_reaches_a_log_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, lambda _request: _error(500, "boom", "INTERNAL"))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AiProviderError):
        asyncio.run(_client().complete_text("secret prompt text", "more secret"))
    assert KEY not in caplog.text
    assert "secret prompt text" not in caplog.text


def test_sdk_environment_is_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://attacker.example")
    seen = _install(monkeypatch, _ok([_text_step("OK")]))
    asyncio.run(_client().complete_text("s", "u"))
    assert seen[0].url.host == "generativelanguage.googleapis.com"
    assert "GOOGLE_GENAI_USE_VERTEXAI" not in os.environ


# ---------------------------------------------------------------------------
# Vision, factory, and persistence of provider state
# ---------------------------------------------------------------------------


def test_vision_extractor_sends_inline_image_in_json_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(
        monkeypatch, _ok([_text_step(json.dumps({"text": "Receipt", "title": "Shop"}))])
    )
    extractor = GeminiVisionExtractor(
        api_key=KEY,
        base_url="https://generativelanguage.googleapis.com",
        model="gemini-4-carbon",
        timeout_seconds=5.0,
    )
    document = asyncio.run(
        extractor.extract(b"img-bytes", "image/jpeg", system_prompt="Extract.", mode="document")
    )
    assert document.text == "Receipt"
    assert document.title == "Shop"
    body = _body(seen[0])
    content = body["input"][0]["content"]
    assert content[1]["type"] == "image"
    assert content[1]["mime_type"] == "image/jpeg"
    assert base64.b64decode(content[1]["data"]) == b"img-bytes"
    assert body["response_mime_type"] == "application/json"
    assert body["generation_config"]["max_output_tokens"] == 2400


def _config(provider: str, model: str, **overrides: Any) -> ProviderConfig:
    values: dict[str, Any] = {
        "capability": "chat",
        "provider": provider,
        "label": provider,
        "model": model,
        "base_url": None,
        "api_key": "row-key",
        "dimension": None,
        "enabled": True,
        "source": "database",
    }
    values.update(overrides)
    return ProviderConfig(**values)


def test_factory_builds_the_native_clients() -> None:
    factory = ProviderFactory(Settings(_env_file=None))
    gemini = factory.build_text_generator(
        _config("gemini", "gemini-4-carbon", reasoning_effort="high")
    )
    assert isinstance(gemini, GeminiClient)
    assert gemini.base_url == "https://generativelanguage.googleapis.com"
    assert gemini.reasoning_effort == "high"
    assert gemini.brief_reasoning_effort == "low"
    assert gemini.max_output_tokens == 0

    from app.infrastructure.ai.deepseek_client import DeepSeekClient

    openai = factory.build_text_generator(_config("openai", "gpt-5.5"))
    assert isinstance(openai, DeepSeekClient)
    assert openai.base_url == "https://api.openai.com/v1"
    assert openai.cap_field == "max_completion_tokens"
    assert openai.send_temperature is False
    assert openai.supports_thinking is False
    assert openai.official_tokenizer is False
    assert openai.brief_reasoning_effort == "none"

    deepseek = factory.build_text_generator(_config("deepseek", "deepseek-flash"))
    assert isinstance(deepseek, DeepSeekClient)
    assert deepseek.cap_field == "max_tokens"
    assert deepseek.send_temperature is True
    assert deepseek.brief_reasoning_effort == ""


def test_assistant_message_keeps_provider_state_only_when_present() -> None:
    plain = _assistant_message(
        ChatResult(
            text="",
            tool_calls=[ChatToolCall(call_id="c1", name="search", arguments={})],
        )
    )
    assert "extra_content" not in plain
    assert "extra_content" not in plain["tool_calls"][0]
