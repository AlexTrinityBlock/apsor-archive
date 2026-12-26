"""Offline tests for measuring the active context before compaction.

The measure is the provider-reported baseline of the newest completed call plus
only the content appended since, counted with the endpoint's official counter
(the Anthropic token counting endpoint through the SDK, or DeepSeek's published
tokenizer through ``tokenizers``), and the character estimate wherever there is
no counter or the counter fails. A baseline is used only when the endpoint and
model about to answer served it. Nothing here opens a socket or downloads a
file: Anthropic runs over ``httpx2.MockTransport`` and the DeepSeek tokenizer is
a tiny ``tokenizer.json`` built in the test.
"""

import asyncio
import json
import logging
from dataclasses import replace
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
    SERVED_BY_KEY,
    AnsweringEndpoint,
    ContextCountPlan,
    context_count_plan,
    reported_input_tokens,
)
from app.module.agent.domain.image_tokens_domain import estimate_image_tokens
from app.module.agent.domain.tool_image_domain import TOOL_IMAGE_DATA_KEY, ToolImageRef
from app.module.agent.protocol.chat_generator_protocol import ContextTokenCounterProtocol
from app.module.agent.service.context_token_meter import (
    SOURCE_BASELINE,
    SOURCE_BASELINE_ESTIMATE,
    SOURCE_BASELINE_OFFICIAL,
    SOURCE_ESTIMATE,
    SOURCE_OFFICIAL,
    ContextMeasure,
    ContextTokenMeter,
)
from tests.anthropic_transport import install_anthropic_transport

RATIO = 3.0
PRIMARY = AnsweringEndpoint(endpoint="primary_primary:row=7:anthropic", model="claude-haiku-5-5")
BACKUP = AnsweringEndpoint(endpoint="primary_backup:row=8:deepseek", model="deepseek-flash")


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
            ],
        },
    )


def _user(entry_id: int, text: str, data: dict[str, Any] | None = None) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": text},),
        data=data or {},
    )


def _assistant(
    entry_id: int,
    text: str,
    *,
    usage: dict[str, int] | None = None,
    tool_call: bool = False,
    data: dict[str, Any] | None = None,
    served_by: AnsweringEndpoint | None = PRIMARY,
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
    if served_by is not None:
        payload[SERVED_BY_KEY] = served_by.to_data()
    return TranscriptEntry(id=entry_id, kind=KIND_ASSISTANT, messages=(message,), data=payload)


def _tool_result(entry_id: int, text: str, data: dict[str, Any] | None = None) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "call_1", "content": text},),
        data={"tool": "search_knowledge", "status": "ok", **(data or {})},
    )


def _with_baseline(
    *, served_by: AnsweringEndpoint | None = PRIMARY, prompt_tokens: int = 4_321
) -> list[TranscriptEntry]:
    return [
        _system(),
        _user(2, "Find the copperkettle receipt. " + "background " * 200),
        _assistant(
            3,
            "Searching.",
            tool_call=True,
            usage={"prompt_tokens": prompt_tokens, "completion_tokens": 12},
            served_by=served_by,
        ),
        _tool_result(4, "receipt dated 2021-06-03"),
    ]


class _Counter:
    """A fake official counter that records what it was asked to count."""

    configured = True
    model_name = "claude-haiku-5-5"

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
    counter: ContextTokenCounterProtocol | None,
    meter: ContextTokenMeter | None = None,
    *,
    answering: AnsweringEndpoint = PRIMARY,
    use_baseline: bool = True,
) -> ContextMeasure:
    return asyncio.run(
        (meter or ContextTokenMeter()).measure(
            entries,
            counter=counter,
            answering=answering,
            chars_per_token=RATIO,
            use_baseline=use_baseline,
        )
    )


def _plan(
    entries: list[TranscriptEntry], answering: AnsweringEndpoint = PRIMARY
) -> ContextCountPlan:
    return context_count_plan(entries, answering=answering)


