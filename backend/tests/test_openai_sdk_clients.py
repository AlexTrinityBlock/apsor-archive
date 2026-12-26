"""The OpenAI-compatible adapters on the official ``openai`` SDK.

Every request goes through ``httpx2.MockTransport`` behind the SDK; no socket is
opened. These tests pin the behaviour the account fallback depends on: each
provider failure becomes an ``AiProviderError`` raised after exactly one
request (the SDK's own retries are off), context and output limits keep their
own errors, and keys never reach a log line.
"""

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest

from app.infrastructure.ai import openai_sdk
from app.infrastructure.ai.deepseek_client import DeepSeekClient
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.vision_client import DeepSeekVisionClient, VisionProviderError
from app.infrastructure.embedding.http_embedder import OpenAICompatibleEmbedder
from app.module.agent.domain.provider_failure_domain import is_transient
from app.module.agent.protocol.chat_generator_protocol import (
    CallbackStreamListener,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiOutputLimitError,
    AiProviderError,
    EmbeddingProviderError,
)
from tests.openai_transport import install_openai_transport, sse_response

KEY = "sk-test-secret-key-0000"


def _client(*, timeout_seconds: float = 5.0, supports_thinking: bool = True) -> DeepSeekClient:
    return DeepSeekClient(
        api_key=KEY,
        base_url="https://llm.example.com/v1",
        model="deepseek-flash",
        timeout_seconds=timeout_seconds,
        max_tokens=1_800,
        chat_max_tokens=8_000,
        temperature=0.0,
        supports_thinking=supports_thinking,
    )


def _completion(text: str = "OK") -> dict[str, Any]:
    return {
        "model": "deepseek-flash",
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 9,
            "completion_tokens": 1,
            "total_tokens": 10,
            "prompt_cache_hit_tokens": 4,
            "prompt_cache_miss_tokens": 5,
        },
    }


# Exactly what every SDK request may carry: no ``x-stainless-*`` fingerprint,
# no organization or project header.
SENT_HEADERS = {
    "accept",
    "accept-encoding",
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "host",
    "user-agent",
}
# ``with_raw_response`` / ``with_streaming_response`` (README "Accessing raw
# response data") work by sending this SDK mode flag and reading it back from
# the request; its value is only ``true`` or ``stream``.
RAW_MODE = "x-stainless-raw-response"


def _chat(client: DeepSeekClient, *, stream: bool = False) -> Any:
    return asyncio.run(client.complete_chat([{"role": "user", "content": "Hi"}], [], stream=stream))


