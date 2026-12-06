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
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest

from app.infrastructure.ai.deepseek_client import DeepSeekClient
from app.infrastructure.embedding.http_embedder import OpenAICompatibleEmbedder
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
