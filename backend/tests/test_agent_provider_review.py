"""Review fixes for honest provider failures (PR #394).

Classification by status first, the endpoint that really failed, empty
replies, learned output caps, cut-off answers continued, recovery compactions
that fit, permanent failure records, and no model escalation for a context or
output-limit failure. Every provider is an injected fake or a mock transport.
"""

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.infrastructure.ai import anthropic_client
from app.infrastructure.ai import deepseek_client as deepseek_client_module
from app.infrastructure.ai.anthropic_client import AnthropicClient
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.domain.agent_domain import (
    KIND_TOOL_RESULT,
    KIND_USER,
    EntryDraft,
    ToolOutcome,
    TranscriptEntry,
)
from app.module.agent.domain.agent_status_domain import (
    AgentStatus,
    render_agent_status,
    render_recovery_notice,
)
from app.module.agent.domain.context_fit_domain import (
    clip_middle,
    fit_drafts,
    fit_transcript,
    sent_chars,
)
from app.module.agent.domain.provider_failure_domain import (
    failure_code,
    is_transient,
    provider_error_details,
    redact,
    render_failure_record,
)
from app.module.agent.protocol.chat_generator_protocol import ChatResult
from app.module.agent.service import agent_service as agent_service_module
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_calls_result,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
    provider_error_category,
)
from tests.test_agent_provider_failures import (
    HANDOFF,
    ScriptedChatGenerator,
    _conversation,
    _entries,
    _errors,
    _reasoning_only,
    _send,
    _stream,
)
from tests.test_agent_provider_retry import _FakeResponse, _install_fake_client


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_service_module, "retry_delay", lambda error: 0.0)
    monkeypatch.setattr(anthropic_client, "_LEARNED_CAPS", {})


# --- 1. classification: status first ---------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "tool 'foo' does not exist",
        "authentication field in schema is not allowed",
        "Unauthorized tool use: the tool is not in tools",
        "permission field required",
        "model field must be a string",
        "insufficient balance field is malformed",
    ],
)
def test_a_400_message_never_names_a_root_problem(message: str) -> None:
    """A 400's free text is about the request, whatever words it uses."""
    category = provider_error_category(
        status_code=400, error_type="invalid_request_error", error_code=None, message=message
    )
    assert category == "provider_invalid_request"


def test_typed_fields_and_statuses_still_name_root_problems() -> None:
    assert (
        provider_error_category(
            status_code=400,
            error_type="invalid_request_error",
            error_code=None,
            message="Your credit balance is too low to access the Anthropic API.",
        )
        == "provider_insufficient_balance"
    )
    assert (
        provider_error_category(
            status_code=400, error_type="authentication_error", error_code=None, message="x"
        )
        == "provider_auth_failed"
    )
    assert (
        provider_error_category(
            status_code=401, error_type=None, error_code=None, message="tool 'foo' does not exist"
        )
        == "provider_auth_failed"
    )
    assert (
        provider_error_category(
            status_code=None, error_type=None, error_code=None, message="Insufficient Balance"
        )
        == "provider_insufficient_balance"
    )
    assert (
        provider_error_category(
            status_code=404, error_type=None, error_code=None, message="no such thing"
        )
        == "provider_model_not_found"
    )


# --- 2. the endpoint that really failed --------------------------------------------


