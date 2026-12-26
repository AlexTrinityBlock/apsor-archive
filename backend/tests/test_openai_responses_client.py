"""The ``openai-responses`` chat client on the official ``openai`` SDK.

Every request goes through ``httpx2.MockTransport`` behind the SDK; no socket is
opened. These tests pin the Responses API request (stateless, the whole
conversation as ``input`` items, effort without temperature, function tools),
the parsing of output items and stream events, the replay of encrypted
reasoning, and the errors the account's backup endpoint depends on.
"""

import asyncio
import json
from typing import Any

import httpx2
import pytest

from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.openai_responses_client import (
    EXTRA_CONTENT_KEY,
    OpenAIResponsesClient,
    responses_input,
)
from app.infrastructure.ai.probe import ProviderProbe
from app.infrastructure.ai.provider_factory import ProviderFactory
from app.infrastructure.config.settings import Settings
from app.module.agent.protocol.chat_generator_protocol import (
    CallbackStreamListener,
    ToolCallDelta,
)
from app.module.knowledge.domain.effort_preset_domain import effort_preset_for, lowest_effort
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
)
from tests.openai_transport import install_openai_transport, sse_response

KEY = "sk-responses-secret-0000"
BASE_URL = "https://llm.example.com/v1"

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_code",
            "description": "Run Python.",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string"}},
                "required": ["code"],
            },
        },
    }
]


def _client(
    *,
    effort: str | None = "medium",
    base_url: str = BASE_URL,
    chat_max_tokens: int | None = 8_000,
    model: str = "gpt-oss-120b",
) -> OpenAIResponsesClient:
    return OpenAIResponsesClient(
        api_key=KEY,
        base_url=base_url,
        model=model,
        timeout_seconds=5.0,
        max_tokens=1_800,
        chat_max_tokens=chat_max_tokens,
        temperature=0.2,
        reasoning_effort=effort,
    )


def _message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _reasoning(summary: str = "Thinking it over.", encrypted: str | None = "enc-1") -> dict:
    item: dict[str, Any] = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": summary}],
    }
    if encrypted is not None:
        item["encrypted_content"] = encrypted
    return item


def _response(
    output: list[dict[str, Any]],
    *,
    status: str = "completed",
    incomplete: str | None = None,
) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-oss-120b",
        "status": status,
        "incomplete_details": {"reason": incomplete} if incomplete else None,
        "output": output,
        "usage": {
            "input_tokens": 12,
            "input_tokens_details": {"cached_tokens": 4},
            "output_tokens": 6,
            "output_tokens_details": {"reasoning_tokens": 2},
            "total_tokens": 18,
        },
    }


def _capture(
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any] | httpx2.Response,
) -> list[httpx2.Request]:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if isinstance(body, httpx2.Response):
            return body
        return httpx2.Response(200, json=body)

    install_openai_transport(monkeypatch, handler)
    return requests


def _sent(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)


def _chat(
    client: OpenAIResponsesClient,
    messages: list[dict[str, Any]] | None = None,
    *,
    tools: list[dict[str, Any]] | None = None,
    stream: bool = False,
    listener: Any = None,
) -> Any:
    return asyncio.run(
        client.complete_chat(
            messages or [{"role": "user", "content": "Hi"}],
            tools or [],
            stream=stream,
            listener=listener,
        )
    )


# ----------------------------------------------------------------------
# Request building
# ----------------------------------------------------------------------


def test_chat_request_is_stateless_with_effort_and_no_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _capture(monkeypatch, _response([_message("Hello")]))

    result = _chat(
        _client(),
        [
            {"role": "system", "content": "You are the archive."},
            {"role": "user", "content": "Hi"},
        ],
        tools=TOOLS,
    )

    assert result.text == "Hello"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == f"{BASE_URL}/responses"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert not any(
        name.lower().startswith("x-stainless-") and name.lower() != "x-stainless-raw-response"
        for name in request.headers
    )
    body = _sent(request)
    assert body["store"] is False
    assert "previous_response_id" not in body
    assert "conversation" not in body
    assert body["stream"] is False
    assert body["model"] == "gpt-oss-120b"
    assert body["input"] == [
        {"role": "system", "content": "You are the archive."},
        {"role": "user", "content": "Hi"},
    ]
    assert body["reasoning"] == {"effort": "medium", "summary": "auto"}
    assert "temperature" not in body
    assert body["include"] == ["reasoning.encrypted_content"]
    assert body["max_output_tokens"] == 8_000
    assert body["tools"] == [
        {
            "type": "function",
            "name": "run_code",
            "parameters": TOOLS[0]["function"]["parameters"],
            "strict": False,
            "description": "Run Python.",
        }
    ]
    assert body["tool_choice"] == "auto"


