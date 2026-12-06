"""Offline tests for measuring the active context before compaction.

The measure is the provider-reported baseline of the newest completed call plus
only the content appended since, counted with the endpoint's official counter
(the Anthropic token counting endpoint through the SDK, or DeepSeek's published
tokenizer through ``tokenizers``), and the character estimate wherever there is
no counter or the counter fails. Nothing here opens a socket or downloads a
file: Anthropic runs over ``httpx2.MockTransport`` and the DeepSeek tokenizer is
a tiny ``tokenizer.json`` built in the test.
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from tokenizers import Tokenizer, models, pre_tokenizers

from app.infrastructure.ai import anthropic_client
from app.infrastructure.ai.anthropic_client import AnthropicClient
from app.infrastructure.ai.deepseek_client import DeepSeekClient
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.token_counting import (
    DEEPSEEK_ASSISTANT,
    DEEPSEEK_BOS,
    DEEPSEEK_EOS,
    DEEPSEEK_SYSTEM,
    DEEPSEEK_USER,
)
from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_SYSTEM,
    KIND_TOOL_RESULT,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import (
    estimate_messages_tokens,
    estimate_provider_context_tokens,
)
from app.module.agent.domain.context_count_domain import (
    context_count_plan,
    reported_input_tokens,
)
from app.module.agent.service.context_token_meter import (
    SOURCE_BASELINE_ESTIMATE,
    SOURCE_BASELINE_OFFICIAL,
    SOURCE_ESTIMATE,
    SOURCE_OFFICIAL,
    ContextMeasure,
    ContextTokenMeter,
)
from tests.anthropic_transport import install_anthropic_transport

RATIO = 3.0


def _system() -> TranscriptEntry:
    return TranscriptEntry(
        id=1,
        kind=KIND_SYSTEM,
        messages=({"role": "system", "content": "You are the archive librarian."},),
        data={
            "sections": [
                {
                    "name": "identity",
                    "title": "Identity",
                    "content": "You are the archive librarian.",
                }
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "search_knowledge",
                        "description": "Search the archive.",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ]
        },
    )


def _user(entry_id: int, text: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id, kind=KIND_USER, messages=({"role": "user", "content": text},)
    )


def _assistant(
    entry_id: int,
    text: str,
    *,
    usage: dict[str, int] | None = None,
    tool_call: bool = False,
    data: dict[str, Any] | None = None,
) -> TranscriptEntry:
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_call:
        message["tool_calls"] = [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "search_knowledge", "arguments": '{"query":"receipt"}'},
            }
        ]
    payload: dict[str, Any] = dict(data or {})
    if usage is not None:
        payload["usage"] = usage
    return TranscriptEntry(
        id=entry_id, kind=KIND_ASSISTANT, messages=(message,), data=payload
    )


def _tool_result(entry_id: int, text: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "call_1", "content": text},),
        data={"tool": "search_knowledge", "status": "ok"},
    )


def _with_baseline() -> list[TranscriptEntry]:
    return [
        _system(),
        _user(2, "Find the copperkettle receipt. " + "background " * 200),
        _assistant(
            3,
            "Searching.",
            tool_call=True,
            usage={"prompt_tokens": 4_321, "completion_tokens": 12},
        ),
        _tool_result(4, "receipt dated 2021-06-03"),
    ]


class _Counter:
    """A fake official counter that records what it was asked to count."""

    def __init__(
        self,
        *,
        appended: int | None = 17,
        whole: int | None = 900,
        error: BaseException | None = None,
    ) -> None:
        self.appended = appended
        self.whole = whole
        self.error = error
        self.appended_calls: list[list[dict[str, Any]]] = []
        self.whole_calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []

    async def count_appended_tokens(
        self, messages: list[dict[str, Any]], *, model: str | None = None
    ) -> int | None:
        self.appended_calls.append(messages)
        if self.error is not None:
            raise self.error
        return self.appended

    async def count_input_tokens(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        self.whole_calls.append((messages, tools))
        if self.error is not None:
            raise self.error
        return self.whole


def _measure(
    entries: list[TranscriptEntry],
    counter: object,
    meter: ContextTokenMeter | None = None,
    *,
    model: str = "claude-haiku-5-5",
) -> ContextMeasure:
    return asyncio.run(
        (meter or ContextTokenMeter()).measure(
            entries, counter=counter, model=model, chars_per_token=RATIO
        )
    )


# --- the pure split -------------------------------------------------------------


def test_reported_input_tokens_includes_anthropic_cache_buckets() -> None:
    assert reported_input_tokens({"prompt_tokens": 1_000, "completion_tokens": 9}) == 1_000
    assert (
        reported_input_tokens(
            {
                "input_tokens": 10,
                "cache_creation_input_tokens": 200,
                "cache_read_input_tokens": 3_000,
            }
        )
        == 3_210
    )
    assert reported_input_tokens({}) == 0


def test_plan_splits_at_the_newest_reported_call() -> None:
    plan = context_count_plan(_with_baseline())

    assert plan.baseline_tokens == 4_321
    assert plan.baseline_entry_id == 3
    # The delta is the reply itself and the tool result that followed it.
    assert [message["role"] for message in plan.appended] == ["assistant", "tool"]
    assert plan.context.messages[plan.baseline_message_count :] == plan.appended
    assert plan.baseline_message_count == 1


def test_plan_skips_failed_replies_and_has_no_baseline_without_usage() -> None:
    entries = [
        _system(),
        _user(2, "hello"),
        _assistant(3, "", usage={"prompt_tokens": 50}, data={"error": "provider_error"}),
        _user(4, "again"),
    ]
    plan = context_count_plan(entries)

    assert plan.baseline_tokens is None
    assert plan.appended == []


# --- the meter --------------------------------------------------------------------


def test_baseline_plus_official_delta() -> None:
    counter = _Counter(appended=17)
    measure = _measure(_with_baseline(), counter)

    assert measure.tokens == 4_321 + 17
    assert measure.source == SOURCE_BASELINE_OFFICIAL
    assert measure.baseline_message_count == 1
    # Only the appended messages were counted, never the whole request.
    assert counter.whole_calls == []
    assert [message["role"] for message in counter.appended_calls[0]] == ["assistant", "tool"]


def test_no_baseline_counts_the_whole_request_officially() -> None:
    counter = _Counter(whole=900)
    entries = [_system(), _user(2, "Find the copperkettle receipt.")]
    measure = _measure(entries, counter)

    assert measure.tokens == 900
    assert measure.source == SOURCE_OFFICIAL
    messages, tools = counter.whole_calls[0]
    assert messages[0]["role"] == "system"
    assert "You are the archive librarian." in messages[0]["content"]
    assert messages[-1]["content"] == "Find the copperkettle receipt."
    assert [tool["function"]["name"] for tool in tools] == ["search_knowledge"]


def test_counter_failure_falls_back_to_the_estimate_and_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counter = _Counter(error=TimeoutError("slow endpoint secret-detail"))
    meter = ContextTokenMeter()
    entries = _with_baseline()
    plan = context_count_plan(entries)

    with caplog.at_level(logging.WARNING):
        first = _measure(entries, counter, meter)
        second = _measure([*entries, _user(5, "and the warranty card")], counter, meter)

    assert first.tokens == 4_321 + estimate_messages_tokens(plan.appended, chars_per_token=RATIO)
    assert first.source == SOURCE_BASELINE_ESTIMATE
    assert second.source == SOURCE_BASELINE_ESTIMATE
    warnings = [record for record in caplog.records if "token count failed" in record.message]
    assert len(warnings) == 1
    assert "TimeoutError" in warnings[0].message
    assert "secret-detail" not in caplog.text

    # Without a baseline the whole request is estimated instead.
    fresh = [_system(), _user(2, "hello")]
    whole = _measure(fresh, counter, meter)
    assert whole.source == SOURCE_ESTIMATE
    assert whole.tokens == estimate_provider_context_tokens(
        context_count_plan(fresh).context, chars_per_token=RATIO
    )


def test_unknown_provider_keeps_the_estimate_for_the_delta_only() -> None:
    entries = _with_baseline()
    plan = context_count_plan(entries)

    class _NoCounter:
        pass

    for counter in (_NoCounter(), _Counter(appended=None, whole=None)):
        measure = _measure(entries, counter)
        assert measure.source == SOURCE_BASELINE_ESTIMATE
        assert measure.tokens == 4_321 + estimate_messages_tokens(
            plan.appended, chars_per_token=RATIO
        )


def test_same_content_is_counted_once() -> None:
    counter = _Counter(appended=17)
    meter = ContextTokenMeter()

    _measure(_with_baseline(), counter, meter)
    _measure(_with_baseline(), counter, meter)

    assert len(counter.appended_calls) == 1


def test_growth_since_an_earlier_context_is_one_slice_with_one_source() -> None:
    """The progress check counts only what joined, never baseline minus estimate."""
    entries = [*_with_baseline(), _user(5, "And the warranty card.")]
    earlier = entries[:2]

    counter = _Counter(appended=40)
    joined = asyncio.run(
        ContextTokenMeter().measure_joined(
            entries, earlier, counter=counter, model=None, chars_per_token=RATIO
        )
    )
    assert joined == 40
    assert [message["role"] for message in counter.appended_calls[0]] == [
        "assistant",
        "tool",
        "user",
    ]

    estimated = asyncio.run(
        ContextTokenMeter().measure_joined(
            entries, earlier, counter=object(), model=None, chars_per_token=RATIO
        )
    )
    assert estimated == estimate_messages_tokens(
        counter.appended_calls[0], chars_per_token=RATIO
    )


# --- Anthropic: the SDK's messages.count_tokens -----------------------------------


def _anthropic(**overrides: Any) -> AnthropicClient:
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


def test_anthropic_counts_the_translated_request(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"input_tokens": 1_234})

    install_anthropic_transport(monkeypatch, handler)
    plan = context_count_plan(_with_baseline())
    messages = [plan.context.system_message, *plan.context.messages]

    tokens = asyncio.run(_anthropic().count_input_tokens(messages, plan.context.tools))

    assert tokens == 1_234
    request = seen[0]
    assert request.url.path == "/v1/messages/count_tokens"
    assert request.headers["x-api-key"] == "test-key"
    assert "authorization" not in request.headers
    assert not any(name.lower().startswith("x-stainless") for name in request.headers)
    body = json.loads(request.content)
    assert body["model"] == "claude-haiku-5-5"
    assert "You are the archive librarian." in body["system"][0]["text"]
    assert [tool["name"] for tool in body["tools"]] == ["search_knowledge"]
    assert [message["role"] for message in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][-1]["content"][0]["type"] == "tool_result"
    assert "max_tokens" not in body


def test_anthropic_counts_an_appended_slice_as_one_user_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"input_tokens": 21})

    install_anthropic_transport(monkeypatch, handler)
    plan = context_count_plan(_with_baseline())

    tokens = asyncio.run(_anthropic().count_appended_tokens(plan.appended, model="claude-x"))

    assert tokens == 21
    body = bodies[0]
    assert body["model"] == "claude-x"
    assert "tools" not in body and "system" not in body
    (message,) = body["messages"]
    assert message["role"] == "user"
    text = message["content"][0]["text"]
    assert "Searching." in text
    assert 'search_knowledge{"query":"receipt"}' in text
    assert "receipt dated 2021-06-03" in text


def test_anthropic_gateway_without_the_route_answers_none_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(
            404, json={"type": "error", "error": {"type": "not_found_error", "message": "no"}}
        )

    install_anthropic_transport(monkeypatch, handler)
    monkeypatch.setattr(anthropic_client, "_COUNT_TOKENS_UNSUPPORTED", set())
    client = _anthropic(base_url="https://gateway.example.com")
    messages = [{"role": "user", "content": "hi"}]

    assert asyncio.run(client.count_input_tokens(messages, [])) is None
    assert asyncio.run(client.count_input_tokens(messages, [])) is None
    assert len(calls) == 1


def test_anthropic_server_error_raises_for_the_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
        )

    install_anthropic_transport(monkeypatch, handler)
    measure = _measure(_with_baseline(), _anthropic())

    assert measure.source == SOURCE_BASELINE_ESTIMATE


# --- DeepSeek: the published tokenizer through ``tokenizers`` ------------------------


def _tiny_tokenizer(path: Path) -> Path:
    """Build a tiny word-level ``tokenizer.json`` with DeepSeek's turn tokens."""
    vocab = {"[UNK]": 0, "hello": 1, "world": 2, "receipt": 3}
    tokenizer = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer.add_special_tokens(
        [DEEPSEEK_BOS, DEEPSEEK_EOS, DEEPSEEK_SYSTEM, DEEPSEEK_USER, DEEPSEEK_ASSISTANT]
    )
    target = path / "tokenizer.json"
    tokenizer.save(str(target))
    return target