def test_request_shape_auth_and_deepseek_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    result = _chat(_client())

    assert result.text == "OK"
    # DeepSeek's cache counters pass through the SDK's usage model.
    assert result.usage["prompt_cache_hit_tokens"] == 4
    assert result.usage["prompt_cache_miss_tokens"] == 5
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://llm.example.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["model"] == "deepseek-flash"
    assert body["messages"] == [{"role": "user", "content": "Hi"}]
    assert body["max_tokens"] == 8_000
    assert body["stream"] is False
    # An empty effort on a deepseek endpoint turns thinking off via extra_body.
    assert body["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in body
    assert "extra_body" not in body


def test_assistant_reasoning_content_is_sent_back_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DeepSeek needs earlier ``reasoning_content`` in tool turns; the SDK keeps it."""
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    messages = [
        {"role": "user", "content": "Find it"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "I should search.",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"q":"x"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "result"},
    ]
    asyncio.run(_client().complete_chat(messages, []))
    assert json.loads(requests[0].content)["messages"] == messages


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(500, True), (503, True), (429, True), (401, False), (402, False), (404, False)],
)
def test_non_2xx_is_one_request_and_a_provider_error(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    retryable: bool,
) -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(
            status,
            headers={"x-request-id": "req-1"},
            json={"error": {"message": "upstream said no", "code": "some_code"}},
        )

    install_openai_transport(monkeypatch, handler)
    for stream in (False, True):
        calls.clear()
        with pytest.raises(AiProviderError) as caught:
            _chat(_client(), stream=stream)
        assert not isinstance(caught.value, AiContextWindowError)
        assert caught.value.status_code == status
        assert caught.value.retryable is retryable
        assert caught.value.provider_request_id == "req-1"
        assert caught.value.provider_error_code == "some_code"
        # max_retries=0: the backup endpoint takes over at once.
        assert len(calls) == 1


def test_a_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(307, headers={"location": "https://elsewhere.example/x"})

    install_openai_transport(monkeypatch, handler)
    with pytest.raises(AiProviderError) as caught:
        _chat(_client())
    assert caught.value.status_code == 307
    assert len(calls) == 1


def test_context_window_400_is_not_a_failover_error(monkeypatch: pytest.MonkeyPatch) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(
            400,
            json={"error": {"message": "This model's maximum context length is 1000 tokens"}},
        ),
    )
    for stream in (False, True):
        with pytest.raises(AiContextWindowError):
            _chat(_client(), stream=stream)


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (httpx2.ConnectError("refused"), "ConnectError"),
        (httpx2.ReadTimeout("slow"), "ReadTimeout"),
        (httpx2.RemoteProtocolError("reset"), "RemoteProtocolError"),
    ],
)
def test_transport_failures_are_retryable_network_errors(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    name: str,
) -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        raise error

    install_openai_transport(monkeypatch, handler)
    for stream in (False, True):
        calls.clear()
        with pytest.raises(AiProviderError) as caught:
            _chat(_client(), stream=stream)
        assert caught.value.retryable is True
        assert caught.value.status_code is None
        assert caught.value.provider_error_type == name
        assert len(calls) == 1


def test_a_malformed_2xx_body_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = [
        httpx2.Response(200, headers={"content-type": "application/json"}, content=b"{nope"),
        httpx2.Response(200, headers={"content-type": "text/html"}, content=b"<html></html>"),
        httpx2.Response(200, json={"choices": []}),
        httpx2.Response(200, json={"choices": ["not an object"]}),
    ]
    for response in bodies:
        install_openai_transport(monkeypatch, lambda request, response=response: response)
        with pytest.raises(AiProviderError) as caught:
            _chat(_client())
        assert "malformed" in str(caught.value)
        assert caught.value.status_code == 200


def test_a_stream_line_that_is_not_json_fails_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(["data: {not json", "data: [DONE]"]),
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client(), stream=True)
    assert "malformed stream" in str(caught.value)
    assert caught.value.retryable is True


def test_an_error_object_inside_a_stream_is_a_provider_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            ['data: {"error":{"message":"overloaded","code":"server_busy"}}']
        ),
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client(), stream=True)
    assert caught.value.provider_error_code == "server_busy"


def test_stream_length_without_output_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            [
                'data: {"choices":[{"delta":{"reasoning_content":"Hmm"}}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"length"}]}',
                "data: [DONE]",
            ]
        ),
    )
    with pytest.raises(AiOutputLimitError):
        _chat(_client(), stream=True)


def test_streamed_tool_calls_accumulate_by_index(monkeypatch: pytest.MonkeyPatch) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            [
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a",'
                '"type":"function","function":{"name":"search","arguments":"{\\"q\\":"}}]}}]}',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
                '"function":{"arguments":"\\"x\\"}"}}]}}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}],'
                '"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}',
                "data: [DONE]",
            ]
        ),
    )
    result = _chat(_client(), stream=True)
    assert result.finish_reason == "tool_calls"
    assert [(call.call_id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_a", "search", {"q": "x"})
    ]
    assert result.usage["total_tokens"] == 5


def test_a_stream_without_finish_and_only_partial_tool_calls_is_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            [
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a",'
                '"function":{"name":"search","arguments":"{\\"q\\""}}]}}]}',
            ]
        ),
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client(), stream=True)
    assert "truncated stream" in str(caught.value)


def test_a_name_only_tool_call_without_done_is_truncated_and_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty arguments never arrived: a tool without parameters is sent ``{}``."""
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            [
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a",'
                '"function":{"name":"search","arguments":""}}]}}]}',
            ]
        ),
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client(), stream=True)
    assert "truncated stream" in str(caught.value)
    assert caught.value.retryable is True
    assert is_transient(caught.value)