def test_without_an_effort_the_temperature_is_sent_and_reasoning_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _capture(monkeypatch, _response([_message("Hello")]))

    _chat(_client(effort=None, chat_max_tokens=None))

    body = _sent(requests[0])
    assert body["temperature"] == 0.2
    assert "reasoning" not in body
    # An unknown model without an endpoint cap gets the server's own limit.
    assert "max_output_tokens" not in body


def test_tool_call_round_trip_keeps_call_ids_and_replays_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _capture(monkeypatch, _response([_message("Done")]))
    replay = _reasoning(encrypted="enc-abc")
    messages = [
        {"role": "system", "content": "System"},
        {"role": "user", "content": "Compute"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_7",
                    "type": "function",
                    "function": {"name": "run_code", "arguments": '{"code":"1+1"}'},
                }
            ],
            "extra_content": {EXTRA_CONTENT_KEY: {"origin": BASE_URL, "reasoning": [replay]}},
        },
        {"role": "tool", "tool_call_id": "call_7", "content": "2"},
    ]

    _chat(_client(), messages, tools=TOOLS)

    assert _sent(requests[0])["input"] == [
        {"role": "system", "content": "System"},
        {"role": "user", "content": "Compute"},
        replay,
        {
            "type": "function_call",
            "call_id": "call_7",
            "name": "run_code",
            "arguments": '{"code":"1+1"}',
        },
        {"type": "function_call_output", "call_id": "call_7", "output": "2"},
    ]


def test_reasoning_from_another_origin_or_provider_is_never_sent() -> None:
    messages = [
        {
            "role": "assistant",
            "content": "Earlier",
            "extra_content": {
                EXTRA_CONTENT_KEY: {
                    "origin": "https://other.example.com/v1",
                    "reasoning": [_reasoning()],
                },
                "google": {"thought_signature": "c2ln"},
            },
            "reasoning_content": "DeepSeek reasoning",
        }
    ]

    assert responses_input(messages, origin=BASE_URL) == [
        {"role": "assistant", "content": "Earlier"}
    ]


def test_images_become_input_images_and_tool_images_follow_the_results() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "Look"}, image]},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": [{"type": "text", "text": "ok"}, image],
        },
    ]

    items = responses_input(messages, origin=BASE_URL)

    assert items[0] == {
        "role": "user",
        "content": [
            {"type": "input_text", "text": "Look"},
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "detail": "auto"},
        ],
    }
    assert items[2] == {"type": "function_call_output", "call_id": "call_1", "output": "ok"}
    follow_up = items[3]
    assert follow_up["role"] == "user"
    assert follow_up["content"][-1]["type"] == "input_image"


def test_the_input_of_a_longer_conversation_extends_the_earlier_one() -> None:
    """Append-only context: a later turn only appends input items."""
    first = [{"role": "system", "content": "S"}, {"role": "user", "content": "One"}]
    later = [
        *first,
        {"role": "assistant", "content": "Reply"},
        {"role": "user", "content": "Two"},
    ]

    earlier_items = responses_input(first, origin=BASE_URL)
    later_items = responses_input(later, origin=BASE_URL)

    assert later_items[: len(earlier_items)] == earlier_items