def _deepseek(tokenizer_path: Path, **overrides: Any) -> DeepSeekClient:
    options: dict[str, Any] = {
        "api_key": "test-key",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "timeout_seconds": 5.0,
        "max_tokens": 1000,
        "temperature": 0.2,
        "official_tokenizer": True,
        "tokenizer_path": tokenizer_path,
    }
    options.update(overrides)
    return DeepSeekClient(**options)


def test_deepseek_counts_with_its_tokenizer(tmp_path: Path) -> None:
    client = _deepseek(_tiny_tokenizer(tmp_path))
    messages = [
        {"role": "system", "content": "hello"},
        {"role": "user", "content": "hello world"},
        {"role": "assistant", "content": "receipt"},
    ]

    # BOS, then <System> hello, <User> hello world, <Assistant> receipt <EOS>.
    assert asyncio.run(client.count_input_tokens(messages, [])) == 1 + 2 + 3 + 3
    # An appended slice repeats neither the BOS nor the tools.
    assert asyncio.run(client.count_appended_tokens(messages[1:])) == 3 + 3


def test_deepseek_baseline_plus_tokenizer_delta(tmp_path: Path) -> None:
    client = _deepseek(_tiny_tokenizer(tmp_path))
    measure = _measure(_with_baseline(), client, model="deepseek-flash")

    assert measure.source == SOURCE_BASELINE_OFFICIAL
    assert measure.tokens > 4_321


