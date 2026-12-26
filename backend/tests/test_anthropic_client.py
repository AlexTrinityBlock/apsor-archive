"""Offline contract tests for the native Anthropic Messages adapter.

The adapter runs on the official ``anthropic`` SDK, which is built on ``httpx2``;
every request goes through ``httpx2.MockTransport`` (imported as ``httpx``) and
no test opens a socket. The cases cover request translation, the SDK's typed
stream events, usage buckets, effort placement, the mapping of SDK exceptions
onto the failover errors, and the vision extractor wrapper.
"""

import asyncio
import base64
import json
import logging
import os
from collections.abc import Callable
from typing import Any, Literal

import httpx2 as httpx
import pytest

from app.infrastructure.ai import anthropic_client
from app.infrastructure.ai.anthropic_client import AnthropicClient, _sdk_base_url
from app.infrastructure.ai.anthropic_vision import (
    VISION_DOCUMENT_MAX_TOKENS,
    VISION_DOCUMENT_USER_PROMPT,
    VISION_IMAGE_MAX_TOKENS,
    VISION_IMAGE_USER_PROMPT,
    AnthropicVisionExtractor,
)
from app.infrastructure.ai.probe_prompt import (
    PROBE_MAX_TOKENS,
    PROBE_SYSTEM_PROMPT,
    PROBE_USER_PROMPT,
)
from app.module.agent.protocol.chat_generator_protocol import (
    CallbackStreamListener,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiOutputLimitError,
    AiProviderError,
    VisionExtractionError,
)
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from tests.anthropic_transport import install_anthropic_transport


def _install_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    """Route the SDK client's requests through ``httpx2.MockTransport``."""
    install_anthropic_transport(monkeypatch, handler)


def _make_client(**overrides: Any) -> AnthropicClient:
    options: dict[str, Any] = {
        "api_key": "test-key",
        "base_url": "https://api.anthropic.com",
        "model": "claude-haiku-5-5",
        "timeout_seconds": 5.0,
        "max_tokens": 2000,
        "chat_max_tokens": 64000,
    }
    options.update(overrides)
    return AnthropicClient(**options)


def _request_json(request: httpx.Request) -> dict[str, Any]:
    parsed = json.loads(request.content)
    assert isinstance(parsed, dict)
    return parsed


def _message_body(
    content: list[dict[str, Any]],
    *,
    stop_reason: str = "end_turn",
    usage: dict[str, Any] | None = None,
    model: str = "claude-haiku-5-5",
) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage
        or {
            "input_tokens": 10,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": 4,
        },
    }


def _sse(events: list[tuple[str, dict[str, Any]]]) -> str:
    return "".join(f"event: {name}\ndata: {json.dumps(payload)}\n\n" for name, payload in events)


def _streaming_response(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text=text,
    )


# ---------------------------------------------------------------------------
# Non-streaming requests
# ---------------------------------------------------------------------------


def test_complete_text_non_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json=_message_body([{"type": "text", "text": "Hello there"}]),
        )

    _install_transport(monkeypatch, handler)
    client = _make_client()

    completion = asyncio.run(client.complete_text("System prompt", "Hello"))

    assert completion.text == "Hello there"
    assert completion.model == "claude-haiku-5-5"
    assert completion.usage == {
        "input_tokens": 10,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "prompt_tokens": 10,
        "completion_tokens": 4,
        "total_tokens": 14,
        "prompt_cache_hit_tokens": 0,
        "cached_tokens": 0,
    }
    assert str(calls[0].url) == "https://api.anthropic.com/v1/messages"
    # The key travels as X-Api-Key, never as a bearer token or in the URL.
    assert calls[0].headers["x-api-key"] == "test-key"
    assert "authorization" not in calls[0].headers
    assert "test-key" not in str(calls[0].url)
    assert calls[0].headers["anthropic-version"] == "2026-10-21"
    assert calls[0].headers["content-type"] == "application/json"
    payload = _request_json(calls[0])
    assert payload["model"] == "claude-haiku-5-5"
    assert payload["max_tokens"] == 2000
    assert payload["stream"] is False
    assert payload["system"] == "System prompt"
    assert payload["messages"] == [{"role": "user", "content": "Hello"}]
    for key in ("temperature", "top_p", "top_k", "thinking", "tool_choice"):
        assert key not in payload