def test_json_mode_asks_for_a_json_object(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _capture(monkeypatch, _response([_message('{"ok": true}')]))

    completion = asyncio.run(_client(effort=None).complete_json("Return json.", "Go"))

    assert completion.text == '{"ok": true}'
    body = _sent(requests[0])
    assert body["text"] == {"format": {"type": "json_object"}}
    assert body["max_output_tokens"] == 1_800
    # Single-shot calls never replay reasoning, so they do not ask for it.
    assert "include" not in body


# ----------------------------------------------------------------------
# Response parsing
# ----------------------------------------------------------------------


def test_output_items_become_text_tool_calls_reasoning_and_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capture(
        monkeypatch,
        _response(
            [
                _reasoning(summary="Plan the call."),
                _message("Running it."),
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_9",
                    "name": "run_code",
                    "arguments": '{"code":"2*3"}',
                    "status": "completed",
                },
            ]
        ),
    )

    result = _chat(_client(), tools=TOOLS)

    assert result.text == "Running it."
    assert result.finish_reason == "tool_calls"
    assert [(call.call_id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_9", "run_code", {"code": "2*3"})
    ]
    assert result.reasoning == "Plan the call."
    assert result.extra_content == {
        EXTRA_CONTENT_KEY: {
            "origin": BASE_URL,
            "reasoning": [
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "Plan the call."}],
                    "encrypted_content": "enc-1",
                    "id": "rs_1",
                }
            ],
        }
    }
    assert result.usage == {
        "prompt_tokens": 12,
        "completion_tokens": 6,
        "total_tokens": 18,
        "prompt_cache_hit_tokens": 4,
        "cached_tokens": 4,
        "reasoning_tokens": 2,
    }
    assert result.model == "gpt-oss-120b"


def test_reasoning_without_encrypted_content_is_shown_but_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_reasoning = {
        "type": "reasoning",
        "id": "rs_2",
        "summary": [],
        "content": [{"type": "reasoning_text", "text": "raw chain"}],
    }
    _capture(monkeypatch, _response([raw_reasoning, _message("Hi")]))

    result = _chat(_client())

    assert result.reasoning == "raw chain"
    assert result.extra_content is None


def test_incomplete_at_the_cap_without_output_is_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capture(
        monkeypatch,
        _response([_reasoning()], status="incomplete", incomplete="max_output_tokens"),
    )

    with pytest.raises(AiOutputLimitError) as caught:
        _chat(_client())

    assert caught.value.max_tokens == 8_000


def test_incomplete_with_text_is_a_length_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(
        monkeypatch,
        _response([_message("Partial")], status="incomplete", incomplete="max_output_tokens"),
    )

    result = _chat(_client())

    assert result.text == "Partial"
    assert result.finish_reason == "length"


def test_an_empty_completed_response_is_an_empty_response_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capture(monkeypatch, _response([]))

    with pytest.raises(AiEmptyResponseError):
        _chat(_client())


def test_a_failed_response_and_a_malformed_body_are_provider_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = _response([], status="failed")
    failed["error"] = {"code": "server_error", "message": "boom"}
    _capture(monkeypatch, failed)
    with pytest.raises(AiProviderError, match="server_error"):
        _chat(_client())

    _capture(monkeypatch, httpx2.Response(200, json={"id": "resp_1"}))
    with pytest.raises(AiProviderError, match="malformed"):
        _chat(_client())


def test_non_2xx_is_one_request_and_a_context_window_400_keeps_its_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _capture(
        monkeypatch, httpx2.Response(503, json={"error": {"message": "overloaded"}})
    )
    with pytest.raises(AiProviderError) as caught:
        _chat(_client())
    assert caught.value.status_code == 503
    assert caught.value.retryable is True
    assert len(requests) == 1

    _capture(
        monkeypatch,
        httpx2.Response(
            400,
            json={"error": {"code": "context_length_exceeded", "message": "too long"}},
        ),
    )
    with pytest.raises(AiContextWindowError):
        _chat(_client())


def test_a_rejected_include_is_resent_once_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if "include" in _sent(request):
            return httpx2.Response(
                400, json={"error": {"message": "Unsupported parameter: include"}}
            )
        return httpx2.Response(200, json=_response([_message("Hi")]))

    install_openai_transport(monkeypatch, handler)
    client = _client(base_url="https://include-less.example.com/v1")

    assert _chat(client).text == "Hi"
    assert len(requests) == 2
    # The rejection is remembered for this endpoint and model.
    _chat(client)
    assert len(requests) == 3
    assert "include" not in _sent(requests[2])


# ----------------------------------------------------------------------
# Streaming
# ----------------------------------------------------------------------


def _events(*events: dict[str, Any]) -> httpx2.Response:
    return sse_response([f"data: {json.dumps(event)}" for event in events])