def test_deepseek_tokenizer_only_for_deepseek_models_on_deepseek(tmp_path: Path) -> None:
    path = _tiny_tokenizer(tmp_path)
    messages = [{"role": "user", "content": "hello"}]

    gateway = _deepseek(path, official_tokenizer=False)
    other_model = _deepseek(path, model="qwen-max")

    assert asyncio.run(gateway.count_input_tokens(messages, [])) is None
    assert asyncio.run(other_model.count_appended_tokens(messages)) is None
    assert asyncio.run(_deepseek(path).count_input_tokens(messages, [], model="gpt-x")) is None


def test_missing_tokenizer_file_falls_back_to_the_estimate(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = _deepseek(tmp_path / "absent" / "tokenizer.json")
    entries = [_system(), _user(2, "hello")]

    with caplog.at_level(logging.WARNING):
        measure = _measure(entries, client, model="deepseek-flash")

    assert measure.source == SOURCE_ESTIMATE
    assert any("token count failed" in record.message for record in caplog.records)


def test_fallback_generator_counts_with_its_first_usable_endpoint(tmp_path: Path) -> None:
    path = _tiny_tokenizer(tmp_path)
    chain = FallbackTextGenerator(
        [("primary", _deepseek(path)), ("backup", _deepseek(path, official_tokenizer=False))]
    )
    messages = [{"role": "user", "content": "hello world"}]

    assert asyncio.run(chain.count_input_tokens(messages, [])) == 1 + 3
    assert asyncio.run(chain.count_appended_tokens(messages)) == 3