def test_complete_chat_non_streaming_tool_call(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json=_message_body(
                [
                    {"type": "text", "text": "Searching."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "search_knowledge",
                        "input": {"query": "cats"},
                    },
                ],
                stop_reason="tool_use",
                usage={
                    "input_tokens": 30,
                    "cache_creation_input_tokens": 5,
                    "cache_read_input_tokens": 7,
                    "output_tokens": 9,
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    client = _make_client()
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search_knowledge",
                "description": "Search the archive",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
            },
        }
    ]

    result = asyncio.run(
        client.complete_chat(
            [
                {"role": "system", "content": "Frozen prompt"},
                {"role": "user", "content": "Find cats"},
            ],
            tools,
        )
    )

    assert result.text == "Searching."
    assert result.finish_reason == "tool_calls"
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert call.call_id == "toolu_1"
    assert call.name == "search_knowledge"
    assert call.arguments == {"query": "cats"}
    assert call.parse_error is None
    assert result.usage["prompt_tokens"] == 42
    assert result.usage["completion_tokens"] == 9
    payload = _request_json(calls[0])
    assert payload["max_tokens"] == 64000
    assert payload["tools"] == [
        {
            "name": "search_knowledge",
            "description": "Search the archive",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert "tool_choice" not in payload


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------


def test_complete_chat_streaming_named_events(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_stream",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "stop_reason": None,
                    "model": "claude-haiku-5-5",
                    "usage": {
                        "input_tokens": 10,
                        "cache_creation_input_tokens": 2,
                        "cache_read_input_tokens": 3,
                        "output_tokens": 0,
                    },
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        ("ping", {"type": "ping"}),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Hel"},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "lo"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_9",
                    "name": "search_knowledge",
                    "input": {},
                },
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"query":'},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '"cats"}'},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": 5},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        # No [DONE] sentinel: Anthropic terminates at message_stop.
        return _streaming_response(_sse(events))

    _install_transport(monkeypatch, handler)
    client = _make_client()
    deltas: list[str] = []

    async def collect(piece: str) -> None:
        deltas.append(piece)

    result = asyncio.run(
        client.complete_chat(
            [
                {"role": "system", "content": "Frozen prompt"},
                {"role": "user", "content": "Find cats"},
            ],
            [],
            stream=True,
            listener=CallbackStreamListener(on_text=collect),
        )
    )

    assert deltas == ["Hel", "lo"]
    assert result.text == "Hello"
    assert result.finish_reason == "tool_calls"
    assert result.model == "claude-haiku-5-5"
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].call_id == "toolu_9"
    assert result.tool_calls[0].arguments == {"query": "cats"}
    assert result.usage == {
        "input_tokens": 10,
        "cache_creation_input_tokens": 2,
        "cache_read_input_tokens": 3,
        "prompt_tokens": 15,
        "completion_tokens": 5,
        "total_tokens": 20,
        "prompt_cache_hit_tokens": 3,
        "cached_tokens": 3,
    }
    payload = _request_json(calls[0])
    assert payload["stream"] is True


def test_text_callback_forces_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_stream",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "stop_reason": None,
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 2, "output_tokens": 0},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "OK"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 1},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _streaming_response(_sse(events))

    _install_transport(monkeypatch, handler)
    deltas: list[str] = []

    async def collect(piece: str) -> None:
        deltas.append(piece)

    result = asyncio.run(
        _make_client().complete_chat(
            [{"role": "user", "content": "Question"}],
            [],
            stream=False,
            listener=CallbackStreamListener(on_text=collect),
        )
    )

    assert deltas == ["OK"]
    assert result.text == "OK"
    assert _request_json(calls[0])["stream"] is True


# ---------------------------------------------------------------------------
# Usage, system hoisting, effort
# ---------------------------------------------------------------------------