def _whole_estimate(entries: list[TranscriptEntry]) -> int:
    plan = _plan(entries)
    return (
        estimate_provider_context_tokens(plan.context, chars_per_token=RATIO)
        + plan.context_image_tokens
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
    plan = _plan(_with_baseline())

    assert plan.baseline_tokens == 4_321
    # The delta is the reply itself and the tool result that followed it.
    assert [message["role"] for message in plan.appended] == ["assistant", "tool"]
    assert plan.context.messages[1:] == plan.appended


def test_plan_skips_failed_replies_and_has_no_baseline_without_usage() -> None:
    entries = [
        _system(),
        _user(2, "hello"),
        _assistant(3, "", usage={"prompt_tokens": 50}, data={"error": "provider_error"}),
        _user(4, "again"),
    ]
    plan = _plan(entries)

    assert plan.baseline_tokens is None
    assert plan.appended == []


@pytest.mark.parametrize(
    ("served_by", "answering"),
    [
        # A backup endpoint answered the last call; the primary answers next.
        (BACKUP, PRIMARY),
        # The primary answered; after a backup switch the backup answers next.
        (PRIMARY, BACKUP),
        # Escalation: the same endpoint row with a higher-tier model.
        (PRIMARY, AnsweringEndpoint(endpoint=PRIMARY.endpoint, model="claude-sonnet-5-5")),
        # Reassignment to another endpoint row with the same model.
        (PRIMARY, AnsweringEndpoint(endpoint="primary_primary:row=9:x", model=PRIMARY.model)),
        # A reply recorded before endpoints were named.
        (None, PRIMARY),
    ],
)
def test_baseline_only_from_the_same_endpoint_and_model(
    served_by: AnsweringEndpoint | None, answering: AnsweringEndpoint
) -> None:
    entries = _with_baseline(served_by=served_by)

    assert _plan(entries, answering).baseline_tokens is None
    counter = _Counter(whole=900)
    measure = _measure(entries, counter, answering=answering)
    # No baseline: the whole request is counted.
    assert measure.source == SOURCE_OFFICIAL
    assert measure.tokens == 900
    assert counter.appended_calls == []


def test_older_matching_reply_is_not_a_baseline_after_a_switch() -> None:
    """Only the newest completed call can be the baseline."""
    entries = [
        *_with_baseline(),
        _assistant(5, "Found it.", usage={"prompt_tokens": 5_000}, served_by=BACKUP),
    ]

    assert _plan(entries).baseline_tokens is None


# --- the meter --------------------------------------------------------------------


def test_baseline_plus_official_delta() -> None:
    counter = _Counter(appended=17)
    measure = _measure(_with_baseline(), counter)

    assert measure.tokens == 4_321 + 17
    assert measure.source == SOURCE_BASELINE_OFFICIAL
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


def test_counter_failure_is_remembered_for_the_run_and_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counter = _Counter(error=TimeoutError("slow endpoint secret-detail"))
    meter = ContextTokenMeter()
    entries = _with_baseline()
    plan = _plan(entries)
    fresh = [_system(), _user(2, "hello")]

    with caplog.at_level(logging.WARNING):
        first = _measure(entries, counter, meter)
        second = _measure([*entries, _user(5, "and the warranty card")], counter, meter)
        whole = _measure(fresh, counter, meter)

    assert first.tokens == 4_321 + estimate_messages_tokens(plan.appended, chars_per_token=RATIO)
    assert first.source == SOURCE_BASELINE_ESTIMATE
    assert second.source == SOURCE_BASELINE_ESTIMATE
    # Without a baseline the whole request is estimated instead.
    assert whole.source == SOURCE_ESTIMATE
    assert whole.tokens == _whole_estimate(fresh)
    # After the first failure the counter is not asked again during the run.
    assert len(counter.appended_calls) == 1
    assert counter.whole_calls == []
    warnings = [record for record in caplog.records if "token count failed" in record.message]
    assert len(warnings) == 1
    assert "TimeoutError" in warnings[0].message
    assert "secret-detail" not in caplog.text

    # A new run (a new meter) asks again.
    _measure(entries, counter)
    assert len(counter.appended_calls) == 2


def test_primary_down_is_not_asked_again_behind_a_backup_chain() -> None:
    primary = _Counter(error=ConnectionError("down"))
    backup = _Counter(appended=5)
    chain = FallbackTextGenerator([("primary", primary), ("backup", backup)])
    meter = ContextTokenMeter()
    entries = _with_baseline()

    assert isinstance(chain, ContextTokenCounterProtocol)
    first = _measure(entries, chain, meter)
    second = _measure([*entries, _user(5, "and the warranty card")], chain, meter)

    assert first.source == second.source == SOURCE_BASELINE_ESTIMATE
    # A count never fails over to the backup, and the down primary is asked once.
    assert len(primary.appended_calls) == 1
    assert backup.appended_calls == []


def test_unknown_provider_keeps_the_estimate_for_the_delta_only() -> None:
    entries = _with_baseline()
    plan = _plan(entries)

    class _NoCounter:
        pass

    assert not isinstance(_NoCounter(), ContextTokenCounterProtocol)
    for counter in (None, _Counter(appended=None, whole=None)):
        measure = _measure(entries, counter)
        assert measure.source == SOURCE_BASELINE_ESTIMATE
        assert measure.tokens == 4_321 + estimate_messages_tokens(
            plan.appended, chars_per_token=RATIO
        )


def test_estimated_delta_is_never_below_the_whole_estimate() -> None:
    """A gateway reporting only uncached input cannot pull the measure down."""
    entries = _with_baseline(prompt_tokens=5)

    measure = _measure(entries, None)

    assert measure.source == SOURCE_BASELINE_ESTIMATE
    assert measure.tokens == _whole_estimate(entries)
    assert measure.tokens > 5 + estimate_messages_tokens(
        _plan(entries).appended, chars_per_token=RATIO
    )


def test_official_delta_is_not_floored_by_the_estimate() -> None:
    """The official providers' reported usage is trusted as it is."""
    entries = _with_baseline(prompt_tokens=5)

    measure = _measure(entries, _Counter(appended=17))

    assert measure.source == SOURCE_BASELINE_OFFICIAL
    assert measure.tokens == 5 + 17
    assert measure.tokens < _whole_estimate(entries)


def test_empty_delta_is_the_baseline_alone() -> None:
    entries = [
        _system(),
        _user(2, "hello"),
        TranscriptEntry(
            id=3,
            kind=KIND_ASSISTANT,
            messages=(),
            data={"usage": {"prompt_tokens": 600}, SERVED_BY_KEY: PRIMARY.to_data()},
        ),
    ]
    counter = _Counter()

    measure = _measure(entries, counter)

    assert measure.source == SOURCE_BASELINE
    assert measure.tokens == 600
    assert counter.appended_calls == []
    assert counter.whole_calls == []


def test_images_referenced_after_the_baseline_are_charged_by_size() -> None:
    image_ref = ToolImageRef(
        file_id=9,
        variant="full",
        source="original",
        source_sha256="a" * 64,
        mime_type="image/png",
        width=1200,
        height=800,
        size_bytes=1000,
        sha256="b" * 64,
    ).to_data()
    entries = [
        _system(),
        _user(2, "look", {"attachments": [{"file_id": 7, "image_ref": _upload_ref(7, 400, 300)}]}),
        _assistant(3, "Reading.", tool_call=True, usage={"prompt_tokens": 4_321}),
        _tool_result(4, "image", {TOOL_IMAGE_DATA_KEY: image_ref}),
        _user(
            5,
            "and this",
            {"attachments": [{"file_id": 8, "image_ref": _upload_ref(8, 640, 480)}]},
        ),
    ]
    tool_image = estimate_image_tokens(1200, 800)
    chat_image = estimate_image_tokens(640, 480)

    plan = _plan(entries)
    measure = _measure(entries, _Counter(appended=17))

    # The image before the baseline is already in the provider's count.
    assert plan.appended_image_tokens == tool_image + chat_image
    assert plan.context_image_tokens == estimate_image_tokens(400, 300) + tool_image + chat_image
    assert measure.tokens == 4_321 + 17 + tool_image + chat_image


def _upload_ref(file_id: int, width: int, height: int) -> dict[str, Any]:
    """The stored rendition of an image sent with a message."""
    return ToolImageRef(
        file_id=file_id,
        variant="upload",
        source="original",
        source_sha256="c" * 64,
        mime_type="image/jpeg",
        width=width,
        height=height,
        size_bytes=1000,
        sha256="d" * 64,
    ).to_data()


def test_whole_count_and_floor_use_the_offered_tools() -> None:
    """Tools withheld this run are neither counted nor part of the floor."""
    entries = [_system(), _user(2, "hello")]

    async def nothing_offered(context: Any) -> list[dict[str, Any]]:
        return []

    def measure(counter: _Counter | None, offered: Any) -> ContextMeasure:
        return asyncio.run(
            ContextTokenMeter().measure(
                entries,
                counter=counter,
                answering=PRIMARY,
                chars_per_token=RATIO,
                offered_tools=offered,
            )
        )

    counter = _Counter(whole=900)
    measure(counter, nothing_offered)
    assert counter.whole_calls[0][1] == []

    floor_entries = _with_baseline(prompt_tokens=5)
    floored = asyncio.run(
        ContextTokenMeter().measure(
            floor_entries,
            counter=None,
            answering=PRIMARY,
            chars_per_token=RATIO,
            offered_tools=nothing_offered,
        )
    )
    without_tools = estimate_provider_context_tokens(
        replace(_plan(floor_entries).context, tools=[]), chars_per_token=RATIO
    )
    assert floored.tokens == without_tools < _whole_estimate(floor_entries)


def test_a_fitted_request_is_counted_whole() -> None:
    counter = _Counter(whole=900)

    measure = _measure(_with_baseline(), counter, use_baseline=False)

    assert measure.source == SOURCE_OFFICIAL
    assert measure.tokens == 900
    assert counter.appended_calls == []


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
            entries, earlier, counter=None, model=None, chars_per_token=RATIO
        )
    )
    assert estimated == estimate_messages_tokens(counter.appended_calls[0], chars_per_token=RATIO)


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
    plan = _plan(_with_baseline())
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