def test_stream_events_reach_the_listener_and_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call_item = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_3",
        "name": "run_code",
        "arguments": "",
    }
    final_call = {**call_item, "arguments": '{"code":"x"}', "status": "completed"}
    final = _response([_reasoning(summary="Think."), _message("Hi"), final_call])
    requests = _capture(
        monkeypatch,
        _events(
            {
                "type": "response.created",
                "sequence_number": 0,
                "response": {**final, "status": "in_progress", "output": []},
            },
            {
                "type": "response.reasoning_summary_text.delta",
                "sequence_number": 1,
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "delta": "Think.",
            },
            {
                "type": "response.output_text.delta",
                "sequence_number": 2,
                "item_id": "msg_1",
                "output_index": 1,
                "content_index": 0,
                "delta": "H",
                "logprobs": [],
            },
            {
                "type": "response.output_text.delta",
                "sequence_number": 3,
                "item_id": "msg_1",
                "output_index": 1,
                "content_index": 0,
                "delta": "i",
                "logprobs": [],
            },
            {
                "type": "response.output_item.added",
                "sequence_number": 4,
                "output_index": 2,
                "item": call_item,
            },
            {
                "type": "response.function_call_arguments.delta",
                "sequence_number": 5,
                "item_id": "fc_1",
                "output_index": 2,
                "delta": '{"code":',
            },
            {
                "type": "response.function_call_arguments.delta",
                "sequence_number": 6,
                "item_id": "fc_1",
                "output_index": 2,
                "delta": '"x"}',
            },
            {"type": "response.completed", "sequence_number": 7, "response": final},
        ),
    )
    texts: list[str] = []
    reasoning: list[str] = []
    deltas: list[ToolCallDelta] = []

    async def on_text(piece: str) -> None:
        texts.append(piece)

    async def on_reasoning(piece: str) -> None:
        reasoning.append(piece)

    async def on_delta(delta: ToolCallDelta) -> None:
        deltas.append(delta)

    listener = CallbackStreamListener(
        on_text=on_text, on_reasoning=on_reasoning, on_tool_call_delta=on_delta
    )
    result = _chat(_client(), tools=TOOLS, listener=listener)

    assert _sent(requests[0])["stream"] is True
    assert texts == ["H", "i"]
    assert reasoning == ["Think."]
    assert deltas == [
        ToolCallDelta(index=0, name="run_code", arguments=""),
        ToolCallDelta(index=0, name=None, arguments='{"code":'),
        ToolCallDelta(index=0, name=None, arguments='"x"}'),
    ]
    assert result.text == "Hi"
    assert [(call.call_id, call.arguments) for call in result.tool_calls] == [
        ("call_3", {"code": "x"})
    ]
    assert result.reasoning == "Think."
    assert result.extra_content is not None
    assert result.usage["prompt_tokens"] == 12


def test_a_stream_without_output_in_its_terminal_event_uses_the_streamed_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capture(
        monkeypatch,
        _events(
            {
                "type": "response.output_text.delta",
                "sequence_number": 1,
                "item_id": "m",
                "output_index": 0,
                "content_index": 0,
                "delta": "Hello",
                "logprobs": [],
            },
            {
                "type": "response.output_item.done",
                "sequence_number": 2,
                "output_index": 0,
                "item": _message("Hello"),
            },
            {
                "type": "response.completed",
                "sequence_number": 3,
                "response": {**_response([]), "output": []},
            },
        ),
    )

    result = _chat(_client(), stream=True)

    assert result.text == "Hello"
    assert result.finish_reason == "stop"


def test_stream_failures_are_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = _response([], status="failed")
    failed["error"] = {"code": "server_error", "message": "boom"}
    _capture(
        monkeypatch, _events({"type": "response.failed", "sequence_number": 1, "response": failed})
    )
    with pytest.raises(AiProviderError, match="server_error"):
        _chat(_client(), stream=True)

    _capture(
        monkeypatch,
        _events(
            {
                "type": "error",
                "sequence_number": 1,
                "code": "rate_limit_exceeded",
                "message": "slow down",
            }
        ),
    )
    with pytest.raises(AiProviderError, match="rate_limit_exceeded"):
        _chat(_client(), stream=True)

    _capture(monkeypatch, sse_response(["data: {not json"]))
    with pytest.raises(AiProviderError, match="malformed stream"):
        _chat(_client(), stream=True)


def test_a_stream_closed_before_a_terminal_event_is_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capture(
        monkeypatch,
        _events(
            {
                "type": "response.output_item.added",
                "sequence_number": 1,
                "output_index": 0,
                "item": {
                    "type": "function_call",
                    "id": "fc",
                    "call_id": "c",
                    "name": "run_code",
                    "arguments": "",
                },
            },
            {
                "type": "response.function_call_arguments.delta",
                "sequence_number": 2,
                "item_id": "fc",
                "output_index": 0,
                "delta": '{"code":',
            },
        ),
    )

    with pytest.raises(AiProviderError, match="truncated stream") as caught:
        _chat(_client(), stream=True)

    assert caught.value.retryable is True