def test_usage_buckets_are_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_message_body(
                [{"type": "text", "text": "Done"}],
                usage={
                    "input_tokens": 100,
                    "cache_creation_input_tokens": 20,
                    "cache_read_input_tokens": 30,
                    "output_tokens": 40,
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    completion = asyncio.run(_make_client().complete_text("System", "User"))

    assert completion.usage == {
        "input_tokens": 100,
        "cache_creation_input_tokens": 20,
        "cache_read_input_tokens": 30,
        "prompt_tokens": 150,
        "completion_tokens": 40,
        "total_tokens": 190,
        "prompt_cache_hit_tokens": 30,
        "cached_tokens": 30,
    }


def test_system_messages_are_hoisted_and_sampling_controls_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    client = _make_client()

    asyncio.run(
        client.complete_chat(
            [
                {"role": "system", "content": "Frozen prompt"},
                {"role": "user", "content": "Question"},
                {
                    "role": "system",
                    "content": [{"type": "text", "text": "Agent status block"}],
                },
            ],
            [],
        )
    )

    payload = _request_json(calls[0])
    assert payload["system"] == [{"type": "text", "text": "Frozen prompt\n\nAgent status block"}]
    assert [message["role"] for message in payload["messages"]] == ["user"]
    for key in ("temperature", "top_p", "top_k"):
        assert key not in payload
    assert "output_config" not in payload
    assert "cache_control" not in payload["system"][0]
    assert "tools" not in payload


@pytest.mark.parametrize(
    ("effort", "expected"),
    [
        ("low", {"effort": "low"}),
        (None, None),
        ("", None),
        ("   ", None),
    ],
)
def test_output_config_effort_only_when_non_empty(
    monkeypatch: pytest.MonkeyPatch,
    effort: str | None,
    expected: dict[str, str] | None,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    client = _make_client(reasoning_effort=effort)

    asyncio.run(client.complete_text("System", "User"))

    payload = _request_json(calls[0])
    assert payload.get("output_config") == expected


def test_complete_chat_sends_output_config_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    client = _make_client(reasoning_effort="medium")

    asyncio.run(client.complete_chat([{"role": "user", "content": "Question"}], []))

    payload = _request_json(calls[0])
    assert payload["output_config"] == {"effort": "medium"}
    assert payload["max_tokens"] == 64000


def test_probe_uses_candidate_model_effort_and_small_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    client = _make_client(reasoning_effort="low")

    completion = asyncio.run(
        client.probe(
            model="claude-sonnet-5-5",
            reasoning_effort="high",
            max_tokens=16,
        )
    )

    assert completion.text == "OK"
    payload = _request_json(calls[0])
    assert payload["model"] == "claude-sonnet-5-5"
    assert payload["max_tokens"] == 16
    assert payload["output_config"] == {"effort": "high"}
    assert payload["system"] == PROBE_SYSTEM_PROMPT
    assert payload["messages"] == [{"role": "user", "content": PROBE_USER_PROMPT}]


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "error_type", "retryable"),
    [
        (400, "invalid_request_error", False),
        (401, "authentication_error", False),
        (403, "permission_error", False),
        (404, "not_found_error", False),
        (429, "rate_limit_error", True),
        (500, "api_error", True),
        (529, "overloaded_error", True),
    ],
)
def test_http_error_rows(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    error_type: str,
    retryable: bool,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                "type": "error",
                "error": {"type": error_type, "message": "provider says no"},
            },
            headers={"request-id": "req_abc"},
        )

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_text("System", "User"))

    assert not isinstance(info.value, AiContextWindowError)
    assert info.value.status_code == status
    assert info.value.retryable is retryable
    assert info.value.provider_request_id == "req_abc"
    assert info.value.provider_error_code == error_type
    assert info.value.provider_error_type == error_type
    assert info.value.provider_error_message == "provider says no"


def test_request_too_large_is_a_context_window_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            413,
            json={
                "type": "error",
                "error": {"type": "request_too_large", "message": "request too large"},
            },
        )

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiContextWindowError):
        asyncio.run(_make_client().complete_text("System", "User"))


@pytest.mark.parametrize(
    "message",
    [
        "prompt is too long: 250000 tokens > 200000 maximum",
        "input length and max_tokens exceed context limit",
    ],
)
def test_context_markers_map_to_context_window(
    monkeypatch: pytest.MonkeyPatch,
    message: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "type": "error",
                "error": {"type": "invalid_request_error", "message": message},
            },
        )

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiContextWindowError):
        asyncio.run(_make_client().complete_text("System", "User"))


def test_provider_error_message_is_clipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "type": "error",
                "error": {"type": "invalid_request_error", "message": "x" * 800},
            },
        )

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_text("System", "User"))

    assert len(info.value.provider_error_message or "") == 300


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("connection refused"), httpx.ReadTimeout("timed out")],
)
def test_transport_errors_are_retryable(
    monkeypatch: pytest.MonkeyPatch,
    error: httpx.HTTPError,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise error

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_text("System", "User"))

    assert info.value.retryable is True
    assert info.value.status_code is None


def test_stream_error_event_maps_to_domain_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_stream",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "stop_reason": None,
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 3, "output_tokens": 0},
                },
            },
        ),
        (
            "error",
            {
                "type": "error",
                "error": {"type": "overloaded_error", "message": "try later"},
                "request_id": "req_stream",
            },
        ),
    ]
    _install_transport(
        monkeypatch,
        lambda _request: _streaming_response(_sse(events)),
    )

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True)
        )

    assert info.value.retryable is True
    assert info.value.provider_error_code == "overloaded_error"
    assert info.value.provider_request_id == "req_stream"


# ---------------------------------------------------------------------------
# Truncated and empty streams
# ---------------------------------------------------------------------------


def test_missing_message_stop_is_a_retryable_truncated_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_stream",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "stop_reason": None,
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 3, "output_tokens": 0},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "partial"},
            },
        ),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 1},
            },
        ),
    ]
    _install_transport(
        monkeypatch,
        lambda _request: _streaming_response(_sse(events)),
    )

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True)
        )

    assert info.value.retryable is True
    assert "truncated stream" in str(info.value)