def test_anthropic_whole_count_carries_the_chat_reasoning_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``thinking`` and ``output_config`` are counted exactly as the chat sends them."""
    bodies: dict[str, dict[str, Any]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/count_tokens"):
            bodies["count"] = body
            return httpx.Response(200, json={"input_tokens": 9})
        bodies["chat"] = body
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 9, "output_tokens": 1},
            },
        )

    install_anthropic_transport(monkeypatch, handler)
    client = _anthropic(model="claude-opus-5-5", reasoning_effort="high")
    messages = [{"role": "user", "content": "hi"}]

    asyncio.run(client.count_input_tokens(messages, []))
    asyncio.run(client.complete_chat(messages, []))

    for field in ("thinking", "output_config"):
        assert bodies["count"].get(field) == bodies["chat"].get(field)
    assert bodies["count"]["output_config"] == {"effort": "high"}


def test_anthropic_counts_an_appended_slice_as_one_user_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"input_tokens": 21})

    install_anthropic_transport(monkeypatch, handler)
    plan = _plan(_with_baseline())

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
    tokenizer.add_special_tokens([DEEPSEEK_BOS, DEEPSEEK_EOS, DEEPSEEK_USER, DEEPSEEK_ASSISTANT])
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

    # BOS, then the raw system prompt hello, <User> hello world,
    # <Assistant> receipt <EOS>.
    assert asyncio.run(client.count_input_tokens(messages, [])) == 1 + 1 + 3 + 3
    # An appended slice repeats neither the BOS nor the tools.
    assert asyncio.run(client.count_appended_tokens(messages[1:])) == 3 + 3


def test_deepseek_baseline_plus_tokenizer_delta(tmp_path: Path) -> None:
    client = _deepseek(_tiny_tokenizer(tmp_path))
    deepseek = AnsweringEndpoint(endpoint=PRIMARY.endpoint, model="deepseek-flash")
    measure = _measure(_with_baseline(served_by=deepseek), client, answering=deepseek)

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
        measure = _measure(
            entries, client, answering=AnsweringEndpoint(endpoint="", model="deepseek-flash")
        )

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


def test_chat_file_text_is_counted_and_images_need_vision() -> None:
    """The <chat_files> text is part of the counted context; images only with vision."""
    item = {
        "file_id": 7,
        "file_name": "plan.png",
        "mime_type": "image/png",
        "size_bytes": 10,
        "image_ref": _upload_ref(7, 640, 480),
    }
    entries = [_system(), _user(2, "look", {"attachments": [item]})]

    seeing = context_count_plan(entries, answering=PRIMARY)
    user = next(m for m in seeing.context.messages if m["role"] == "user")
    assert "<chat_files>" in str(user["content"])
    assert '[file:7 name="plan.png" type="image/png" size=10]' in str(user["content"])
    assert seeing.context_image_tokens == estimate_image_tokens(640, 480)

    blind = context_count_plan(entries, answering=PRIMARY, vision_enabled=False)
    assert blind.context_image_tokens == 0
    assert blind.context.messages == seeing.context.messages


def test_answering_endpoint_names_its_provider() -> None:
    """A step is labelled with the provider of the endpoint that answered it."""
    assert AnsweringEndpoint("primary_primary:row=12:openai-compatible", "m").provider == (
        "openai-compatible"
    )
    assert AnsweringEndpoint("primary_backup:row=3:gemini", "m").provider == "gemini"
    assert AnsweringEndpoint("fake", "m").provider is None
    assert AnsweringEndpoint("primary_primary:row=None:None", "m").provider is None
