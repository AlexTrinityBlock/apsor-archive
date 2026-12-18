"""Offline contract tests for the native Gemini adapter on the official SDK.

``GeminiClient`` hands the official ``google-genai`` SDK an ``httpx2`` client
built by ``gemini_client._http_client``; the tests wrap that function so the
production client (no redirects, no telemetry header) runs over
``httpx2.MockTransport``. No test opens a socket. The cases cover message and
tool translation, streamed text and thought deltas, thought-signature round
trips, JSON mode, effort mapping, the mapping of SDK errors onto the failover
errors, and the absence of SDK retries.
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
from app.module.agent.protocol.chat_generator_protocol import ChatResult, ChatToolCall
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


@pytest.fixture(autouse=True)
def _fresh_learned_state() -> None:
    gemini_client._CAP_UNSUPPORTED.clear()
    gemini_client._THINKING_UNSUPPORTED.clear()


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


def _response(
    parts: list[dict[str, Any]],
    *,
    finish: str | None = "STOP",
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    candidate: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
    if finish is not None:
        candidate["finishReason"] = finish
    body: dict[str, Any] = {
        "candidates": [candidate],
        "modelVersion": "gemini-4-carbon",
        "responseId": "resp-1",
    }
    if usage is not None:
        body["usageMetadata"] = usage
    return body


def _sse(chunks: list[dict[str, Any]]) -> httpx2.Response:
    body = "".join(f"data: {json.dumps(chunk)}\r\n\r\n" for chunk in chunks)
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, content=body.encode()
    )


def _body(request: httpx2.Request) -> dict[str, Any]:
    parsed = json.loads(request.content)
    assert isinstance(parsed, dict)
    return parsed


def _error(status: int, message: str, state: str, **extra: Any) -> httpx2.Response:
    error: dict[str, Any] = {"code": status, "message": message, "status": state}
    error.update(extra)
    return httpx2.Response(status, json={"error": error})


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
        lambda _request: httpx2.Response(
            200,
            json=_response(
                [{"text": "Hello"}],
                usage={
                    "promptTokenCount": 10,
                    "cachedContentTokenCount": 4,
                    "candidatesTokenCount": 3,
                    "thoughtsTokenCount": 2,
                    "totalTokenCount": 15,
                },
            ),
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
    assert str(request.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-carbon:generateContent"
    )
    assert request.headers["x-goog-api-key"] == KEY
    # The SDK's host-describing telemetry header is dropped.
    assert "x-goog-api-client" not in request.headers
    body = _body(request)
    assert body["contents"] == [{"parts": [{"text": "Hi"}], "role": "user"}]
    assert body["systemInstruction"]["parts"] == [{"text": "System."}]
    config = body["generationConfig"]
    assert config["maxOutputTokens"] == 2000
    # Background calls do not ask for thought summaries.
    assert "include_thoughts" not in json.dumps(config)
    assert "LOW" in json.dumps(config["thinkingConfig"])


def test_complete_json_uses_the_json_mime_type(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch,
        lambda _request: httpx2.Response(200, json=_response([{"text": '{"ok": true}'}])),
    )
    result = asyncio.run(_client().complete_json("Extract.", "text"))

    assert json.loads(result.text) == {"ok": True}
    assert _body(seen[0])["generationConfig"]["responseMimeType"] == "application/json"


def test_invalid_json_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(200, json=_response([{"text": "not json"}])),
    )
    with pytest.raises(AiProviderError, match="invalid JSON"):
        asyncio.run(_client().complete_json("Extract.", "text"))


def test_versioned_base_url_resolves_to_the_same_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([{"text": "OK"}]))
    )
    asyncio.run(
        _client(base_url="https://generativelanguage.googleapis.com/v1beta/").complete_text(
            "s", "u"
        )
    )
    assert str(seen[0].url).startswith(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-carbon:"
    )


def test_probe_accepts_a_reply_that_thinking_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch,
        lambda _request: httpx2.Response(200, json=_response([], finish="MAX_TOKENS")),
    )
    result = asyncio.run(_client().probe(max_tokens=16))

    assert result.text == ""
    assert _body(seen[0])["generationConfig"]["maxOutputTokens"] == 16


def test_text_without_output_at_the_cap_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(200, json=_response([], finish="MAX_TOKENS")),
    )
    with pytest.raises(AiOutputLimitError):
        asyncio.run(_client().complete_text("s", "u"))


def test_brief_sends_the_lowest_effort_and_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([{"text": "ctx"}]))
    )
    client = _client(reasoning_effort="high", brief_reasoning_effort="low")
    asyncio.run(client.complete_brief("s", "u", max_tokens=120))

    config = _body(seen[0])["generationConfig"]
    assert config["maxOutputTokens"] == 120
    assert "LOW" in json.dumps(config["thinkingConfig"])


# ---------------------------------------------------------------------------
# Effort -> thinking_config
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "effort", "level", "budget"),
    [
        ("gemini-4-carbon", "medium", "MEDIUM", None),
        ("gemini-helium", "minimal", "MINIMAL", None),
        ("gemini-4-neon", "xhigh", "XHIGH", None),
        ("gemini-2.5-flash", "none", None, 0),
        ("gemini-2.5-pro", "high", None, 24576),
        ("models/gemini-2.5-flash-lite", "low", None, 1024),
        ("gemini-4-carbon", "2048", None, 2048),
    ],
)
def test_effort_maps_onto_thinking_config(
    model: str, effort: str, level: str | None, budget: int | None
) -> None:
    config = gemini_client._thinking_config(model, effort, include_thoughts=False)
    assert config is not None
    assert (config.thinking_level.value if config.thinking_level else None) == level
    assert config.thinking_budget == budget
    assert config.include_thoughts is None


def test_empty_or_inexpressible_effort_is_omitted() -> None:
    assert gemini_client._thinking_config("gemini-4-carbon", "", include_thoughts=False) is None
    assert gemini_client._thinking_config("gemini-4-carbon", "max", include_thoughts=False) is None
    # Chat still asks for thought summaries without a level.
    chat = gemini_client._thinking_config("gemini-4-carbon", None, include_thoughts=True)
    assert chat is not None
    assert chat.include_thoughts is True
    assert chat.thinking_level is None


# ---------------------------------------------------------------------------
# Chat translation
# ---------------------------------------------------------------------------


def test_messages_and_tools_translate_to_contents(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([{"text": "Done."}]))
    )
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
    assert body["systemInstruction"]["parts"] == [{"text": "You are the librarian."}]
    contents = body["contents"]
    assert [content["role"] for content in contents] == ["user", "model", "user"]
    user_parts = contents[0]["parts"]
    assert user_parts[0] == {"text": "Look at this"}
    assert user_parts[1]["inlineData"]["mime_type"] == "image/png"
    assert base64.b64decode(user_parts[1]["inlineData"]["data"]) == b"\x89PNG-bytes"

    model_parts = contents[1]["parts"]
    assert model_parts[0] == {"text": "Searching."}
    first, second = model_parts[1], model_parts[2]
    assert first["functionCall"] == {"id": "call_a", "name": "search", "args": {"query": "cats"}}
    assert base64.urlsafe_b64decode(first["thoughtSignature"] + "==") == b"sig-a"
    # A parallel call has no signature of its own and gets none.
    assert second["functionCall"]["args"] == {"query": "dogs"}
    assert "thoughtSignature" not in second

    results = contents[2]["parts"]
    # Every function response comes first, together; the tool's image and the
    # later status block follow them.
    assert results[0]["functionResponse"] == {
        "id": "call_a",
        "name": "search",
        "response": {"output": "cat result"},
    }
    assert results[1]["functionResponse"]["name"] == "search"
    assert results[1]["functionResponse"]["response"] == {"output": "dog result"}
    assert results[2] == {"text": '<tool_image call_id="call_b" />'}
    assert "inlineData" in results[3]
    assert results[4] == {"text": "<agent_status>step 2</agent_status>"}

    tools = body["tools"]
    declaration = tools[0]["functionDeclarations"][0]
    assert declaration["name"] == "search"
    assert declaration["description"] == "Search the archive."
    # The JSON Schema passes through unchanged.
    assert declaration["parameters_json_schema"] == SEARCH_TOOL["function"]["parameters"]
    assert body["generationConfig"]["thinkingConfig"]["include_thoughts"] is True


def test_a_call_without_a_signature_gets_the_documented_skip_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([{"text": "ok"}]))
    )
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
    call = _body(seen[0])["contents"][1]["parts"][0]
    assert call["thoughtSignature"] == "skip_thought_signature_validator"

    # Gemini 2.5 does not validate signatures; nothing is invented there.
    seen.clear()
    asyncio.run(_client(model="gemini-2.5-flash").complete_chat(messages, [SEARCH_TOOL]))
    assert "thoughtSignature" not in _body(seen[0])["contents"][1]["parts"][0]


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
                {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": "Thinking about it", "thought": True}],
                            }
                        }
                    ]
                },
                {
                    "candidates": [
                        {"content": {"role": "model", "parts": [{"text": "Let me look."}]}}
                    ]
                },
                {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "search",
                                            "args": {"query": "cats"},
                                        },
                                        "thoughtSignature": encoded,
                                    },
                                    {"functionCall": {"name": "search", "args": {"query": "x"}}},
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 7,
                        "candidatesTokenCount": 4,
                        "thoughtsTokenCount": 3,
                        "totalTokenCount": 14,
                    },
                    "modelVersion": "gemini-4-carbon",
                },
            ]
        ),
    )
    text_deltas: list[str] = []
    reasoning_deltas: list[str] = []

    async def on_text(piece: str) -> None:
        text_deltas.append(piece)

    async def on_reasoning(piece: str) -> None:
        reasoning_deltas.append(piece)

    result = asyncio.run(
        _client().complete_chat(
            [{"role": "user", "content": "Find cats"}],
            [SEARCH_TOOL],
            on_text_delta=on_text,
            on_reasoning_delta=on_reasoning,
        )
    )

    assert "streamGenerateContent" in str(seen[0].url)
    assert text_deltas == ["Let me look."]
    assert reasoning_deltas == ["Thinking about it"]
    assert result.text == "Let me look."
    assert result.reasoning == "Thinking about it"
    assert result.finish_reason == "tool_calls"
    assert result.usage["reasoning_tokens"] == 3
    first, second = result.tool_calls
    assert first.name == "search"
    assert first.arguments == {"query": "cats"}
    assert first.raw_arguments == '{"query":"cats"}'
    # Gemini gave no id, so one is generated.
    assert first.call_id.startswith("call_gm_")
    assert first.call_id != second.call_id
    assert first.extra_content == {"google": {"thought_signature": encoded}}
    assert second.extra_content is None

    # The agent stores the call with its signature; the next request sends it
    # back on the same call, and the generated id is never sent to Gemini.
    stored = _assistant_message(result)
    assert stored["tool_calls"][0]["extra_content"] == first.extra_content
    replay = json.loads(json.dumps(stored))
    follow_up = _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([{"text": "Found."}]))
    )
    asyncio.run(
        _client().complete_chat(
            [
                {"role": "user", "content": "Find cats"},
                replay,
                {"role": "tool", "tool_call_id": first.call_id, "content": "a cat"},
                {"role": "tool", "tool_call_id": second.call_id, "content": "x"},
            ],
            [SEARCH_TOOL],
        )
    )
    parts = _body(follow_up[0])["contents"][1]["parts"]
    assert parts[0] == {"text": "Let me look."}
    assert base64.urlsafe_b64decode(parts[1]["thoughtSignature"] + "==") == signature
    assert "id" not in parts[1]["functionCall"]
    assert "thoughtSignature" not in parts[2]
    responses = _body(follow_up[0])["contents"][2]["parts"]
    assert [part["functionResponse"]["name"] for part in responses] == ["search", "search"]
    assert "id" not in responses[0]["functionResponse"]


def test_a_reply_signature_is_kept_and_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    encoded = base64.b64encode(b"reply-sig").decode()
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(
            200,
            json=_response([{"text": "Answer."}, {"text": "", "thoughtSignature": encoded}]),
        ),
    )
    result = asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    assert result.extra_content == {"google": {"thought_signature": encoded}}
    stored = _assistant_message(result)
    assert stored["extra_content"] == result.extra_content

    _, contents = gemini_client.translate_messages(
        [{"role": "user", "content": "Q"}, stored, {"role": "user", "content": "More"}],
        model="gemini-4-carbon",
    )
    part = contents[1].parts[0]  # type: ignore[index]
    assert part.text == "Answer."
    assert part.thought_signature == b"reply-sig"


def test_stream_without_a_finish_reason_is_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _sse(
            [{"candidates": [{"content": {"role": "model", "parts": [{"text": "partial"}]}}]}]
        ),
    )
    with pytest.raises(AiProviderError, match="truncated") as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], [], stream=True))
    assert raised.value.retryable is True


def test_a_raising_callback_is_not_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: _sse([_response([{"text": "hello"}])]),
    )

    class CallbackError(Exception):
        pass

    async def explode(_piece: str) -> None:
        raise CallbackError

    with pytest.raises(CallbackError):
        asyncio.run(
            _client().complete_chat([{"role": "user", "content": "Q"}], [], on_text_delta=explode)
        )


# ---------------------------------------------------------------------------
# Empty, blocked, and limited responses
# ---------------------------------------------------------------------------


def test_chat_at_the_cap_without_output_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(
            200, json=_response([{"text": "deep thought", "thought": True}], finish="MAX_TOKENS")
        ),
    )
    with pytest.raises(AiOutputLimitError) as raised:
        asyncio.run(
            _client(chat_max_tokens=500).complete_chat([{"role": "user", "content": "Q"}], [])
        )
    assert raised.value.reasoning_chars == len("deep thought")


def test_an_empty_stop_is_an_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, lambda _request: httpx2.Response(200, json=_response([])))
    with pytest.raises(AiEmptyResponseError):
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))


def test_a_safety_block_is_a_clear_non_retryable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([], finish="SAFETY"))
    )
    with pytest.raises(AiProviderError, match="withheld the response") as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], []))
    assert raised.value.retryable is False
    assert raised.value.provider_error_code == "SAFETY"


def test_a_blocked_prompt_is_a_clear_non_retryable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda _request: httpx2.Response(
            200, json={"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}
        ),
    )
    with pytest.raises(AiProviderError, match="blocked the prompt") as raised:
        asyncio.run(_client().complete_text("s", "u"))
    assert raised.value.retryable is False
    assert raised.value.provider_error_code == "PROHIBITED_CONTENT"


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
    with pytest.raises(AiProviderError) as raised:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Q"}], [], stream=True))
    error = raised.value
    assert not isinstance(error, AiContextWindowError)
    assert error.status_code == status
    assert error.retryable is retryable
    assert error.provider_error_type == state
    # The SDK's own retries are off: exactly one request.
    assert len(seen) == 1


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
    with pytest.raises(AiProviderError):
        asyncio.run(_client().complete_text("s", "u"))
    assert len(seen) == 1
    assert seen[0].url.host == "generativelanguage.googleapis.com"


def test_a_rejected_cap_is_resent_once_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if "maxOutputTokens" in _body(request).get("generationConfig", {}):
            return _error(400, "max_output_tokens is out of range", "INVALID_ARGUMENT")
        return httpx2.Response(200, json=_response([{"text": "OK"}]))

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
        if "thinkingConfig" in _body(request).get("generationConfig", {}):
            return _error(400, "Thinking is not supported for this model.", "INVALID_ARGUMENT")
        return httpx2.Response(200, json=_response([{"text": "OK"}]))

    seen = _install(monkeypatch, handler)
    result = asyncio.run(
        _client(model="gemma-4").complete_chat([{"role": "user", "content": "Q"}], [])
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
    seen = _install(
        monkeypatch, lambda _request: httpx2.Response(200, json=_response([{"text": "OK"}]))
    )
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
        monkeypatch,
        lambda _request: httpx2.Response(
            200,
            json=_response([{"text": json.dumps({"text": "Receipt", "title": "Shop"})}]),
        ),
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
    parts = body["contents"][0]["parts"]
    assert parts[1]["inlineData"]["mime_type"] == "image/jpeg"
    assert base64.b64decode(parts[1]["inlineData"]["data"]) == b"img-bytes"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["maxOutputTokens"] == 2400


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