def test_probe_that_only_thinks_reports_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_message_body([], stop_reason="max_tokens"))

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiOutputLimitError):
        asyncio.run(_make_client().probe())


def test_empty_non_streaming_completion_is_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_message_body([], stop_reason="end_turn"))

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_chat([{"role": "user", "content": "Hi"}], []))

    assert info.value.retryable is True
    assert "empty completion" in str(info.value)


def test_empty_streaming_completion_is_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_stream",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "stop_reason": None,
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 3, "output_tokens": 0},
                },
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    _install_transport(
        monkeypatch,
        lambda _request: _streaming_response(_sse(events)),
    )

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True)
        )

    assert info.value.retryable is True
    assert "empty completion" in str(info.value)


# ---------------------------------------------------------------------------
# Base URL shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://api.anthropic.com", "https://api.anthropic.com/v1/messages"),
        ("https://api.anthropic.com/", "https://api.anthropic.com/v1/messages"),
        ("https://api.anthropic.com/v1", "https://api.anthropic.com/v1/messages"),
        ("https://api.anthropic.com/v1/", "https://api.anthropic.com/v1/messages"),
        (
            "https://api.anthropic.com/v1/messages",
            "https://api.anthropic.com/v1/messages",
        ),
        (
            "https://api.deepseek.com/anthropic",
            "https://api.deepseek.com/anthropic/v1/messages",
        ),
        (
            "https://gateway.example.com/anthropic/",
            "https://gateway.example.com/anthropic/v1/messages",
        ),
    ],
)
def test_messages_url_resolution(
    monkeypatch: pytest.MonkeyPatch, base_url: str, expected: str
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    asyncio.run(_make_client(base_url=base_url).complete_text("System", "User"))

    # The SDK appends ``/v1/messages`` to the root ``_sdk_base_url`` returns.
    assert str(calls[0].url) == expected
    assert _sdk_base_url(base_url) + "/v1/messages" == expected


def test_deepseek_compatible_base_url_is_used_on_the_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    client = _make_client(base_url="https://api.deepseek.com/anthropic")

    asyncio.run(client.complete_text("System", "User"))

    assert str(calls[0].url) == "https://api.deepseek.com/anthropic/v1/messages"


# ---------------------------------------------------------------------------
# Message and tool translation
# ---------------------------------------------------------------------------


def test_messages_images_and_tool_results_are_translated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search_knowledge",
                "description": "Search the archive",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
                "extra": "dropped",
            },
        }
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "Frozen prompt"},
        {"role": "user", "content": "look"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {
                        "name": "search_knowledge",
                        "arguments": '{"query":"cats"}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "result one"},
        {"role": "tool", "tool_call_id": "toolu_2", "content": "result two"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "and this"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,QUJD"},
                },
            ],
        },
    ]

    asyncio.run(_make_client().complete_chat(messages, tools))

    payload = _request_json(calls[0])
    assert payload["system"] == [
        {
            "type": "text",
            "text": "Frozen prompt",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    translated = payload["messages"]
    assert [message["role"] for message in translated] == [
        "user",
        "assistant",
        "user",
    ]
    assert translated[0]["content"] == [{"type": "text", "text": "look"}]
    assert translated[1]["content"] == [
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "search_knowledge",
            "input": {"query": "cats"},
        }
    ]
    assert translated[2]["content"] == [
        {
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "content": "result one",
        },
        {
            "type": "tool_result",
            "tool_use_id": "toolu_2",
            "content": "result two",
        },
        {"type": "text", "text": "and this"},
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": "QUJD",
            },
            "cache_control": {"type": "ephemeral"},
        },
    ]
    assert payload["tools"] == [
        {
            "name": "search_knowledge",
            "description": "Search the archive",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert "tool_choice" not in payload


def test_assistant_prefill_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent for a prefill transcript")

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client().complete_chat(
                [
                    {"role": "user", "content": "hello"},
                    {"role": "assistant", "content": "prefill"},
                ],
                [],
            )
        )

    assert info.value.retryable is False
    assert "prefill" in str(info.value)


# ---------------------------------------------------------------------------
# JSON mode
# ---------------------------------------------------------------------------


def test_complete_json_adds_the_json_instruction_and_validates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json=_message_body([{"type": "text", "text": '{"answer": 42}'}]),
        )

    _install_transport(monkeypatch, handler)

    completion = asyncio.run(_make_client().complete_json("Extract facts", "Text"))

    assert completion.text == '{"answer": 42}'
    payload = _request_json(calls[0])
    system_text = payload["system"]
    assert system_text.startswith("Extract facts")
    assert "Return only one valid JSON object" in system_text


