"""The native Mistral chat client on the official ``mistralai`` SDK.

Every request goes through ``httpx2.MockTransport`` behind the SDK
(``mistral_client._http_client``); no socket is opened. The tests pin the
request the SDK sends, how thinking chunks become reasoning, the replayed
transcript, and the error classes the account fallback relies on.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from app.infrastructure.ai import mistral_client
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.mistral_client import MistralClient
from app.infrastructure.ai.probe import ProviderProbe
from app.infrastructure.ai.provider_factory import ProviderFactory
from app.infrastructure.config.settings import Settings
from app.module.agent.protocol.chat_generator_protocol import (
    CallbackStreamListener,
    ChatResult,
    ToolCallDelta,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
)

KEY = "mistral-test-secret-0000"
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_code",
            "description": "Run code.",
            "parameters": {"type": "object", "properties": {"code": {"type": "string"}}},
        },
    }
]

_PRODUCTION_HTTP_CLIENT = mistral_client._http_client


def _install(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> list[httpx2.Request]:
    requests: list[httpx2.Request] = []

    def route(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return handler(request)

    def build(**options: Any) -> httpx2.AsyncClient:
        return _PRODUCTION_HTTP_CLIENT(transport=httpx2.MockTransport(route), **options)

    monkeypatch.setattr(mistral_client, "_http_client", build)
    return requests


def _client(**overrides: Any) -> MistralClient:
    options: dict[str, Any] = {
        "api_key": KEY,
        "base_url": "https://api.mistral.ai",
        "model": "mistral-5-flash",
        "timeout_seconds": 5.0,
        "max_tokens": 1_000,
        "chat_max_tokens": 8_000,
        "temperature": 0.2,
        "reasoning_effort": "high",
    }
    options.update(overrides)
    return MistralClient(**options)


def _completion(content: Any, *, finish: str = "stop", **message: Any) -> dict[str, Any]:
    return {
        "id": "cmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "mistral-5-flash",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {"role": "assistant", "content": content, **message},
            }
        ],
        "usage": {
            "prompt_tokens": 9,
            "completion_tokens": 3,
            "total_tokens": 12,
            "prompt_tokens_details": {"cached_tokens": 4},
        },
    }


def _thinking(text: str) -> dict[str, Any]:
    return {"type": "thinking", "thinking": [{"type": "text", "text": text}]}


def _sse(events: list[dict[str, Any]]) -> httpx2.Response:
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream", "x-request-id": "req-stream"},
        content=body.encode("utf-8"),
    )


def _chunk(delta: dict[str, Any], *, finish: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "id": "cmpl-1",
        "model": "mistral-5-flash",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


def _body(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)


def test_reasoning_request_sends_the_effort_without_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _install(
        monkeypatch,
        lambda request: httpx2.Response(
            200, json=_completion([_thinking("t"), {"type": "text", "text": "Hi"}])
        ),
    )

    result = asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], TOOLS))

    assert result.text == "Hi"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://api.mistral.ai/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = _body(request)
    assert body["model"] == "mistral-5-flash"
    assert body["reasoning_effort"] == "high"
    assert "temperature" not in body
    assert "prompt_mode" not in body
    assert body["max_tokens"] == 8_000
    assert body["tools"][0]["function"]["name"] == "run_code"
    assert body["tool_choice"] == "auto"
    assert body["stream"] is False


@pytest.mark.parametrize(
    ("effort", "expected_effort", "temperature"),
    [("", None, 0.2), ("none", "none", 0.2), ("medium", "medium", None)],
)
def test_effort_mapping(
    monkeypatch: pytest.MonkeyPatch,
    effort: str,
    expected_effort: str | None,
    temperature: float | None,
) -> None:
    requests = _install(monkeypatch, lambda request: httpx2.Response(200, json=_completion("OK")))

    asyncio.run(_client(reasoning_effort=effort).complete_text("system", "user"))

    body = _body(requests[0])
    assert body.get("reasoning_effort") == expected_effort
    assert body.get("temperature") == temperature
    # Background text keeps the deployment's extraction budget.
    assert body["max_tokens"] == 1_000
    assert body["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user"},
    ]


def test_json_mode_and_brief_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _install(monkeypatch, lambda request: httpx2.Response(200, json=_completion("{}")))
    client = _client(model="mistral-large-4", brief_reasoning_effort="low")

    asyncio.run(client.complete_json("system", "user"))
    asyncio.run(client.complete_brief("system", "user", max_tokens=64))

    assert _body(requests[0])["response_format"] == {"type": "json_object"}
    brief = _body(requests[1])
    assert brief["reasoning_effort"] == "low"
    assert brief["max_tokens"] == 64


def test_thinking_chunks_become_reasoning_and_replay_as_a_think_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = [
        {**_thinking("First, "), "signature": "sig-1"},
        _thinking("think."),
        {"type": "text", "text": "Answer"},
    ]
    requests = _install(
        monkeypatch,
        lambda request: httpx2.Response(
            200,
            json=_completion(
                content,
                finish="tool_calls",
                tool_calls=[
                    {
                        "id": "call_a",
                        "type": "function",
                        "function": {"name": "run_code", "arguments": {"code": "1"}},
                    }
                ],
            ),
        ),
    )

    result = asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], TOOLS))

    assert result.text == "Answer"
    assert result.reasoning == "First, think."
    assert result.usage["prompt_cache_hit_tokens"] == 4
    assert [(call.call_id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_a", "run_code", {"code": "1"})
    ]
    assert result.extra_content == {"mistral": {"thinking": "First, think.", "signature": "sig-1"}}
    # The stored message keeps plain text; the thinking rides in extra_content.
    assert result.raw_assistant_message["content"] == "Answer"

    # Replaying the turn sends the thinking back as one ThinkChunk before the
    # text, and the tool result with its matching id.
    stored = {
        "role": "assistant",
        "content": "Answer",
        "tool_calls": [
            {
                "id": "call_a",
                "type": "function",
                "function": {"name": "run_code", "arguments": '{"code": "1"}'},
            }
        ],
        "extra_content": result.extra_content,
    }
    transcript = [
        {"role": "user", "content": "Hi"},
        stored,
        {"role": "tool", "tool_call_id": "call_a", "content": "1"},
    ]
    asyncio.run(_client().complete_chat(transcript, TOOLS))
    asyncio.run(_client().complete_chat(transcript, TOOLS))

    first, second = _body(requests[1]), _body(requests[2])
    # Byte-identical replay keeps the prompt cache.
    assert requests[1].content == requests[2].content
    assistant = first["messages"][1]
    assert assistant["content"] == [
        {
            "type": "thinking",
            "thinking": [{"type": "text", "text": "First, think."}],
            "signature": "sig-1",
        },
        {"type": "text", "text": "Answer"},
    ]
    assert assistant["tool_calls"][0]["id"] == "call_a"
    assert "extra_content" not in json.dumps(first)
    assert first["messages"][2]["tool_call_id"] == "call_a"
    assert second == first
    # The caller's transcript is not rewritten.
    assert stored["content"] == "Answer"


def test_another_providers_state_is_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _install(monkeypatch, lambda request: httpx2.Response(200, json=_completion("OK")))
    transcript = [
        {"role": "user", "content": "Hi"},
        {
            "role": "assistant",
            "content": "Earlier",
            "extra_content": {"google": {"thought_signature": "c2ln"}, "zai": {"x": 1}},
        },
        {"role": "user", "content": "Again"},
    ]

    asyncio.run(_client().complete_chat(transcript, []))

    assert _body(requests[0])["messages"][1] == {
        "role": "assistant",
        "content": "Earlier",
        "prefix": False,
    }


def test_stream_reports_thinking_text_and_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    events = [
        _chunk({"role": "assistant", "content": [_thinking("Let me ")]}),
        _chunk(
            {"content": [{**_thinking("see."), "closed": True}, {"type": "text", "text": "Hel"}]}
        ),
        _chunk({"content": "lo"}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "id": "call_s",
                        "index": 0,
                        "function": {"name": "run_code", "arguments": '{"code": "2"}'},
                    }
                ]
            },
            finish="tool_calls",
            usage={"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
        ),
    ]
    requests = _install(monkeypatch, lambda request: _sse(events))
    texts: list[str] = []
    reasoning: list[str] = []
    calls: list[ToolCallDelta] = []

    async def on_text(piece: str) -> None:
        texts.append(piece)

    async def on_reasoning(piece: str) -> None:
        reasoning.append(piece)

    async def on_call(delta: ToolCallDelta) -> None:
        calls.append(delta)

    listener = CallbackStreamListener(
        on_text=on_text, on_reasoning=on_reasoning, on_tool_call_delta=on_call
    )
    result = asyncio.run(
        _client().complete_chat([{"role": "user", "content": "Hi"}], TOOLS, listener=listener)
    )

    assert _body(requests[0])["stream"] is True
    assert requests[0].headers["accept"] == "text/event-stream"
    assert texts == ["Hel", "lo"]
    assert reasoning == ["Let me ", "see."]
    assert calls == [ToolCallDelta(index=0, name="run_code", arguments='{"code": "2"}')]
    assert result.text == "Hello"
    assert result.reasoning == "Let me see."
    assert result.finish_reason == "tool_calls"
    assert result.tool_calls[0].call_id == "call_s"
    assert result.tool_calls[0].arguments == {"code": "2"}
    assert result.usage["completion_tokens"] == 7
    assert result.extra_content == {"mistral": {"thinking": "Let me see."}}


def test_stream_of_reasoning_alone_at_the_cap_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [_chunk({"content": [_thinking("long thought")]}, finish="length")]
    _install(monkeypatch, lambda request: _sse(events))

    with pytest.raises(AiOutputLimitError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True))

    assert caught.value.reasoning_chars == len("long thought")
    assert caught.value.max_tokens == 8_000


def test_reasoning_alone_with_a_normal_stop_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, lambda request: httpx2.Response(200, json=_completion([_thinking("x")])))

    with pytest.raises(AiEmptyResponseError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], []))

    assert caught.value.retryable is True


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(401, False), (404, False), (429, True), (500, True), (503, True)],
)
def test_status_errors_are_sent_once_and_classified(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    retryable: bool,
) -> None:
    requests = _install(
        monkeypatch,
        lambda request: httpx2.Response(
            status,
            json={"object": "error", "message": "nope", "type": "invalid", "code": "3001"},
            headers={"retry-after": "7"},
        ),
    )

    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], []))

    # Retries are off: the backup endpoint takes over instead.
    assert len(requests) == 1
    assert caught.value.status_code == status
    assert caught.value.retryable is retryable
    assert caught.value.provider_error_code == "3001"
    assert caught.value.provider_error_message == "nope"
    assert caught.value.retry_after_seconds == 7.0
    assert not isinstance(caught.value, AiContextWindowError)


def test_a_too_long_prompt_is_a_context_window_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda request: httpx2.Response(
            400,
            json={
                "object": "error",
                "message": "Prompt contains 300000 tokens, too large for model with "
                "262144 maximum context length",
                "type": "invalid_request_error",
            },
        ),
    )

    with pytest.raises(AiContextWindowError):
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True))


def test_transport_failure_and_redirect_are_provider_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    requests = _install(monkeypatch, refuse)
    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_text("s", "u"))
    assert caught.value.retryable is True
    assert caught.value.provider_error_type == "ConnectError"
    assert len(requests) == 1

    redirected = _install(
        monkeypatch,
        lambda request: httpx2.Response(302, headers={"location": "https://elsewhere.example"}),
    )
    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_text("s", "u"))
    assert caught.value.status_code == 302
    assert len(redirected) == 1


def test_a_malformed_body_is_a_retryable_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda request: httpx2.Response(
            200, content=b"{not json", headers={"content-type": "application/json"}
        ),
    )

    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], []))

    assert caught.value.retryable is True
    assert not isinstance(caught.value, AiOutputLimitError)


def test_failure_before_output_switches_to_the_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, lambda request: httpx2.Response(503, json={"message": "busy"}))

    class Backup:
        configured = True
        model_name = "backup"
        max_output_tokens = 0

        async def complete_chat(self, messages: Any, tools: Any, **kwargs: Any) -> ChatResult:
            return ChatResult(text="from backup")

    chain = FallbackTextGenerator([("primary", _client()), ("backup", Backup())])
    result = asyncio.run(
        chain.complete_chat(
            [{"role": "user", "content": "Hi"}], [], listener=CallbackStreamListener()
        )
    )

    assert result.text == "from backup"


def test_the_key_never_reaches_a_log_line(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("MISTRAL_DEBUG", "1")
    mistral_client.clear_sdk_environment()
    _install(monkeypatch, lambda request: httpx2.Response(401, json={"message": f"bad {KEY}"}))

    with pytest.raises(AiProviderError):
        asyncio.run(_client().complete_text("s", "u"))

    assert "MISTRAL_DEBUG" not in __import__("os").environ
    assert "Authorization" not in caplog.text
    assert f"Bearer {KEY}" not in caplog.text


def test_probe_passes_on_thinking_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _install(
        monkeypatch,
        lambda request: httpx2.Response(
            200, json=_completion([_thinking("only thinking")], finish="length")
        ),
    )
    factory = ProviderFactory(Settings())
    config = ProviderConfig(
        capability="chat",
        label="Mistral",
        dimension=None,
        provider="mistral",
        model="mistral-5-flash",
        base_url="https://api.mistral.ai",
        api_key=KEY,
        source="database",
        enabled=True,
    )

    outcome = asyncio.run(
        ProviderProbe(factory).probe(
            config, model="mistral-5-flash", reasoning_effort="high", prompt="Say hi"
        )
    )

    assert outcome.ok is True
    body = _body(requests[0])
    assert body["max_tokens"] == 1024
    assert body["reasoning_effort"] == "high"
    assert body["messages"][1] == {"role": "user", "content": "Say hi"}


def test_factory_builds_the_mistral_client() -> None:
    factory = ProviderFactory(Settings())
    config = ProviderConfig(
        capability="chat",
        label="Mistral",
        dimension=None,
        provider="mistral",
        model="mistral-large-4",
        base_url=None,
        api_key=KEY,
        source="database",
        enabled=True,
        reasoning_effort="medium",
        max_output_tokens=4096,
    )

    client = factory.build_text_generator(config)

    assert isinstance(client, MistralClient)
    assert client.base_url == "https://api.mistral.ai"
    assert client.reasoning_effort == "medium"
    assert client.max_output_tokens == 4096
    assert client.brief_reasoning_effort == "low"


def test_a_v1_base_url_from_a_compatible_row_resolves_to_the_same_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _install(monkeypatch, lambda request: httpx2.Response(200, json=_completion("OK")))

    asyncio.run(_client(base_url="https://api.mistral.ai/v1/").complete_text("s", "u"))

    assert str(requests[0].url) == "https://api.mistral.ai/v1/chat/completions"