def test_a_parameterless_tool_call_with_braces_is_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            [
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a",'
                '"function":{"name":"now","arguments":"{}"}}]}}]}',
            ]
        ),
    )
    result = _chat(_client(), stream=True)
    assert result.finish_reason == "tool_calls"
    assert [(call.name, call.arguments) for call in result.tool_calls] == [("now", {})]


def test_keep_alives_alone_hit_the_stream_idle_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued stream that only sends ``: keep-alive`` still fails over in time."""

    async def keep_alives() -> AsyncIterator[bytes]:
        for _ in range(50):
            yield b": keep-alive\n\n"
            await asyncio.sleep(0.1)

    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=keep_alives(),
        ),
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client(timeout_seconds=1.0), stream=True)
    assert caught.value.retryable is True
    assert caught.value.provider_error_type == "ReadTimeout"
    assert "no progress" in str(caught.value)


def test_effort_rejection_is_resent_once_without_the_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx2.Response(
                400, json={"error": {"message": "reasoning_effort is not supported"}}
            )
        return sse_response(
            ['data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}']
        )

    install_openai_transport(monkeypatch, handler)
    client = DeepSeekClient(
        api_key=KEY,
        base_url="https://effort.example.com/v1",
        model="effortless",
        timeout_seconds=5.0,
        max_tokens=100,
        temperature=0.0,
        supports_thinking=True,
        reasoning_effort="high",
    )
    result = _chat(client, stream=True)
    assert result.text == "ok"
    assert bodies[0]["reasoning_effort"] == "high"
    assert "thinking" not in bodies[0]
    assert "reasoning_effort" not in bodies[1]
    assert bodies[1]["thinking"] == {"type": "disabled"}


def test_the_key_never_reaches_a_log_line(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(401, json={"error": {"message": "bad key"}}),
    )
    with pytest.raises(AiProviderError):
        _chat(_client())
    assert KEY not in caplog.text


def _embedder(api_key: str | None) -> OpenAICompatibleEmbedder:
    return OpenAICompatibleEmbedder(
        base_url="http://embedding:8000/v1",
        api_key=api_key,
        model="local-model",
        dimension=3,
        timeout_seconds=5.0,
    )


def test_embedder_sends_one_float_request(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "model": "local-model",
                "data": [
                    {"object": "embedding", "index": 0, "embedding": [0.1, 0.2, 0.3]},
                    {"object": "embedding", "index": 1, "embedding": [0.4, 0.5, 0.6]},
                ],
            },
        )

    install_openai_transport(monkeypatch, handler)
    vectors = asyncio.run(_embedder("emb-key").embed(["a", "b"]))
    assert vectors == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    assert len(requests) == 1
    assert str(requests[0].url) == "http://embedding:8000/v1/embeddings"
    assert requests[0].headers["authorization"] == "Bearer emb-key"
    assert set(requests[0].headers) == SENT_HEADERS
    body = json.loads(requests[0].content)
    assert body == {"model": "local-model", "input": ["a", "b"], "encoding_format": "float"}


def test_keyless_embedder_sends_only_the_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "env-key-must-not-leak")
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200, json={"data": [{"object": "embedding", "index": 0, "embedding": [1.0]}]}
        )

    install_openai_transport(monkeypatch, handler)
    assert asyncio.run(_embedder(None).embed(["a"])) == [[1.0]]
    assert requests[0].headers["authorization"] == "Bearer EMPTY"


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (httpx2.Response(401, json={"error": {"message": "no"}}), 401),
        (httpx2.Response(503, text="busy"), 503),
        (httpx2.Response(200, json={"data": []}), None),
        (httpx2.Response(200, json={"data": [{"embedding": ["x"]}]}), None),
        (httpx2.Response(200, content=b'{"data": [{"embedding": [1e999]}]}'), None),
    ],
)
def test_embedder_failures_are_embedding_errors(
    monkeypatch: pytest.MonkeyPatch,
    response: httpx2.Response,
    status: int | None,
) -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return response

    install_openai_transport(monkeypatch, handler)
    with pytest.raises(EmbeddingProviderError) as caught:
        asyncio.run(_embedder("emb-key").embed(["a"]))
    assert caught.value.status_code == status
    assert len(calls) == 1


def test_embedder_transport_failure_is_an_embedding_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    install_openai_transport(monkeypatch, handler)
    with pytest.raises(EmbeddingProviderError) as caught:
        asyncio.run(_embedder("emb-key").embed(["a"]))
    assert caught.value.status_code is None
    assert "refused" in str(caught.value)


# ---------------------------------------------------------------------------
# Process environment never reaches a request
# ---------------------------------------------------------------------------

_AMBIENT = {
    "OPENAI_API_KEY": "sk-env-must-not-be-sent",
    "OPENAI_ADMIN_KEY": "sk-admin-must-not-be-sent",
    "OPENAI_BASE_URL": "https://env-base.example.com/v1",
    "OPENAI_ORG_ID": "org-env",
    "OPENAI_PROJECT_ID": "proj-env",
    "OPENAI_CUSTOM_HEADERS": "Authorization: Bearer X\nX-Injected: yes",
}


def _set_ambient(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _AMBIENT.items():
        monkeypatch.setenv(name, value)


def _sent_headers(monkeypatch: pytest.MonkeyPatch) -> httpx2.Headers:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    _chat(_client())
    assert len(requests) == 1
    assert str(requests[0].url) == "https://llm.example.com/v1/chat/completions"
    return requests[0].headers


def test_sdk_environment_is_cleared_and_only_the_row_key_is_sent(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _set_ambient(monkeypatch)
    caplog.set_level(logging.WARNING)

    removed = openai_sdk.clear_sdk_environment()

    assert sorted(removed) == sorted(_AMBIENT)
    assert not any(name in os.environ for name in _AMBIENT)
    # Names only, never a value.
    assert "OPENAI_API_KEY" in caplog.text
    assert not any(value in caplog.text for value in _AMBIENT.values())

    headers = _sent_headers(monkeypatch)
    assert set(headers) == SENT_HEADERS | {RAW_MODE}
    assert headers[RAW_MODE] == "true"
    assert headers["authorization"] == f"Bearer {KEY}"


def test_row_key_and_omitted_org_headers_win_even_with_the_environment_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defence in depth: a variable set after import still cannot win."""
    _set_ambient(monkeypatch)
    headers = _sent_headers(monkeypatch)
    assert headers.get_list("authorization") == [f"Bearer {KEY}"]
    assert "openai-organization" not in headers
    assert "openai-project" not in headers