def test_complete_json_rejects_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_message_body([{"type": "text", "text": "not json"}]),
        )

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_json("Extract facts", "Text"))

    assert info.value.retryable is False
    assert "invalid JSON completion" in str(info.value)


# ---------------------------------------------------------------------------
# Vision extractor
# ---------------------------------------------------------------------------


def _vision_json() -> dict[str, Any]:
    return {
        "text": "Invoice text",
        "tables": ["| a | b |\n| - | - |\n| 1 | 2 |"],
        "description": "A receipt on a desk.",
        "caption": "Receipt",
        "title": "Receipt 42",
        "summary": "A receipt for two items.",
        "document_type": "receipt",
        "tags": [
            "receipt",
            "invoice",
            "tax",
            "total",
            "store",
            "date",
            "amount",
            "item",
            "extra",
        ],
        "language": "en",
    }


@pytest.mark.parametrize(
    ("mode", "max_tokens", "user_prompt"),
    [
        ("image", VISION_IMAGE_MAX_TOKENS, VISION_IMAGE_USER_PROMPT),
        ("document", VISION_DOCUMENT_MAX_TOKENS, VISION_DOCUMENT_USER_PROMPT),
    ],
)
def test_vision_extractor_sends_one_image_block(
    monkeypatch: pytest.MonkeyPatch,
    mode: Literal["image", "document"],
    max_tokens: int,
    user_prompt: str,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json=_message_body(
                [{"type": "text", "text": json.dumps(_vision_json())}],
                usage={
                    "input_tokens": 1200,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                    "output_tokens": 300,
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    extractor = AnthropicVisionExtractor(
        api_key="test-key",
        base_url="https://api.anthropic.com",
        model="claude-haiku-5-5",
        timeout_seconds=5.0,
        reasoning_effort="low",
    )
    image_bytes = b"fake-image-bytes"

    document = asyncio.run(
        extractor.extract(
            image_bytes,
            "image/png",
            system_prompt="Rendered vision prompt",
            mode=mode,
        )
    )

    assert isinstance(document, VisionDocument)
    assert document.text == "Invoice text"
    assert document.ocr_text == "Invoice text"
    assert document.caption == "Receipt"
    assert document.title == "Receipt 42"
    assert document.document_type == "receipt"
    assert len(document.tags) == 8
    assert "extra" not in document.tags
    assert document.tables == ["| a | b |\n| - | - |\n| 1 | 2 |"]
    assert document.description == "A receipt on a desk."
    assert document.usage["prompt_tokens"] == 1200
    assert document.usage["completion_tokens"] == 300

    payload = _request_json(calls[0])
    assert payload["max_tokens"] == max_tokens
    assert payload["output_config"] == {"effort": "low"}
    assert payload["system"] == [{"type": "text", "text": "Rendered vision prompt"}]
    content = payload["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": user_prompt}
    assert content[1] == {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(image_bytes).decode("ascii"),
        },
    }
    assert len([part for part in content if part["type"] == "image"]) == 1
    assert extractor.model_name == "claude-haiku-5-5"


def test_vision_extractor_wraps_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": "image is not supported",
                },
            },
        )

    _install_transport(monkeypatch, handler)
    extractor = AnthropicVisionExtractor(
        api_key="test-key",
        base_url="https://api.anthropic.com",
        model="claude-haiku-5-5",
        timeout_seconds=5.0,
    )

    with pytest.raises(VisionExtractionError) as info:
        asyncio.run(extractor.extract(b"image", "image/png", system_prompt="Prompt"))

    assert "Vision extraction failed" in str(info.value)


# ---------------------------------------------------------------------------
# Visible thinking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-opus-5-5", {"type": "adaptive", "display": "summarized"}),
        ("claude-sonnet-5-5", {"type": "adaptive", "display": "summarized"}),
        ("claude-haiku-5-5", {"type": "adaptive", "display": "summarized"}),
        ("claude-fable-5-2", {"type": "adaptive", "display": "summarized"}),
        ("anthropic.claude-opus-5-5", {"type": "adaptive", "display": "summarized"}),
        ("claude-haiku-4-5", None),
        ("claude-opus-4-7", None),
        ("some-gateway-model", None),
    ],
)
def test_chat_asks_for_summarized_thinking_only_on_hidden_thinking_models(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    expected: dict[str, str] | None,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    monkeypatch.setattr(anthropic_client, "_THINKING_UNSUPPORTED", set())
    client = _make_client(model=model)

    asyncio.run(client.complete_chat([{"role": "user", "content": "Question"}], []))

    assert _request_json(calls[0]).get("thinking") == expected


def test_text_completions_never_send_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    asyncio.run(_make_client(model="claude-opus-5-5").complete_text("System", "User"))

    assert "thinking" not in _request_json(calls[0])


def test_rejected_thinking_field_is_retried_without_it_and_remembered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = _request_json(request)
        calls.append(payload)
        if "thinking" in payload:
            return httpx.Response(
                400,
                json={
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": "thinking.display: Extra inputs are not permitted",
                    },
                },
            )
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    monkeypatch.setattr(anthropic_client, "_THINKING_UNSUPPORTED", set())
    client = _make_client(model="claude-opus-5-5")

    first = asyncio.run(client.complete_chat([{"role": "user", "content": "Q"}], []))
    second = asyncio.run(client.complete_chat([{"role": "user", "content": "Q"}], []))

    assert first.text == "OK"
    assert second.text == "OK"
    assert ["thinking" in call for call in calls] == [True, False, False]