def test_stream_incomplete_at_the_cap_is_the_output_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    final = _response([_reasoning()], status="incomplete", incomplete="max_output_tokens")
    _capture(
        monkeypatch,
        _events({"type": "response.incomplete", "sequence_number": 1, "response": final}),
    )

    with pytest.raises(AiOutputLimitError):
        _chat(_client(), stream=True)


def test_a_failing_primary_switches_to_the_backup_before_any_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        if request.url.host == "primary.example.com":
            return httpx2.Response(502, json={"error": {"message": "bad gateway"}})
        return _events(
            {
                "type": "response.completed",
                "sequence_number": 1,
                "response": _response([_message("From backup")]),
            }
        )

    install_openai_transport(monkeypatch, handler)
    chain = FallbackTextGenerator(
        [
            ("primary", _client(base_url="https://primary.example.com/v1")),
            ("backup", _client(base_url="https://backup.example.com/v1")),
        ]
    )

    result = asyncio.run(
        chain.complete_chat(
            [{"role": "user", "content": "Hi"}], [], stream=True, listener=CallbackStreamListener()
        )
    )

    assert result.text == "From backup"
    assert hosts == ["primary.example.com", "backup.example.com"]


# ----------------------------------------------------------------------
# Probe and wiring
# ----------------------------------------------------------------------


def test_probe_sends_the_shared_prompt_and_passes_a_thinking_only_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _capture(
        monkeypatch,
        _response([_reasoning()], status="incomplete", incomplete="max_output_tokens"),
    )

    completion = asyncio.run(
        _client().probe(model="gpt-oss-120b", reasoning_effort="low", prompt="Say hello")
    )

    assert completion.text == ""
    body = _sent(requests[0])
    assert body["input"][1] == {"role": "user", "content": "Say hello"}
    assert body["max_output_tokens"] == 1024
    assert body["reasoning"] == {"effort": "low"}
    assert body["store"] is False


def _config(**overrides: Any) -> ProviderConfig:
    values: dict[str, Any] = {
        "capability": "chat",
        "provider": "openai-responses",
        "model": "gpt-5.5",
        "base_url": "https://responses.example.com/v1",
        "api_key": KEY,
        "reasoning_effort": "high",
        "enabled": True,
        "label": "Responses gateway",
        "dimension": None,
        "source": "database",
    }
    values.update(overrides)
    return ProviderConfig(**values)


def test_the_factory_builds_the_responses_client() -> None:
    factory = ProviderFactory(Settings(_env_file=None))

    client = factory.build_text_generator(_config())

    assert isinstance(client, OpenAIResponsesClient)
    assert client.base_url == "https://responses.example.com/v1"
    assert client.reasoning_effort == "high"
    # GPT-5.5's lowest documented effort is the brief call's effort.
    assert client.brief_reasoning_effort == "none"


def test_the_provider_probe_runs_through_the_responses_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = _capture(monkeypatch, _response([_message("Hello!")]))

    outcome = asyncio.run(
        ProviderProbe(ProviderFactory(Settings(_env_file=None))).probe(
            _config(), model="gpt-5.5", reasoning_effort="high"
        )
    )

    assert outcome.ok is True
    assert str(requests[0].url) == "https://responses.example.com/v1/responses"


def test_openai_effort_presets_cover_the_responses_kind() -> None:
    preset = effort_preset_for("openai-responses", "gpt-5.5")
    assert preset is not None
    assert "xhigh" in preset.efforts
    assert lowest_effort("openai-responses", "o3") == "low"
    # A model no preset knows keeps free-text effort.
    assert effort_preset_for("openai-responses", "glm-5.3-flash") is None
    # DeepSeek's thinking switch is a Chat Completions preset only.
    assert effort_preset_for("openai-responses", "deepseek-flash") is None


def test_an_unrelated_400_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _capture(
        monkeypatch,
        httpx2.Response(400, json={"error": {"message": "Input must include a user message."}}),
    )

    with pytest.raises(AiProviderError) as caught:
        _chat(_client(base_url="https://strict.example.com/v1"))

    assert caught.value.status_code == 400
    assert len(requests) == 1