def test_a_variable_set_after_import_is_cleared_by_the_next_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_ambient(monkeypatch)
    _sent_headers(monkeypatch)
    assert not any(name in os.environ for name in _AMBIENT)


def test_the_stream_and_vision_requests_carry_no_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx2.Request] = []

    def stream(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return sse_response(
            ['data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}']
        )

    install_openai_transport(monkeypatch, stream)
    _chat(_client(), stream=True)

    def vision(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        )

    install_openai_transport(monkeypatch, vision)
    _analyze()
    assert len(requests) == 2
    assert set(requests[0].headers) == SENT_HEADERS | {RAW_MODE}
    assert requests[0].headers[RAW_MODE] == "stream"
    assert set(requests[1].headers) == SENT_HEADERS


# ---------------------------------------------------------------------------
# Review follow-ups
# ---------------------------------------------------------------------------


def test_an_event_without_data_fails_with_its_own_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The SDK cannot skip an ``event: ping`` without data; the call fails over."""
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b"event: ping\n\n"
                b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        ),
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client(), stream=True)
    assert "an event without data" in str(caught.value)
    assert caught.value.retryable is True


def test_complete_tool_calls_without_finish_reason_are_a_tool_call_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response(
            [
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a",'
                '"function":{"name":"search","arguments":"{\\"q\\":\\"x\\"}"}}]}}]}',
                "data: [DONE]",
            ]
        ),
    )
    result = _chat(_client(), stream=True)
    assert result.finish_reason == "tool_calls"
    assert [(call.name, call.arguments) for call in result.tool_calls] == [("search", {"q": "x"})]


def test_non_stream_raw_assistant_message_is_the_provider_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = {
        "role": "assistant",
        "content": "",
        "reasoning_content": "Look it up.",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q":"x"}'},
            }
        ],
    }
    body = {
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }
    install_openai_transport(monkeypatch, lambda request: httpx2.Response(200, json=body))
    result = _chat(_client())
    assert result.raw_assistant_message == message
    assert result.reasoning == "Look it up."


@pytest.mark.parametrize("stream", [False, True])
def test_the_reasoning_alias_is_read_from_model_extra(
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
) -> None:
    """Gateways that name the field ``reasoning`` reach ``result.reasoning``."""
    if stream:
        response = sse_response(
            [
                'data: {"choices":[{"delta":{"reasoning":"Plan."}}]}',
                'data: {"choices":[{"delta":{"content":"Done"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ]
        )
    else:
        response = httpx2.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Done", "reasoning": "Plan."},
                        "finish_reason": "stop",
                    }
                ]
            },
        )
    install_openai_transport(monkeypatch, lambda request: response)
    result = _chat(_client(), stream=stream)
    assert result.reasoning == "Plan."
    assert result.text == "Done"


def test_a_raising_callback_is_not_wrapped_and_does_not_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return sse_response(
            ['data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}']
        )

    install_openai_transport(monkeypatch, handler)
    backup = DeepSeekClient(
        api_key=KEY,
        base_url="https://backup.example.com/v1",
        model="backup-model",
        timeout_seconds=5.0,
        max_tokens=100,
        temperature=0.0,
    )
    chain = FallbackTextGenerator([("primary", _client()), ("backup", backup)])

    class CallbackFailed(RuntimeError):
        pass

    async def on_text(piece: str) -> None:
        raise CallbackFailed(piece)

    with pytest.raises(CallbackFailed):
        asyncio.run(
            chain.complete_chat(
                [{"role": "user", "content": "Hi"}],
                [],
                stream=True,
                listener=CallbackStreamListener(on_text=on_text),
            )
        )
    assert hosts == ["llm.example.com"]


def _vision() -> DeepSeekVisionClient:
    return DeepSeekVisionClient(
        api_key=KEY,
        base_url="https://vision.example.com/v1",
        model="vision-model",
        timeout_seconds=5.0,
    )


def _analyze() -> Any:
    return asyncio.run(_vision().analyze(b"image", "image/png", system_prompt="s", user_prompt="u"))


def test_vision_maps_connection_and_status_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    install_openai_transport(monkeypatch, refuse)
    with pytest.raises(VisionProviderError) as caught:
        _analyze()
    assert str(caught.value) == "network error: connection refused"

    install_openai_transport(
        monkeypatch, lambda request: httpx2.Response(503, json={"error": {"message": "busy"}})
    )
    with pytest.raises(VisionProviderError) as caught:
        _analyze()
    assert str(caught.value) == "HTTP 503"

    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(
            200, json={"choices": [{"message": {"content": "not json"}}]}
        ),
    )
    with pytest.raises(VisionProviderError) as caught:
        _analyze()
    assert str(caught.value) == "malformed vision response"


# ---------------------------------------------------------------------------
# The native ``openai`` provider kind (OpenAI's own API)
# ---------------------------------------------------------------------------


def _openai_client(**overrides: Any) -> DeepSeekClient:
    options: dict[str, Any] = {
        "api_key": KEY,
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-5.5",
        "timeout_seconds": 5.0,
        "max_tokens": 4_000,
        "chat_max_tokens": 128_000,
        "temperature": 0.2,
        "supports_thinking": False,
        "reasoning_effort": "medium",
        "send_temperature": False,
        "output_cap_field": "max_completion_tokens",
        "brief_reasoning_effort": "none",
    }
    options.update(overrides)
    return DeepSeekClient(**options)


def test_openai_kind_sends_max_completion_tokens_and_no_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        if json.loads(request.content).get("stream"):
            return sse_response(
                ['data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}']
            )
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    client = _openai_client()
    asyncio.run(client.complete_text("System.", "Hi"))
    asyncio.run(client.complete_json("System.", "Hi"))
    asyncio.run(client.complete_brief("System.", "Hi", max_tokens=80))
    _chat(client)
    _chat(client, stream=True)

    text, json_body, brief, chat, streamed = bodies
    for body in bodies:
        assert "temperature" not in body
        assert "max_tokens" not in body
        assert "thinking" not in body
    assert text["max_completion_tokens"] == 4_000
    assert text["reasoning_effort"] == "medium"
    assert json_body["response_format"] == {"type": "json_object"}
    # The brief call asks for the model's lowest documented effort.
    assert brief["max_completion_tokens"] == 80
    assert brief["reasoning_effort"] == "none"
    assert chat["max_completion_tokens"] == 128_000
    assert streamed["max_completion_tokens"] == 128_000
    assert streamed["stream_options"] == {"include_usage": True}


def test_openai_kind_drops_a_rejected_cap_by_its_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "max_completion_tokens" in body:
            return httpx2.Response(
                400,
                json={"error": {"message": "max_completion_tokens is too large for this model"}},
            )
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    client = _openai_client()
    result = _chat(client)
    assert result.text == "OK"
    assert len(bodies) == 2
    assert "max_completion_tokens" not in bodies[1]
    assert client.max_output_tokens == 0


def test_openai_kind_probe_accepts_reasoning_at_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(
            200,
            json={
                "model": "gpt-5.5",
                "choices": [
                    {"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}
                ],
            },
        ),
    )
    result = asyncio.run(_openai_client().probe(max_tokens=16))
    assert result.text == ""
    # Every kind accepts it: a model that only thought still answered.
    assert asyncio.run(_client().probe(max_tokens=16)).text == ""


def test_openai_compatible_payload_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    client = _client(supports_thinking=False)
    _chat(client)
    asyncio.run(client.complete_brief("s", "u", max_tokens=50))
    assert bodies[0] == {
        "model": "deepseek-flash",
        "temperature": 0.0,
        "max_tokens": 8_000,
        "messages": [{"role": "user", "content": "Hi"}],
        "stream": False,
    }
    assert bodies[1] == {
        "model": "deepseek-flash",
        "temperature": 0.0,
        "max_tokens": 50,
        "messages": [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u"},
        ],
        "stream": False,
    }


def test_gemini_provider_state_is_not_sent_to_an_openai_format_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=_completion())

    install_openai_transport(monkeypatch, handler)
    signature = {"google": {"thought_signature": "c2ln"}}
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Hi"},
        {
            "role": "assistant",
            "content": "",
            "extra_content": signature,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                    "extra_content": signature,
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
    ]
    asyncio.run(_openai_client().complete_chat(messages, []))
    assistant = bodies[0]["messages"][1]
    assert "extra_content" not in assistant
    assert assistant["tool_calls"][0] == {
        "id": "c1",
        "type": "function",
        "function": {"name": "search", "arguments": "{}"},
    }
    # The caller's transcript is not mutated.
    assert messages[1]["extra_content"] == signature


def test_openai_native_vision_sends_max_completion_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        )

    install_openai_transport(monkeypatch, handler)
    client = DeepSeekVisionClient(
        api_key=KEY,
        base_url="https://api.openai.com/v1",
        model="gpt-5.5",
        timeout_seconds=5.0,
        openai_native=True,
        reasoning_effort="low",
    )
    asyncio.run(client.analyze(b"png", "image/png", system_prompt="s", user_prompt="u"))
    assert bodies[0]["max_completion_tokens"] == 700
    assert bodies[0]["reasoning_effort"] == "low"
    assert "max_tokens" not in bodies[0]
    assert "thinking" not in bodies[0]


# Mistral's reasoning models send ``content`` as a list of chunks: the answer
# as ``{"type": "text"}`` and the reasoning as ``{"type": "thinking"}``.
MISTRAL_CHUNKS = [
    {"type": "thinking", "thinking": [{"type": "text", "text": "The user wants OK."}]},
    {"type": "text", "text": "OK"},
]


def _mistral_completion(content: Any, *, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "model": "mistral-5-flash",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
    }


def test_mistral_chunk_content_is_the_completion_text(monkeypatch: pytest.MonkeyPatch) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(200, json=_mistral_completion(MISTRAL_CHUNKS)),
    )
    result = asyncio.run(_client().complete_text("System.", "Say OK."))
    assert result.text == "OK"
    assert asyncio.run(_client().probe()).text == "OK"


def test_mistral_thinking_only_at_the_cap_passes_the_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(
            200, json=_mistral_completion(MISTRAL_CHUNKS[:1], finish_reason="length")
        ),
    )
    assert asyncio.run(_client().probe(max_tokens=16)).text == ""


def test_the_probe_sends_the_given_test_message(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=_completion("Hello!"))

    install_openai_transport(monkeypatch, handler)
    asyncio.run(_client().probe(prompt="Good morning!"))
    asyncio.run(_client().probe())
    assert bodies[0]["messages"][-1] == {"role": "user", "content": "Good morning!"}
    assert bodies[1]["messages"][-1] == {
        "role": "user",
        "content": "Hi! Please reply with a short greeting.",
    }
    assert bodies[0]["messages"][0] == {
        "role": "system",
        "content": "You are a helpful assistant.",
    }


def test_mistral_chunk_content_in_chat_is_text_and_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_openai_transport(
        monkeypatch,
        lambda request: httpx2.Response(200, json=_mistral_completion(MISTRAL_CHUNKS)),
    )
    result = _chat(_client())
    assert result.text == "OK"
    assert result.reasoning == "The user wants OK."
    # The stored assistant message is the plain string form every provider
    # takes, and no field Mistral does not define is replayed to it.
    assert result.raw_assistant_message == {"role": "assistant", "content": "OK"}


def test_mistral_chunk_content_streams_as_text_and_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    thinking = json.dumps({"choices": [{"delta": {"content": MISTRAL_CHUNKS[:1]}}]})
    answer = json.dumps(
        {"choices": [{"delta": {"content": MISTRAL_CHUNKS[1:]}, "finish_reason": "stop"}]}
    )
    install_openai_transport(
        monkeypatch,
        lambda request: sse_response([f"data: {thinking}", f"data: {answer}", "data: [DONE]"]),
    )
    texts: list[str] = []
    reasoning: list[str] = []

    async def on_text(piece: str) -> None:
        texts.append(piece)

    async def on_reasoning(piece: str) -> None:
        reasoning.append(piece)

    listener = CallbackStreamListener(on_text=on_text, on_reasoning=on_reasoning)
    result = asyncio.run(
        _client().complete_chat(
            [{"role": "user", "content": "Hi"}], [], stream=True, listener=listener
        )
    )
    assert result.text == "OK"
    assert result.reasoning == "The user wants OK."
    assert texts == ["OK"]
    assert reasoning == ["The user wants OK."]