def test_unrelated_400_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            400,
            json={
                "type": "error",
                "error": {"type": "invalid_request_error", "message": "messages: empty"},
            },
        )

    _install_transport(monkeypatch, handler)
    monkeypatch.setattr(anthropic_client, "_THINKING_UNSUPPORTED", set())

    with pytest.raises(AiProviderError):
        asyncio.run(
            _make_client(model="claude-opus-5-5").complete_chat(
                [{"role": "user", "content": "Q"}], []
            )
        )
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Failover triggers through the SDK: one attempt each, typed mapping
# ---------------------------------------------------------------------------


def _failure(kind: str) -> Callable[[httpx.Request], httpx.Response]:
    def fail(request: httpx.Request) -> httpx.Response:
        if kind == "timeout":
            raise httpx.ReadTimeout("read timed out", request=request)
        if kind == "connect":
            raise httpx.ConnectError("connection refused", request=request)
        if kind == "malformed":
            return httpx.Response(200, json={"unexpected": True})
        if kind == "not_json":
            return httpx.Response(200, text="<html>gateway</html>")
        if kind == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.example.com"})
        status = int(kind)
        return httpx.Response(status, json={"error": {"message": f"failure {status}"}})

    return fail


@pytest.mark.parametrize(
    "kind",
    ["timeout", "connect", "malformed", "not_json", "redirect", "401", "404", "429", "500", "529"],
)
@pytest.mark.parametrize("stream", [False, True])
def test_failover_triggers_raise_once_without_sdk_retries(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    stream: bool,
) -> None:
    calls: list[httpx.Request] = []
    fail = _failure(kind)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return fail(request)

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=stream)
        )

    # max_retries=0: the backup endpoint takes over, the SDK never retries,
    # and a redirect is never followed to another host.
    assert len(calls) == 1
    assert calls[0].url.host == "api.anthropic.com"
    assert not isinstance(info.value, AiContextWindowError)
    if kind in {"timeout", "connect"}:
        assert info.value.retryable is True
        assert info.value.provider_error_type == (
            "ReadTimeout" if kind == "timeout" else "ConnectError"
        )
    elif kind == "redirect":
        assert info.value.status_code == 302


def test_non_stream_total_deadline_is_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anthropic_client, "non_stream_deadline", lambda _timeout: 0.05)

    async def handler(_request: httpx.Request) -> httpx.Response:
        # A queued request whose keep-alives never reach a read timeout.
        await asyncio.sleep(2)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "late"}]))

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_text("System", "User"))

    assert info.value.retryable is True
    assert info.value.provider_error_type == "TimeoutError"


class _PingOnlyStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> Any:
        start = {
            "type": "message_start",
            "message": {
                "id": "msg_ping",
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": "claude-haiku-5-5",
                "stop_reason": None,
                "usage": {"input_tokens": 1, "output_tokens": 0},
            },
        }
        yield f"event: message_start\ndata: {json.dumps(start)}\n\n".encode()
        for _ in range(20):
            await asyncio.sleep(0.2)
            yield b'event: ping\ndata: {"type": "ping"}\n\n'


def test_ping_only_stream_trips_the_idle_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # The SDK drops ``ping`` events, so they never move the idle deadline.
    _install_transport(
        monkeypatch,
        lambda _request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_PingOnlyStream()
        ),
    )

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client(timeout_seconds=1.0).complete_chat(
                [{"role": "user", "content": "Hi"}], [], stream=True
            )
        )

    assert info.value.retryable is True
    assert "no progress" in (info.value.provider_error_message or "")