class _Failing:
    configured = True

    def __init__(self, model: str, error: AiProviderError) -> None:
        self.model_name = model
        self.error = error

    async def complete_chat(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise self.error


def test_a_backup_failure_names_the_backup_and_lists_the_primary() -> None:
    primary_error = AiProviderError(
        "HTTP 503",
        status_code=503,
        provider_error_type="server_error",
        provider_error_message="Server Overloaded",
        provider_request_id="req-primary",
    )
    backup_error = AiProviderError(
        "HTTP 500",
        status_code=500,
        provider_error_type="api_error",
        provider_error_message="Internal server error",
        provider_request_id="req-backup",
    )
    chain = FallbackTextGenerator(
        [
            ("primary_primary:row=1:deepseek", _Failing("deepseek-flash", primary_error)),
            ("primary_backup:row=2:anthropic", _Failing("claude-haiku-5-5", backup_error)),
        ],
        labels={
            "primary_primary:row=1:deepseek": "Main DeepSeek",
            "primary_backup:row=2:anthropic": "Backup Claude",
        },
    )
    with pytest.raises(AiProviderError) as caught:
        asyncio.run(chain.complete_chat([{"role": "user", "content": "hi"}], []))
    raised = caught.value
    assert raised is backup_error
    details = provider_error_details(
        raised, endpoint="Main DeepSeek", model="deepseek-flash", attempt=1, max_attempts=1
    )
    assert details["endpoint"] == "Backup Claude"
    assert details["model"] == "claude-haiku-5-5"
    assert details["request_id"] == "req-backup"
    (earlier,) = details["attempts"]
    assert earlier["endpoint"] == "Main DeepSeek"
    assert earlier["model"] == "deepseek-flash"
    assert earlier["category"] == "provider_overloaded"
    assert earlier["status_code"] == 503
    assert earlier["request_id"] == "req-primary"


# --- 3. empty replies are a transient glitch ---------------------------------------


def _deepseek_client() -> deepseek_client_module.DeepSeekClient:
    return deepseek_client_module.DeepSeekClient(
        api_key="secret-api-key",
        base_url="https://example.invalid",
        model="deepseek-flash",
        timeout_seconds=1.0,
        max_tokens=1_800,
        chat_max_tokens=384_000,
        temperature=0.0,
    )


def test_reasoning_then_empty_stop_is_an_empty_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "model": "deepseek-flash",
        "choices": [
            {
                "message": {"role": "assistant", "content": "", "reasoning_content": "Hmm."},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 50, "total_tokens": 55},
    }
    _install_fake_client(monkeypatch, [_FakeResponse(200, payload)], [])
    with pytest.raises(AiEmptyResponseError) as caught:
        asyncio.run(_deepseek_client().complete_chat([{"role": "user", "content": "Hi"}], []))
    assert not isinstance(caught.value, AiOutputLimitError)
    assert caught.value.finish_reason == "stop"
    assert failure_code(caught.value) == "provider_empty_response"
    assert is_transient(caught.value)


def test_an_empty_reply_is_retried_and_then_answered(client: TestClient) -> None:
    fake = ScriptedChatGenerator(
        [
            AiEmptyResponseError(finish_reason="stop", reasoning_chars=10),
            AiEmptyResponseError(finish_reason="stop", reasoning_chars=10),
            text_result("Here it is."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Hello?")
    assert body["answer"] == "Here it is."
    assert fake.calls == 3
    assert _errors(body["entries"]) == []


# --- 8. learned caps, context stop, redaction --------------------------------------


def _install_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(anthropic_client.httpx, "AsyncClient", factory)


def _anthropic(**overrides: Any) -> AnthropicClient:
    options: dict[str, Any] = {
        "api_key": "test-key",
        "base_url": "https://api.anthropic.com",
        "model": "claude-haiku-5-5",
        "timeout_seconds": 5.0,
        "max_tokens": 2000,
        "chat_max_tokens": 200_000,
    }
    options.update(overrides)
    return AnthropicClient(**options)


def _message(text: str, stop_reason: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": text}] if text else [],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }


def _cap_rejection(message: str) -> httpx.Response:
    return httpx.Response(
        400,
        json={"type": "error", "error": {"type": "invalid_request_error", "message": message}},
    )


def test_a_parsed_cap_is_retried_and_remembered_for_that_host_and_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cap = int(json.loads(request.content)["max_tokens"])
        sent.append(cap)
        if cap > 64_000:
            return _cap_rejection(
                f"max_tokens: {cap} > 64000, which is the maximum allowed number of "
                "output tokens for claude-haiku-5-5"
            )
        return httpx.Response(200, json=_message("ok"))

    _install_transport(monkeypatch, handler)
    first = _anthropic()
    initial = first.max_output_tokens
    assert initial > 64_000
    result = asyncio.run(first.complete_chat([{"role": "user", "content": "hi"}], []))
    assert result.text == "ok"
    assert sent == [initial, 64_000]
    assert first.max_output_tokens == 64_000
    # Clients are rebuilt per run: a new one for the same host and model
    # keeps the learned cap; another host or model does not get it.
    assert _anthropic().max_output_tokens == 64_000
    assert _anthropic(base_url="https://gateway.example.com").max_output_tokens == initial
    assert _anthropic(model="claude-sonnet-5-5").max_output_tokens != 64_000
    # The learned cap expires after an hour.
    real = time.monotonic
    monkeypatch.setattr(anthropic_client.time, "monotonic", lambda: real() + 3_601)
    assert first.max_output_tokens == initial


def test_an_unparsed_cap_rejection_is_retried_but_never_remembered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cap = int(json.loads(request.content)["max_tokens"])
        sent.append(cap)
        if len(sent) == 1:
            return _cap_rejection("max_tokens is too large for this model")
        return httpx.Response(200, json=_message("ok"))

    _install_transport(monkeypatch, handler)
    client = _anthropic()
    initial = client.max_output_tokens
    asyncio.run(client.complete_chat([{"role": "user", "content": "hi"}], []))
    assert len(sent) == 2
    assert sent[1] < sent[0]
    assert client.max_output_tokens == initial


def test_a_context_window_stop_takes_the_context_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200, json=_message("partial", stop_reason="model_context_window_exceeded")
        ),
    )
    with pytest.raises(AiContextWindowError):
        asyncio.run(_anthropic().complete_chat([{"role": "user", "content": "hi"}], []))


def test_redaction_covers_json_keys_header_values_and_token_words() -> None:
    raw = (
        '{"api_key": "plain-secret-1", "X-Api-Key": "plain-secret-2"} '
        "x-api-key: plain-secret-3; the token abcdefgh12345678abcdefgh expired"
    )
    clean = redact(raw)
    assert clean is not None
    for secret in (
        "plain-secret-1",
        "plain-secret-2",
        "plain-secret-3",
        "abcdefgh12345678abcdefgh",
    ):
        assert secret not in clean


def test_redaction_keeps_ordinary_token_wording_and_logs_stay_whole() -> None:
    plain = "token limit exceeded: the max token count is 4096 tokens per request"
    assert redact(plain) == plain
    long = "rate limited " * 60
    assert len(redact(long, None) or "") > 300


def test_the_permanent_record_carries_what_failed_and_what_was_done() -> None:
    record = render_failure_record(
        {
            "category": "provider_overloaded",
            "endpoint": "Main",
            "model": "deepseek-flash",
            "status_code": 503,
            "message": "Server Overloaded",
        },
        action="stopped",
    )
    assert record.startswith("<provider_failure")
    for part in (
        'category="provider_overloaded"',
        'endpoint="Main"',
        'status_code="503"',
        'action="stopped"',
        "Server Overloaded",
    ):
        assert part in record


# --- 4. a cut-off answer is marked and continued once -----------------------------


def _cut_answer(text: str) -> ChatResult:
    return ChatResult(
        text=text,
        finish_reason="length",
        model="fake-chat",
        usage={"prompt_tokens": 10, "completion_tokens": 100, "total_tokens": 110},
        raw_assistant_message={"role": "assistant", "content": text},
    )


def test_a_cut_off_answer_is_marked_truncated_and_continued_once(client: TestClient) -> None:
    fake = FakeChatGenerator([_cut_answer("The first half of"), text_result(" the answer.")])
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    events = _stream(client, conversation_id, "Write it all.")
    retries = [data for name, data in events if name == "step_retry"]
    assert [retry["kind"] for retry in retries] == ["continue"]
    assert retries[0]["discarded"] is False
    assert len(fake.requests) == 2
    status = fake.requests[1].messages[-1]
    assert status["role"] == "system"
    assert 'action="continue"' in status["content"]
    # The cut-off text is in the replayed prefix, never re-rendered.
    assert any(
        message.get("role") == "assistant" and "The first half of" in str(message.get("content"))
        for message in fake.requests[1].messages
    )
    assistants = [
        entry for entry in _entries(client, conversation_id) if entry["kind"] == "pi.assistant"
    ]
    assert assistants[0]["data"]["truncated"] is True
    assert assistants[0]["data"]["finish_reason"] == "length"
    assert not assistants[-1]["data"].get("truncated")
    assert assistants[-1]["data"]["continued_from_entry_id"] == assistants[0]["id"]


def test_the_json_answer_joins_a_cut_off_answer_and_its_continuation(
    client: TestClient,
) -> None:
    fake = FakeChatGenerator([_cut_answer("The first half of"), text_result(" the answer.")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Write it all.")
    assert body["answer"] == "The first half of the answer."


def test_a_saved_question_keeps_both_halves_and_their_citations(client: TestClient) -> None:
    first = _cut_answer("Dated 2021 [file:1#1] and")
    first = ChatResult(
        text=first.text,
        finish_reason="length",
        model="fake-chat",
        usage=first.usage,
        raw_assistant_message={"role": "assistant", "content": first.text},
    )
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [first, text_result(" filed in June [file:2#1].")]
    )
    created = client.post("/api/v1/agent/questions", json={"question": "When was it?"})
    assert created.status_code in (200, 201), created.text
    asked = client.post(f"/api/v1/agent/questions/{created.json()['id']}/ask")
    assert asked.status_code == 200, asked.text
    saved = asked.json()
    assert saved["answer"] == "Dated 2021 [file:1#1] and filed in June [file:2#1]."
    assert saved["citations"] == ["[file:1#1]", "[file:2#1]"]


def test_a_second_cut_off_answer_is_kept_but_not_continued_again(client: TestClient) -> None:
    fake = FakeChatGenerator([_cut_answer("Part one"), _cut_answer(" part two")])
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Write it all.")
    assert body["run"]["status"] == "completed"
    assert len(fake.requests) == 2
    assistants = [entry for entry in body["entries"] if entry["kind"] == "pi.assistant"]
    assert [entry["data"].get("truncated") for entry in assistants] == [True, True]


# --- 6/7. permanent records; no escalation for context or output -------------------


def test_a_final_failure_keeps_a_permanent_record(client: TestClient) -> None:
    fake = ScriptedChatGenerator(
        [_reasoning_only("thinking " * 50), text_result(HANDOFF), _reasoning_only("again")]
    )
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    body = _send(client, conversation_id, "Think hard.")
    assert body["run"]["status"] == "failed"
    notices = [
        entry
        for entry in body["entries"]
        if entry["kind"] == "ui.notice" and not entry["data"].get("carried_from_entry_id")
    ]
    assert [notice["data"]["action"] for notice in notices] == ["compaction", "stopped"]
    # The record of the recovered failure also follows the compaction boundary.
    assert any(
        entry["kind"] == "ui.notice" and entry["data"].get("carried_from_entry_id")
        for entry in body["entries"]
    )
    for notice in notices:
        assert notice["data"]["reason"] == "provider_failure"
        assert notice["data"]["category"] == "output_limit"
    # The next turn still sees what failed.
    follow = FakeChatGenerator.from_texts("Noted.")
    client.app.state.agent_chat_generator = follow
    _send(client, conversation_id, "And now?")
    rendered = json.dumps(follow.requests[0].messages, ensure_ascii=False)
    assert 'action=\\"stopped\\"' in rendered


def test_context_and_output_failures_never_escalate_the_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def spy(self: Any, turn: Any, reason: str, *, last_entry_id: int) -> Any:
        calls.append(reason)
        return False, last_entry_id

    monkeypatch.setattr(agent_service_module.AgentService, "_maybe_escalate", spy)
    fake = ScriptedChatGenerator(
        [AiContextWindowError(), text_result(HANDOFF), AiContextWindowError()]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Too long.")
    assert body["run"]["status"] == "failed"
    assert "context_window" not in calls
    assert "output_limit" not in calls


# --- 5. a recovery compaction fits ------------------------------------------------


def test_clip_middle_keeps_head_tail_and_says_so() -> None:
    text = "H" * 1_000 + "M" * 10_000 + "T" * 1_000
    clipped = clip_middle(text, 900)
    assert clipped.startswith("H" * 600)
    assert clipped.endswith("T" * 300)
    assert "characters omitted" in clipped
    assert len(clipped) < 1_100


def test_fit_counts_only_the_active_segment_without_failed_replies() -> None:
    """Old segments and failed replies are not sent, so they are never counted."""
    old = [
        TranscriptEntry(
            id=index,
            kind=KIND_TOOL_RESULT,
            messages=({"role": "tool", "tool_call_id": f"o{index}", "content": "o" * 50_000},),
        )
        for index in range(1, 21)
    ]
    boundary = TranscriptEntry(
        id=30,
        kind="pi.compaction",
        messages=({"role": "user", "content": "<compaction>note</compaction>"},),
        head_entry_id=30,
    )
    failed = TranscriptEntry(
        id=32,
        kind="pi.assistant",
        messages=({"role": "assistant", "content": "x" * 90_000},),
        data={"finish_reason": "error", "error": {"code": "context_too_long"}},
    )
    active_result = TranscriptEntry(
        id=31,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "a", "content": "r" * 6_000},),
    )
    entries = [*old, boundary, active_result, failed]
    assert sent_chars(entries) == len("<compaction>note</compaction>") + 6_000
    # The active context fits: nothing is clipped, however long the history.
    fitted = fit_transcript(entries, budget_chars=10_000)
    assert fitted == entries
    # Three quarters of what was really sent, not of the whole history.
    tight = fit_transcript(entries, budget_chars=sent_chars(entries) * 3 // 4)
    assert len(tight[20 + 1].messages[0]["content"]) < 6_000
    assert tight[:20] == old


def test_fit_transcript_shortens_tool_results_first_and_never_the_newest_ask() -> None:
    entries = [
        TranscriptEntry(id=1, kind=KIND_USER, messages=({"role": "user", "content": "ask " * 50},)),
        TranscriptEntry(
            id=2,
            kind=KIND_TOOL_RESULT,
            messages=({"role": "tool", "tool_call_id": "a", "content": "r" * 20_000},),
        ),
        TranscriptEntry(
            id=3,
            kind=KIND_TOOL_RESULT,
            messages=({"role": "tool", "tool_call_id": "b", "content": "s" * 20_000},),
        ),
    ]
    fitted = fit_transcript(entries, budget_chars=10_000)
    assert fitted[0] is entries[0]
    total = sum(len(m["content"]) for entry in fitted for m in entry.messages)
    assert total <= 10_400
    assert all(len(entry.messages[0]["content"]) < 6_000 for entry in fitted[1:])
    drafts = [
        EntryDraft(kind=KIND_TOOL_RESULT, messages=[dict(entry.messages[0])], data={})
        for entry in entries[1:]
    ]
    carried = fit_drafts(drafts, budget_chars=4_000)
    assert sum(len(draft.messages[0]["content"]) for draft in carried) <= 4_400


def test_a_turn_whose_parallel_results_overflow_recovers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three parallel results fill the context; the compaction is smaller and succeeds."""
    caps: list[int] = []

    async def huge(self: Any, name: str, arguments: dict[str, Any], **kwargs: Any) -> ToolOutcome:
        caps.append(int(kwargs["max_chars"]))
        return ToolOutcome(content="x" * int(kwargs["max_chars"]), data={})

    monkeypatch.setattr(AgentToolRegistry, "execute", huge)
    fake = ScriptedChatGenerator(
        [
            tool_calls_result(
                [("calculate", {"expression": f"{index} + 1"}) for index in range(3)],
                call_ids=["call_a", "call_b", "call_c"],
            ),
            AiContextWindowError(),
            text_result(HANDOFF),
            text_result("All three are done."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    body = _send(client, conversation_id, "Run all three.")

    assert body["run"]["status"] == "completed"
    assert body["answer"] == "All three are done."
    # The batch shares one step's budget.
    assert len(set(caps)) == 1
    assert caps[0] * 3 <= AgentRuntimeConfig().tool_result_max_chars(3.0)

    def size(request: Any) -> int:
        return len(json.dumps(request.messages, ensure_ascii=False))

    rejected, compaction = fake.requests[1], fake.requests[2]
    assert size(compaction) < size(rejected)
    assert "characters omitted" in json.dumps(compaction.messages, ensure_ascii=False)
    (error_entry,) = _errors(body["entries"])
    assert error_entry["data"]["recovery"] == "compaction"
    # The carried results follow the boundary within the remaining budget.
    carried = [
        entry
        for entry in body["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("carried_from_entry_id")
    ]
    assert len(carried) == 3
    stored = [
        entry
        for entry in body["entries"]
        if entry["kind"] == "pi.tool-result" and not entry["data"].get("carried_from_entry_id")
    ]
    assert len(stored) == 3


def test_a_recovered_step_streams_its_stored_error_entry(client: TestClient) -> None:
    fake = ScriptedChatGenerator(
        [AiContextWindowError(), text_result(HANDOFF), text_result("Fine now.")]
    )
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    events = _stream(client, conversation_id, "Hello.")
    (failed,) = [data for name, data in events if name == "step_failed"]
    assert failed["recovery"] == "compaction"
    assert failed["code"] == "context_too_long"
    retry = next(data for name, data in events if name == "step_retry")
    assert retry["kind"] == "compaction"
    (stored,) = _errors(_entries(client, conversation_id))
    assert stored["id"] == failed["entry_id"]
    assert stored["data"]["error"]["detail"] == failed["detail"]


def test_the_recovery_notice_says_results_may_be_shortened() -> None:
    notice = render_recovery_notice("context_too_long")
    assert "unchanged" not in notice
    assert "shortened" in notice


def test_a_parallel_batch_splits_with_a_floor_and_sequential_calls_do_not() -> None:
    config = AgentRuntimeConfig()
    single = config.tool_result_max_chars(3.0)
    assert config.tool_result_max_chars(3.0, share=3) == single // 3
    # Many calls never go below the floor.
    assert config.tool_result_max_chars(3.0, share=1_000) == 4_000
    tiny = AgentRuntimeConfig(compaction_threshold_tokens=1_000)
    assert tiny.tool_result_max_chars(3.0, share=10) == 250
    assert tiny.tool_result_max_chars(3.0, share=10) <= tiny.tool_result_max_chars(3.0)
    status = render_agent_status(
        AgentStatus(
            tool_result_text_max_chars=single,
            user_viewed_app_page_text_max_chars=6_000,
            reply_output_max_tokens=0,
            parallel_tool_results_text_max_chars_total=single,
        )
    )
    assert f'parallel_tool_results_text_max_chars_total="{single}"' in status


def test_sequential_tools_each_get_the_whole_cap(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    caps: list[int] = []

    async def record(self: Any, name: str, arguments: dict[str, Any], **kwargs: Any) -> ToolOutcome:
        caps.append(int(kwargs["max_chars"]))
        return ToolOutcome(content="ok", data={})

    monkeypatch.setattr(AgentToolRegistry, "execute", record)
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    stored = client.put(
        "/api/v1/agent/settings", json={**defaults, "parallel_tools_enabled": False}
    )
    assert stored.status_code == 200, stored.text
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_calls_result(
                [("calculate", {"expression": f"{index} + 1"}) for index in range(3)],
                call_ids=["s1", "s2", "s3"],
            ),
            text_result("Done."),
        ]
    )
    _send(client, _conversation(client), "Run them one by one.")
    assert len(caps) == 3
    assert len(set(caps)) == 1
    assert caps[0] == AgentRuntimeConfig().tool_result_max_chars(3.0)
