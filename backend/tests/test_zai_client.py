"""The native Z.ai GLM chat client on the official ``zai-sdk``.

Every request goes through ``httpx.MockTransport`` behind the SDK
(``zai_client._http_client``); no socket is opened. The tests pin the
``thinking`` / ``reasoning_effort`` mapping, how ``reasoning_content`` becomes
reasoning and is replayed, and the error classes the account fallback relies on.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.infrastructure.ai import zai_client
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.probe import ProviderProbe
from app.infrastructure.ai.provider_factory import ProviderFactory
from app.infrastructure.ai.zai_client import ZaiClient
from app.infrastructure.config.settings import Settings
from app.module.agent.protocol.chat_generator_protocol import (
    CallbackStreamListener,
    ChatResult,
    ToolCallDelta,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiOutputLimitError,
    AiProviderError,
)

KEY = "zai-test-secret-0000"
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

_PRODUCTION_HTTP_CLIENT = zai_client._http_client


def _install(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def route(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def build(**options: Any) -> httpx.Client:
        return _PRODUCTION_HTTP_CLIENT(transport=httpx.MockTransport(route), **options)

    monkeypatch.setattr(zai_client, "_http_client", build)
    return requests


def _client(**overrides: Any) -> ZaiClient:
    options: dict[str, Any] = {
        "api_key": KEY,
        "base_url": "https://api.z.ai/api/paas/v4",
        "model": "glm-5.3-flash",
        "timeout_seconds": 5.0,
        "max_tokens": 1_000,
        "chat_max_tokens": 8_000,
        "temperature": 0.2,
        "reasoning_effort": "high",
    }
    options.update(overrides)
    return ZaiClient(**options)


def _completion(content: str | None, *, finish: str = "stop", **message: Any) -> dict[str, Any]:
    return {
        "id": "cmpl-1",
        "request_id": "req-1",
        "created": 1,
        "model": "glm-5.3-flash",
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


def _sse(events: list[dict[str, Any]]) -> httpx.Response:
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream", "x-request-id": "req-stream"},
        content=body.encode("utf-8"),
    )


def _chunk(delta: dict[str, Any], *, finish: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "id": "cmpl-1",
        "model": "glm-5.3-flash",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


def _body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)


@pytest.mark.parametrize(
    ("effort", "thinking", "reasoning_effort", "temperature"),
    [
        ("", None, None, None),
        ("none", {"type": "disabled"}, None, 0.2),
        ("disabled", {"type": "disabled"}, None, 0.2),
        ("enabled", {"type": "enabled"}, None, None),
        ("max", {"type": "enabled"}, "max", None),
    ],
)
def test_effort_maps_onto_thinking(
    monkeypatch: pytest.MonkeyPatch,
    effort: str,
    thinking: dict[str, str] | None,
    reasoning_effort: str | None,
    temperature: float | None,
) -> None:
    requests = _install(monkeypatch, lambda request: httpx.Response(200, json=_completion("OK")))

    asyncio.run(_client(reasoning_effort=effort).complete_text("system", "user"))

    body = _body(requests[0])
    assert body.get("thinking") == thinking
    assert body.get("reasoning_effort") == reasoning_effort
    assert body.get("temperature") == temperature
    assert body["max_tokens"] == 1_000


def test_chat_request_and_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _install(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json=_completion(
                "",
                finish="tool_calls",
                reasoning_content="I should run code.",
                tool_calls=[
                    {
                        "id": "call_z",
                        "type": "function",
                        "function": {"name": "run_code", "arguments": '{"code": "1"}'},
                    }
                ],
            ),
        ),
    )

    result = asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], TOOLS))

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://api.z.ai/api/paas/v4/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = _body(request)
    assert body["model"] == "glm-5.3-flash"
    assert body["max_tokens"] == 8_000
    assert body["tools"] == TOOLS
    assert body["tool_choice"] == "auto"
    assert "temperature" not in body
    assert result.reasoning == "I should run code."
    assert result.finish_reason == "tool_calls"
    assert [(call.call_id, call.arguments) for call in result.tool_calls] == [
        ("call_z", {"code": "1"})
    ]
    assert result.usage["prompt_cache_hit_tokens"] == 4
    assert result.extra_content == {"zai": {"reasoning_content": "I should run code."}}
    assert "reasoning_content" not in result.raw_assistant_message


def test_reasoning_is_replayed_and_the_transcript_is_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _install(monkeypatch, lambda request: httpx.Response(200, json=_completion("OK")))
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    transcript = [
        {"role": "user", "content": [{"type": "text", "text": "Look"}, image]},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_z",
                    "type": "function",
                    "function": {"name": "run_code", "arguments": "{}"},
                }
            ],
            "extra_content": {"zai": {"reasoning_content": "thought"}, "mistral": {"x": 1}},
        },
        {"role": "tool", "tool_call_id": "call_z", "content": "done"},
    ]
    snapshot = json.dumps(transcript, sort_keys=True)

    asyncio.run(_client().complete_chat(transcript, TOOLS))
    asyncio.run(_client().complete_chat(transcript, TOOLS))

    assert requests[0].content == requests[1].content
    messages = _body(requests[0])["messages"]
    assert messages[1]["reasoning_content"] == "thought"
    assert "extra_content" not in messages[1]
    assert messages[2] == {"role": "tool", "tool_call_id": "call_z", "content": "done"}
    # The SDK edits image parts of the dicts it gets; it gets a copy.
    assert json.dumps(transcript, sort_keys=True) == snapshot


def test_stream_reports_reasoning_text_and_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    events = [
        _chunk({"role": "assistant", "reasoning_content": "Hmm, "}),
        _chunk({"reasoning_content": "yes."}),
        _chunk({"content": "Hel"}),
        _chunk({"content": "lo"}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "id": "call_s",
                        "index": 0,
                        "type": "function",
                        "function": {"name": "run_code", "arguments": '{"code"'},
                    }
                ]
            }
        ),
        _chunk(
            {"tool_calls": [{"index": 0, "function": {"arguments": ': "2"}'}}]},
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
    assert texts == ["Hel", "lo"]
    assert reasoning == ["Hmm, ", "yes."]
    assert calls == [
        ToolCallDelta(index=0, name="run_code", arguments='{"code"'),
        ToolCallDelta(index=0, name=None, arguments=': "2"}'),
    ]
    assert result.text == "Hello"
    assert result.reasoning == "Hmm, yes."
    assert result.tool_calls[0].arguments == {"code": "2"}
    assert result.usage["completion_tokens"] == 7
    assert result.extra_content == {"zai": {"reasoning_content": "Hmm, yes."}}


def test_stream_of_reasoning_alone_at_the_cap_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(
        monkeypatch,
        lambda request: _sse([_chunk({"reasoning_content": "long"}, finish="length")]),
    )

    with pytest.raises(AiOutputLimitError):
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True))


def test_a_stream_error_event_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda request: _sse([{"error": {"code": "1234", "message": "network error"}}]),
    )

    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True))

    assert caught.value.provider_error_code == "1234"


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(400, False), (401, False), (429, True), (500, True), (503, True)],
)
def test_status_errors_are_sent_once_and_classified(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    retryable: bool,
) -> None:
    requests = _install(
        monkeypatch,
        lambda request: httpx.Response(status, json={"error": {"code": "1302", "message": "no"}}),
    )

    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True))

    # ``max_retries=0``: the backup endpoint takes over instead.
    assert len(requests) == 1
    assert caught.value.status_code == status
    assert caught.value.retryable is retryable
    assert caught.value.provider_error_code == "1302"


def test_the_context_window_error_code(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        lambda request: httpx.Response(
            400, json={"error": {"code": "1261", "message": "Prompt exceeds max length"}}
        ),
    )

    with pytest.raises(AiContextWindowError):
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], []))


def test_transport_failure_and_redirect_are_provider_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    requests = _install(monkeypatch, refuse)
    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_text("s", "u"))
    assert caught.value.retryable is True
    assert caught.value.provider_error_type == "ConnectError"
    assert len(requests) == 1

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    _install(monkeypatch, slow)
    with pytest.raises(AiProviderError) as caught:
        asyncio.run(_client().complete_chat([{"role": "user", "content": "Hi"}], [], stream=True))
    assert caught.value.retryable is True

    redirected = _install(
        monkeypatch,
        lambda request: httpx.Response(302, headers={"location": "https://elsewhere.example"}),
    )
    with pytest.raises(AiProviderError):
        asyncio.run(_client().complete_text("s", "u"))
    assert len(redirected) == 1


def test_failure_before_output_switches_to_the_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, lambda request: httpx.Response(503, json={"error": {"message": "busy"}}))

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
    _install(monkeypatch, lambda request: httpx.Response(401, json={"error": {"message": "bad"}}))

    with pytest.raises(AiProviderError):
        asyncio.run(_client().complete_text("s", "u"))

    assert KEY not in caplog.text


def test_probe_passes_on_reasoning_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _install(
        monkeypatch,
        lambda request: httpx.Response(
            200, json=_completion("", reasoning_content="thinking only")
        ),
    )
    factory = ProviderFactory(Settings())
    config = ProviderConfig(
        capability="chat",
        label="GLM",
        provider="zai",
        model="glm-5.3-flash",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        api_key=KEY,
        dimension=None,
        source="database",
        enabled=True,
    )

    outcome = asyncio.run(
        ProviderProbe(factory).probe(config, model="glm-5.3-flash", reasoning_effort="low")
    )

    assert outcome.ok is True
    request = requests[0]
    assert str(request.url) == "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    body = _body(request)
    assert body["max_tokens"] == 1024
    assert body["thinking"] == {"type": "enabled"}
    assert body["reasoning_effort"] == "low"
    assert body["messages"][1]["content"] == "Hi! Please reply with a short greeting."


def test_factory_builds_the_zai_client() -> None:
    factory = ProviderFactory(Settings())
    config = ProviderConfig(
        capability="chat",
        label="GLM",
        provider="zai",
        model="glm-4.7",
        base_url=None,
        api_key=KEY,
        dimension=None,
        source="database",
        enabled=True,
        reasoning_effort="enabled",
    )

    client = factory.build_text_generator(config)

    assert isinstance(client, ZaiClient)
    assert client.base_url == "https://api.z.ai/api/paas/v4"
    assert client.reasoning_effort == "enabled"
    assert client.brief_reasoning_effort == "disabled"