def _stream_with(blocks: list[tuple[str, dict[str, Any]]], stop_reason: str) -> str:
    start = {
        "type": "message_start",
        "message": {
            "id": "msg_s",
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": "claude-haiku-5-5",
            "stop_reason": None,
            "usage": {"input_tokens": 1, "output_tokens": 0},
        },
    }
    end: list[tuple[str, dict[str, Any]]] = [
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason},
                "usage": {"output_tokens": 3},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return _sse([("message_start", start), *blocks, *end])


@pytest.mark.parametrize("stream", [False, True])
def test_stop_reasons_map_to_context_and_output_limit(
    monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    def respond(stop_reason: str) -> Callable[[httpx.Request], httpx.Response]:
        if stream:
            return lambda _request: _streaming_response(_stream_with([], stop_reason))
        return lambda _request: httpx.Response(200, json=_message_body([], stop_reason=stop_reason))

    _install_transport(monkeypatch, respond("model_context_window_exceeded"))
    with pytest.raises(AiContextWindowError):
        asyncio.run(
            _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=stream)
        )

    _install_transport(monkeypatch, respond("max_tokens"))
    with pytest.raises(AiOutputLimitError):
        asyncio.run(
            _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=stream)
        )


def test_streamed_tool_input_keeps_the_model_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = '{"query": "cats", "limit": 3}'
    blocks: list[tuple[str, dict[str, Any]]] = [
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "toolu_1", "name": "s", "input": {}},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": raw[:10]},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": raw[10:]},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ]
    _install_transport(
        monkeypatch, lambda _request: _streaming_response(_stream_with(blocks, "tool_use"))
    )

    result = asyncio.run(
        _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True)
    )

    call = result.tool_calls[0]
    assert call.arguments == {"query": "cats", "limit": 3}
    # Replayed history stays byte-identical to what the model produced.
    assert call.raw_arguments == raw
    assert result.raw_assistant_message["tool_calls"][0]["function"]["arguments"] == raw


def test_sdk_client_options(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[dict[str, Any]] = []
    sent: list[httpx.Request] = []
    real = anthropic_client.AsyncAnthropic

    def spy(**kwargs: Any) -> Any:
        built.append(kwargs)
        return real(**kwargs)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    monkeypatch.setattr(anthropic_client, "AsyncAnthropic", spy)
    _install_transport(monkeypatch, handler)
    # An ambient credential never replaces the endpoint row's key.
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "ambient-token")

    asyncio.run(_make_client(timeout_seconds=7.0).probe())

    assert built[0]["max_retries"] == 0
    assert built[0]["timeout"] == 7.0
    assert built[0]["api_key"] == "test-key"
    assert built[0]["base_url"] == "https://api.anthropic.com"
    assert sent[0].headers["x-api-key"] == "test-key"
    assert "authorization" not in sent[0].headers
    assert _request_json(sent[0])["max_tokens"] == PROBE_MAX_TOKENS


# ---------------------------------------------------------------------------
# Review fixes: wire headers, raw stream events, callbacks, transport causes
# ---------------------------------------------------------------------------


def _text_stream(text: str) -> str:
    blocks: list[tuple[str, dict[str, Any]]] = [
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ]
    return _stream_with(blocks, "end_turn")


@pytest.mark.parametrize("stream", [False, True])
def test_wire_headers_send_x_api_key_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stream: bool
) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if stream:
            return _streaming_response(_text_stream("OK"))
        return httpx.Response(200, json=_message_body([{"type": "text", "text": "OK"}]))

    _install_transport(monkeypatch, handler)
    # The SDK would merge this variable into every request. Startup (the
    # module import) removes it once, with a warning that names only the
    # variable.
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Injected: yes")
    with caplog.at_level(logging.WARNING, logger=anthropic_client.logger.name):
        anthropic_client._scrub_custom_headers_env()
    assert "ANTHROPIC_CUSTOM_HEADERS" not in os.environ
    assert "ignoring ANTHROPIC_CUSTOM_HEADERS" in caplog.text
    assert "X-Injected" not in caplog.text

    asyncio.run(
        _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=stream)
    )

    headers = sent[0].headers
    assert headers["x-api-key"] == "test-key"
    assert "authorization" not in headers
    assert "x-injected" not in headers
    assert not [name for name in headers if name.lower().startswith("x-stainless")]
    assert headers["anthropic-version"] == "2026-10-21"


def test_production_http_client_does_not_follow_redirects() -> None:
    client = anthropic_client._http_client("test-key")
    try:
        assert client.follow_redirects is False
    finally:
        asyncio.run(client.aclose())


def _tool_stream(raw: str, *, text: str = "") -> str:
    blocks: list[tuple[str, dict[str, Any]]] = []
    index = 0
    if text:
        blocks += [
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ]
        index = 1
    blocks += [
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": index,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_bad",
                    "name": "search_knowledge",
                    "input": {},
                },
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "input_json_delta", "partial_json": raw},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": index}),
    ]
    return _stream_with(blocks, "tool_use")


def test_invalid_streamed_tool_json_is_a_correctable_parse_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = '{"query": "cats"} trailing'
    _install_transport(
        monkeypatch,
        lambda _request: _streaming_response(_tool_stream(raw, text="Looking.")),
    )
    deltas: list[str] = []

    async def collect(piece: str) -> None:
        deltas.append(piece)

    result = asyncio.run(
        _make_client().complete_chat(
            [{"role": "user", "content": "Hi"}],
            [],
            stream=True,
            listener=CallbackStreamListener(on_text=collect),
        )
    )

    assert deltas == ["Looking."]
    assert result.text == "Looking."
    call = result.tool_calls[0]
    assert call.call_id == "toolu_bad"
    assert call.arguments == {}
    assert call.parse_error is not None
    assert "not valid JSON" in call.parse_error
    assert call.raw_arguments == raw


class _CallbackFailure(Exception):
    pass


@pytest.mark.parametrize(
    "error", [_CallbackFailure("ui gone"), ValueError("bad"), TimeoutError("slow")]
)
@pytest.mark.parametrize("kind", ["text", "reasoning"])
def test_callback_exceptions_propagate_unchanged(
    monkeypatch: pytest.MonkeyPatch, error: Exception, kind: str
) -> None:
    blocks: list[tuple[str, dict[str, Any]]] = [
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "Hmm"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Hi"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
    ]
    _install_transport(
        monkeypatch,
        lambda _request: _streaming_response(_stream_with(blocks, "end_turn")),
    )

    async def fail(_piece: str) -> None:
        raise error

    listener = (
        CallbackStreamListener(on_text=fail)
        if kind == "text"
        else CallbackStreamListener(on_reasoning=fail)
    )
    with pytest.raises(type(error)) as info:
        asyncio.run(
            _make_client().complete_chat(
                [{"role": "user", "content": "Hi"}], [], stream=True, listener=listener
            )
        )

    assert info.value is error
    assert not isinstance(info.value, AiProviderError)


class _DroppedStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> Any:
        body = _text_stream("partial")
        # Everything up to the text delta, then the connection resets.
        cut = body.index("event: content_block_stop")
        yield body[:cut].encode()
        raise httpx.ReadError("connection reset by peer")


def test_connection_dropped_mid_stream_is_a_retryable_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_transport(
        monkeypatch,
        lambda _request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_DroppedStream()
        ),
    )
    deltas: list[str] = []

    async def collect(piece: str) -> None:
        deltas.append(piece)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(
            _make_client().complete_chat(
                [{"role": "user", "content": "Hi"}],
                [],
                stream=True,
                listener=CallbackStreamListener(on_text=collect),
            )
        )

    assert deltas == ["partial"]
    assert not isinstance(info.value, AiContextWindowError)
    assert info.value.retryable is True
    assert info.value.provider_error_type == "ReadError"


def test_non_transport_connection_cause_is_not_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.UnsupportedProtocol("unsupported scheme", request=request)

    _install_transport(monkeypatch, handler)

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_text("System", "User"))

    assert info.value.retryable is False
    assert info.value.provider_error_type == "UnsupportedProtocol"


def test_sdk_debug_logging_stays_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.infrastructure.logger.logging import configure_logging

    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    names = ("anthropic", "httpx2", "httpcore2")
    saved = {name: logging.getLogger(name).level for name in names}
    # What ``import anthropic`` does when ANTHROPIC_LOG=debug is set.
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    for name in names:
        logging.getLogger(name).setLevel(logging.DEBUG)
    try:
        configure_logging(debug=True)
        for name in names:
            assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)


def test_server_tool_input_never_becomes_a_client_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks: list[tuple[str, dict[str, Any]]] = [
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "server_tool_use",
                    "id": "srvtoolu_1",
                    "name": "web_search",
                    "input": {},
                },
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": '{"query": "cats"}'},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Found cats."},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
    ]
    _install_transport(
        monkeypatch,
        lambda _request: _streaming_response(_stream_with(blocks, "end_turn")),
    )

    result = asyncio.run(
        _make_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True)
    )

    assert result.tool_calls == []
    assert result.text == "Found cats."


def test_non_stream_status_error_is_not_chained(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_transport(
        monkeypatch,
        lambda _request: httpx.Response(
            500,
            headers={"request-id": "req_500"},
            json={
                "type": "error",
                "error": {"type": "api_error", "message": "boom"},
                "request_id": "req_500",
            },
        ),
    )

    with pytest.raises(AiProviderError) as info:
        asyncio.run(_make_client().complete_text("System", "User"))

    assert info.value.provider_request_id == "req_500"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
