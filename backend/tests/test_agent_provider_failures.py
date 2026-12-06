"""Honest provider failures: categories, retries, recovery, and the one context limit.

Every provider is an injected fake; nothing here calls a real endpoint.
"""

import asyncio
import json
import time
from collections import deque
from collections.abc import Sequence
from typing import Any

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from app.infrastructure.ai import anthropic_client as anthropic_client_module
from app.infrastructure.ai import deepseek_client as deepseek_client_module
from app.infrastructure.ai.fallbacks import FallbackTextGenerator, _is_expected_error
from app.infrastructure.ai.http_deadline import retry_after_seconds
from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.domain.provider_failure_domain import (
    failure_code,
    is_transient,
    provider_error_details,
    redact,
    render_provider_error_notice,
    retry_delay,
)
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatToolCall,
    TextDeltaCallback,
)
from app.module.agent.service import agent_service as agent_service_module
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiOutputLimitError,
    AiProviderError,
)
from tests.test_agent_provider_retry import (
    _FakeResponse,
    _FakeStreamResponse,
    _install_fake_client,
)

CONVERSATIONS = "/api/v1/agent/conversations"
HANDOFF = (
    "Handoff: the person asked about the copperkettle receipt; the archive "
    "search found it in file 7. Next: answer with the date."
)


class ScriptedChatGenerator(FakeChatGenerator):
    """Each call takes the next script item: a result, an error, or a partial.

    A partial item ``("partial", text, error)`` streams ``text`` and then
    raises ``error``, the way a provider can fail mid-stream.
    """

    def __init__(self, script: Sequence[Any]) -> None:
        super().__init__([])
        self.script: deque[Any] = deque(script)
        self.calls = 0

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        on_text_delta: TextDeltaCallback | None = None,
        on_reasoning_delta: TextDeltaCallback | None = None,
    ) -> ChatResult:
        self.calls += 1
        item = self.script.popleft()
        if isinstance(item, BaseException):
            self.requests.append(_request(messages, tools, model))
            raise item
        if isinstance(item, tuple) and item[0] == "partial":
            self.requests.append(_request(messages, tools, model))
            if on_text_delta is not None:
                await on_text_delta(item[1])
            raise item[2]
        self.enqueue(item)
        return await super().complete_chat(
            messages,
            tools,
            model=model,
            stream=stream,
            on_text_delta=on_text_delta,
            on_reasoning_delta=on_reasoning_delta,
        )


def _request(messages: list[dict[str, Any]], tools: list[dict[str, Any]], model: str | None) -> Any:
    from app.module.agent.test.fake_chat_generator import FakeChatRequest

    return FakeChatRequest(
        messages=[dict(message) for message in messages],
        tools=[dict(tool) for tool in tools],
        model=model,
    )


def _reasoning_only(reasoning: str) -> ChatResult:
    """A step cut off at the output cap after reasoning, with no answer."""
    return ChatResult(
        text="",
        finish_reason="length",
        model="fake-chat",
        usage={"prompt_tokens": 50, "completion_tokens": 10_000, "total_tokens": 10_050},
        raw_assistant_message={"role": "assistant", "content": ""},
        reasoning=reasoning,
    )


def _conversation(client: TestClient, title: str = "Failures") -> int:
    created = client.post(CONVERSATIONS, json={"title": title})
    assert created.status_code == 201, created.text
    return int(created.json()["id"])


def _send(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _stream(
    client: TestClient, conversation_id: int, content: str
) -> list[tuple[str, dict[str, Any]]]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response.text
    events: list[tuple[str, dict[str, Any]]] = []
    for frame in response.text.split("\n\n"):
        name = None
        data = None
        for line in frame.splitlines():
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: ") :])
        if name is not None and isinstance(data, dict):
            events.append((name, data))
    return events


def _errors(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        entry for entry in entries if entry["kind"] == "pi.assistant" and entry["data"].get("error")
    ]


def _entries(client: TestClient, conversation_id: int) -> list[dict[str, Any]]:
    response = client.get(f"{CONVERSATIONS}/{conversation_id}")
    assert response.status_code == 200, response.text
    return list(response.json()["entries"])


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_service_module, "retry_delay", lambda error: 0.0)


# --- classification ---------------------------------------------------------------


def _deepseek_error(
    status: int, body: dict[str, Any], retry_after: str | None = None
) -> AiProviderError:
    return deepseek_client_module._http_error(
        operation="chat",
        call_id="c1",
        model="deepseek-flash",
        stream=False,
        status_code=status,
        request_id="req-1",
        body=json.dumps(body).encode(),
        started=time.monotonic(),
        retry_after=retry_after,
    )


def _anthropic_error(status: int, error_type: str, message: str) -> AiProviderError:
    """Map an SDK ``APIStatusError`` the way the Anthropic adapter does."""
    body = {"type": "error", "error": {"type": error_type, "message": message}}
    response = httpx2.Response(
        status,
        headers={"request-id": "req-a"},
        json=body,
        request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"),
    )
    return anthropic_client_module._status_error(
        anthropic.APIStatusError(message, response=response, body=body),
        operation="chat",
        call_id="c1",
        model="claude-haiku-5-5",
        stream=False,
        started=time.monotonic(),
    )


@pytest.mark.parametrize(
    ("status", "body", "category", "transient"),
    [
        (
            400,
            {"error": {"message": "Invalid request format", "type": "invalid_request_error"}},
            "provider_invalid_request",
            False,
        ),
        (
            401,
            {
                "error": {
                    "message": "Authentication Fails, your api key is invalid",
                    "type": "authentication_error",
                }
            },
            "provider_auth_failed",
            False,
        ),
        (
            402,
            {"error": {"message": "Insufficient Balance", "type": "unknown_error"}},
            "provider_insufficient_balance",
            False,
        ),
        (
            422,
            {"error": {"message": "Invalid Parameters", "type": "invalid_request_error"}},
            "provider_invalid_request",
            False,
        ),
        (
            429,
            {"error": {"message": "Rate Limit Reached", "type": "rate_limit_error"}},
            "provider_rate_limited",
            True,
        ),
        (
            500,
            {"error": {"message": "Server Error", "type": "server_error"}},
            "provider_server_error",
            True,
        ),
        (
            503,
            {"error": {"message": "Server Overloaded", "type": "server_error"}},
            "provider_overloaded",
            True,
        ),
    ],
)
def test_deepseek_http_errors_get_their_own_category(
    status: int, body: dict[str, Any], category: str, transient: bool
) -> None:
    error = _deepseek_error(status, body)
    assert failure_code(error) == category
    assert is_transient(error) is transient


@pytest.mark.parametrize(
    ("status", "error_type", "message", "category", "transient"),
    [
        (
            400,
            "invalid_request_error",
            "messages: field required",
            "provider_invalid_request",
            False,
        ),
        (
            400,
            "invalid_request_error",
            "Your credit balance is too low to access the Anthropic API.",
            "provider_insufficient_balance",
            False,
        ),
        (401, "authentication_error", "invalid x-api-key", "provider_auth_failed", False),
        (
            403,
            "permission_error",
            "Your API key does not have permission",
            "provider_permission_denied",
            False,
        ),
        (404, "not_found_error", "model: claude-nope", "provider_model_not_found", False),
        (
            429,
            "rate_limit_error",
            "Number of request tokens has exceeded your rate limit",
            "provider_rate_limited",
            True,
        ),
        (500, "api_error", "Internal server error", "provider_server_error", True),
        (529, "overloaded_error", "Overloaded", "provider_overloaded", True),
    ],
)
def test_anthropic_http_errors_get_their_own_category(
    status: int, error_type: str, message: str, category: str, transient: bool
) -> None:
    error = _anthropic_error(status, error_type, message)
    assert failure_code(error) == category
    assert is_transient(error) is transient
    details = provider_error_details(
        error, endpoint="claude", model="claude-haiku-5-5", attempt=1, max_attempts=4
    )
    assert details["category"] == category
    assert details["status_code"] == status
    assert details["error_type"] == error_type
    assert details["request_id"] == "req-a"


def test_anthropic_request_too_large_takes_the_context_path() -> None:
    error = _anthropic_error(413, "request_too_large", "Request exceeds the maximum size")
    assert isinstance(error, AiContextWindowError)
    assert failure_code(error) == "context_too_long"
    assert not is_transient(error)


def test_transport_failures_are_timeout_or_network() -> None:
    timeout = AiProviderError(
        "network error (ReadTimeout): timed out", retryable=True, provider_error_type="ReadTimeout"
    )
    network = AiProviderError(
        "network error (ConnectError): refused", retryable=True, provider_error_type="ConnectError"
    )
    assert failure_code(timeout) == "provider_timeout"
    assert failure_code(network) == "provider_network_error"
    assert is_transient(timeout) and is_transient(network)


def test_retry_after_is_honoured_up_to_a_few_seconds() -> None:
    assert retry_after_seconds("3") == 3.0
    assert retry_after_seconds("Wed, 21 Oct 2026 07:28:00 GMT") is None
    short = _deepseek_error(429, {"error": {"message": "Rate Limit Reached"}}, retry_after="3")
    assert short.retry_after_seconds == 3.0
    assert is_transient(short)
    assert retry_delay(short) == 3.0
    plain = _deepseek_error(503, {"error": {"message": "Server Overloaded"}})
    assert retry_delay(plain) == 1.0
    # A long wait means a retry now cannot help: stop with the honest warning.
    long = _deepseek_error(429, {"error": {"message": "Rate Limit Reached"}}, retry_after="60")
    assert not is_transient(long)


def test_endpoint_problems_fail_over_and_raise_the_root_notice() -> None:
    balance = _deepseek_error(402, {"error": {"message": "Insufficient Balance"}})
    auth = _anthropic_error(401, "authentication_error", "invalid x-api-key")
    invalid = _deepseek_error(400, {"error": {"message": "Invalid request format"}})
    limited = _deepseek_error(429, {"error": {"message": "Rate Limit Reached"}})
    assert not _is_expected_error(balance)
    assert not _is_expected_error(auth)
    assert _is_expected_error(invalid)
    assert _is_expected_error(limited)

    class Broke:
        configured = True

        async def complete_chat(self, *args: Any, **kwargs: Any) -> ChatResult:
            raise balance

    backup = FakeChatGenerator.from_texts("Answered by the backup.")
    chain = FallbackTextGenerator([("primary", Broke()), ("backup", backup)])
    result = asyncio.run(chain.complete_chat([{"role": "user", "content": "hi"}], []))
    assert result.text == "Answered by the backup."


# --- redaction --------------------------------------------------------------------


def test_redaction_removes_keys_tokens_and_url_credentials() -> None:
    raw = (
        "Incorrect API key provided: sk-abcdef1234567890XYZ. "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload "
        "x-api-key: sk-ant-api03-SECRETSECRET "
        "see https://user:hunter2@gateway.example.com/v1?api_key=topsecret"
    )
    clean = redact(raw)
    assert clean is not None
    for secret in (
        "sk-abcdef1234567890XYZ",
        "eyJhbGciOiJIUzI1NiJ9",
        "sk-ant-api03",
        "hunter2",
        "topsecret",
    ):
        assert secret not in clean
    assert "[redacted]" in clean
    assert "gateway.example.com" in clean


def test_details_and_notice_never_carry_a_secret() -> None:
    error = AiProviderError(
        "HTTP 401",
        status_code=401,
        provider_error_type="authentication_error",
        provider_error_message="Invalid key sk-live-0123456789abcdef",
        provider_request_id="req-9",
    )
    details = provider_error_details(error, endpoint="main", model="m", attempt=1, max_attempts=4)
    assert "sk-live-0123456789abcdef" not in json.dumps(details)
    notice = render_provider_error_notice(details, retried=False)
    assert "sk-live" not in notice
    assert 'category="provider_auth_failed"' in notice
    assert "Invalid key" in notice


# --- output cap -------------------------------------------------------------------


def test_deepseek_length_with_reasoning_and_no_content_is_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production failure: reasoning used the cap, content stayed empty."""
    requests: list[dict[str, Any]] = []
    payload = {
        "model": "deepseek-flash",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": "Let me think. " * 500,
                },
                "finish_reason": "length",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 20_000, "total_tokens": 20_005},
    }
    _install_fake_client(monkeypatch, [_FakeResponse(200, payload)], requests)
    client = deepseek_client_module.DeepSeekClient(
        api_key="secret-api-key",
        base_url="https://example.invalid",
        model="deepseek-flash",
        timeout_seconds=1.0,
        max_tokens=1_800,
        chat_max_tokens=384_000,
        temperature=0.0,
    )
    with pytest.raises(AiOutputLimitError) as caught:
        asyncio.run(client.complete_chat([{"role": "user", "content": "Hi"}], []))
    assert requests[0]["max_tokens"] == 384_000
    assert caught.value.retryable is False
    assert caught.value.reasoning_chars > 0
    assert failure_code(caught.value) == "output_limit"


def test_deepseek_stream_length_with_reasoning_is_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = [
        'data: {"model":"deepseek-flash","choices":'
        '[{"delta":{"reasoning_content":"Thinking hard."}}]}',
        'data: {"model":"deepseek-flash","choices":[{"delta":{},"finish_reason":"length"}]}',
        "data: [DONE]",
    ]
    requests: list[dict[str, Any]] = []
    _install_fake_client(
        monkeypatch,
        [_FakeStreamResponse(200, b"", lines=lines, content_type="text/event-stream")],
        requests,
    )
    client = deepseek_client_module.DeepSeekClient(
        api_key="secret-api-key",
        base_url="https://example.invalid",
        model="deepseek-flash",
        timeout_seconds=1.0,
        max_tokens=1_800,
        chat_max_tokens=384_000,
        temperature=0.0,
    )

    async def ignore(_: str) -> None:
        return None

    with pytest.raises(AiOutputLimitError):
        asyncio.run(
            client.complete_chat(
                [{"role": "user", "content": "Hi"}],
                [],
                stream=True,
                on_text_delta=ignore,
                on_reasoning_delta=ignore,
            )
        )


def test_output_limit_folds_the_reasoning_into_a_compaction_and_continues(
    client: TestClient,
) -> None:
    """Long cut-off reasoning becomes the handoff note; the run then completes."""
    reasoning = "Early idea. " * 8_000 + "FINDING: the receipt is in file 7, dated 3 May."
    fake = ScriptedChatGenerator(
        [
            _reasoning_only(reasoning),
            text_result(HANDOFF),
            text_result("The receipt is dated 3 May [file:7]."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    events = _stream(client, conversation_id, "When is the copperkettle receipt dated?")
    names = [name for name, _ in events]
    retry = next(data for name, data in events if name == "step_retry")
    assert retry["reason"] == "output_limit"
    assert retry["discarded"] is True
    assert retry["provider"]["category"] == "output_limit"
    assert "compaction_start" in names
    assert events[-1][1]["status"] == "completed"

    # The compaction request carries the latest part of the unfinished
    # thinking, labelled as the agent's own; the start was trimmed.
    request = json.dumps(fake.requests[1].messages, ensure_ascii=False)
    assert "unfinished_thinking" in request
    assert "FINDING: the receipt is in file 7" in request
    assert "earlier characters trimmed" in request
    # The continued step reads the standard boundary and the notice.
    final = json.dumps(fake.requests[2].messages, ensure_ascii=False)
    assert "<compaction" in final
    assert "the archive search found it in file 7" in final
    assert 'retry_notice reason=\\"output_limit\\"' in final or 'reason="output_limit"' in final
    assert "provider_error" in final

    entries = _entries(client, conversation_id)
    (boundary,) = [entry for entry in entries if entry["kind"] == "pi.compaction"]
    assert boundary["data"]["reason"] == "output_limit"
    assert "file 7" in json.dumps(boundary["model"], ensure_ascii=False)
    # The failed step stays in the transcript as an honest error entry.
    (error_entry,) = _errors(entries)
    assert error_entry["id"] < boundary["id"]
    assert error_entry["data"]["recovery"] == "compaction"
    assert error_entry["data"]["error"]["code"] == "output_limit"
    assert error_entry["data"]["error"]["provider"]["finish_reason"] == "length"


def test_a_second_output_limit_stops_with_the_honest_warning(client: TestClient) -> None:
    fake = ScriptedChatGenerator(
        [
            _reasoning_only("Thinking. " * 50),
            text_result(HANDOFF),
            _reasoning_only("Thinking again. " * 50),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Answer me.")
    assert body["run"]["status"] == "failed"
    assert body["error_code"] == "output_limit"
    assert fake.calls == 3
    error = body["assistant_entry"]["data"]["error"]
    assert error["provider"]["category"] == "output_limit"
    assert "output budget" in error["detail"]


def test_a_cut_off_text_edit_is_retried_with_the_write_in_parts_advice(
    client: TestClient,
) -> None:
    raw = '{"path":"/Notes/long.md","old_str":"","new_str":"# Long\\n' + "x" * 900
    cut = ChatResult(
        text="",
        tool_calls=[
            ChatToolCall(
                call_id="call_edit",
                name="text_edit",
                arguments={},
                raw_arguments=raw,
                parse_error="Unterminated string",
            )
        ],
        finish_reason="length",
        model="fake-chat",
        usage={"prompt_tokens": 40, "completion_tokens": 900, "total_tokens": 940},
    )
    fake = ScriptedChatGenerator([cut, text_result("I will write it in parts.")])
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    body = _send(client, conversation_id, "Write a long note.")
    assert body["run"]["status"] == "completed"
    assert fake.calls == 2
    notice = fake.requests[1].messages[-1]["content"]
    assert 'tool="text_edit"' in notice
    assert f'argument_chars="{len(raw)}"' in notice
    assert "Write a large file in parts" in notice
    assert "unique tail" in notice
    entries = _entries(client, conversation_id)
    assert not [entry for entry in entries if entry["kind"] == "pi.compaction"]
    (error_entry,) = _errors(entries)
    assert error_entry["data"]["recovery"] == "retry"
    assert error_entry["data"]["error"]["provider"]["tool"] == "text_edit"
    assert error_entry["data"]["error"]["provider"]["argument_chars"] == len(raw)


def test_the_text_edit_description_explains_writing_in_parts() -> None:
    from app.module.agent.domain.tool_catalog import TOOL_SPECS

    (spec,) = [spec for spec in TOOL_SPECS if spec.name == "text_edit"]
    assert "write a large file in parts" in spec.description
    assert "unique tail" in spec.description


# --- the safety net and the one context limit -----------------------------------


def test_context_rejection_compacts_once_and_keeps_the_turns_tool_results(
    client: TestClient,
) -> None:
    """Mid-turn overflow: one compaction, the tool result survives, the retry succeeds."""
    fake = ScriptedChatGenerator(
        [
            tool_call_result("calculate", {"expression": "6 * 7"}, call_id="call_calc"),
            AiContextWindowError(),
            text_result(HANDOFF),
            text_result("The answer is 42."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    body = _send(client, conversation_id, "What is six times seven?")
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "The answer is 42."
    assert fake.calls == 4
    final = fake.requests[-1].messages
    rendered = json.dumps(final, ensure_ascii=False)
    boundary_at = next(
        index
        for index, message in enumerate(final)
        if isinstance(message.get("content"), str) and message["content"].startswith("<compaction")
    )
    after = json.dumps(final[boundary_at:], ensure_ascii=False)
    # The calculate step and its result are carried after the boundary.
    assert "call_calc" in after
    assert "42" in after
    assert 'reason=\\"context_too_long\\"' in rendered
    entries = _entries(client, conversation_id)
    (boundary,) = [entry for entry in entries if entry["kind"] == "pi.compaction"]
    assert boundary["data"]["reason"] == "provider_context_overflow"
    carried = [
        entry
        for entry in entries
        if entry["kind"] == "pi.tool-result" and entry["data"].get("carried_from_entry_id")
    ]
    assert len(carried) == 1


def test_context_rejection_stores_the_error_and_tells_the_librarian(
    client: TestClient,
) -> None:
    rejection = AiContextWindowError(
        "HTTP 400: maximum context length",
        status_code=400,
        provider_error_type="invalid_request_error",
        provider_error_message="This model's maximum context length is 1000000 tokens.",
        provider_request_id="req-ctx",
    )
    fake = ScriptedChatGenerator([rejection, text_result(HANDOFF), text_result("Done.")])
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    events = _stream(client, conversation_id, "Hello.")
    retry = next(data for name, data in events if name == "step_retry")
    assert retry["reason"] == "context_too_long"
    assert retry["provider"]["status_code"] == 400
    assert events[-1][1]["status"] == "completed"
    # The librarian reads the provider's own words in the compaction request.
    request = fake.requests[1].messages[-2]["content"]
    assert "<compaction_request" in request
    assert "your last step did not fit the model's context" in request
    assert 'category="context_too_long"' in request
    assert "maximum context length is 1000000 tokens" in request
    # The person sees the same details on the stored error entry.
    (error_entry,) = _errors(_entries(client, conversation_id))
    provider = error_entry["data"]["error"]["provider"]
    assert error_entry["data"]["error"]["code"] == "context_too_long"
    assert provider["status_code"] == 400
    assert provider["request_id"] == "req-ctx"
    assert provider["message"] == "This model's maximum context length is 1000000 tokens."


@pytest.mark.parametrize(
    ("script", "reason", "has_error"),
    [
        (
            [AiContextWindowError(), text_result(HANDOFF), text_result("Done.")],
            "provider_context_overflow",
            True,
        ),
        (
            [_reasoning_only("Hmm. " * 40), text_result(HANDOFF), text_result("Done.")],
            "output_limit",
            True,
        ),
    ],
)
def test_every_trigger_goes_through_the_one_recovery_path(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    script: list[Any],
    reason: str,
    has_error: bool,
) -> None:
    calls: list[tuple[str | None, bool]] = []
    original = agent_service_module.AgentService._recover_by_compaction

    def spy(self: Any, turn: Any, state: Any, due: Any, *, step: int) -> Any:
        calls.append((due.reason if due is not None else None, due is not None))
        return original(self, turn, state, due, step=step)

    monkeypatch.setattr(agent_service_module.AgentService, "_recover_by_compaction", spy)
    client.app.state.agent_chat_generator = ScriptedChatGenerator(script)
    body = _send(client, _conversation(client), "Hello.")
    assert body["run"]["status"] == "completed"
    assert calls == [(reason, has_error)]


def test_the_threshold_uses_the_same_recovery_path_without_an_error(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []
    original = agent_service_module.AgentService._recover_by_compaction

    def spy(self: Any, turn: Any, state: Any, due: Any, *, step: int) -> Any:
        calls.append(due)
        return original(self, turn, state, due, step=step)

    async def always_due(*args: Any, **kwargs: Any) -> bool:
        return not calls

    monkeypatch.setattr(agent_service_module.AgentService, "_recover_by_compaction", spy)
    monkeypatch.setattr(agent_service_module.AgentService, "_self_compaction_due", always_due)
    fake = ScriptedChatGenerator([text_result(HANDOFF), text_result("Done.")])
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    body = _send(client, conversation_id, "Hello.")
    assert body["run"]["status"] == "completed"
    assert calls == [None]
    # No failure, so no error entry and no provider error in the request.
    assert _errors(_entries(client, conversation_id)) == []
    assert "provider_error" not in json.dumps(fake.requests[0].messages)


def test_a_second_context_rejection_does_not_loop(client: TestClient) -> None:
    fake = ScriptedChatGenerator(
        [AiContextWindowError(), text_result(HANDOFF), AiContextWindowError()]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Hello.")
    assert body["run"]["status"] == "failed"
    assert body["error_code"] == "context_too_long"
    assert fake.calls == 3
    assert not fake.script


def test_the_tool_result_cap_is_derived_from_the_threshold() -> None:
    config = AgentRuntimeConfig()
    assert config.tool_result_max_chars(3.0) == int(75_000 * 0.25 * 3.0)
    smaller = AgentRuntimeConfig(compaction_threshold_tokens=40_000)
    assert smaller.tool_result_max_chars(3.0) == 30_000
    # A tiny threshold keeps a proportional cap: the floor never passes a
    # quarter of the threshold.
    tiny = AgentRuntimeConfig(compaction_threshold_tokens=1_000)
    assert tiny.tool_result_max_chars(3.0) == 750
    assert tiny.tool_result_max_chars(0.1) == 250
    # A parallel batch shares one step's budget.
    assert config.tool_result_max_chars(3.0, share=3) == int(75_000 * 0.25 * 3.0) // 3
    assert not hasattr(config, "max_tool_result_chars")
    assert not hasattr(config, "context_window_tokens")


def test_context_below_the_threshold_is_never_trimmed(client: TestClient) -> None:
    """No per-request ladder: a large message under the threshold goes out whole."""
    message = "BEGIN " + "archive-line " * 2_350 + "END"
    fake = FakeChatGenerator.from_texts("Read it all.")
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), message)
    assert body["run"]["status"] == "completed"
    sent = json.dumps(fake.requests[0].messages, ensure_ascii=False)
    assert message in sent
    assert not [
        entry
        for entry in body["entries"]
        if entry["kind"] == "ui.notice"
        and entry["data"].get("reason") == "context_budget_truncated"
    ]


# --- retries after streaming ------------------------------------------------------


def _overloaded() -> AiProviderError:
    return AiProviderError(
        "HTTP 503: Server Overloaded",
        status_code=503,
        retryable=True,
        provider_request_id="req-503",
        provider_error_type="server_error",
        provider_error_message="Server Overloaded",
    )


def test_partial_stream_then_failure_is_discarded_and_retried(client: TestClient) -> None:
    fake = ScriptedChatGenerator(
        [("partial", "Half an ans", _overloaded()), text_result("A whole answer.")]
    )
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    events = _stream(client, conversation_id, "Answer, please.")
    retry = next(data for name, data in events if name == "step_retry")
    assert retry == {
        "kind": "reconnect",
        "reason": "provider_overloaded",
        "retry": 1,
        "max_retries": 3,
        "delay_s": 0.0,
        "discarded": True,
        "provider": retry["provider"],
    }
    assert retry["provider"]["status_code"] == 503
    assert retry["provider"]["message"] == "Server Overloaded"
    assert events[-1][1]["status"] == "completed"
    # The retried request tells the agent what failed, in the provider's words.
    trailing = fake.requests[1].messages[-1]["content"]
    assert "<provider_error" in trailing
    assert "Server Overloaded" in trailing
    # Only the whole answer is stored; the partial text never is.
    entries = _entries(client, conversation_id)
    texts = json.dumps([entry["model"] for entry in entries], ensure_ascii=False)
    assert "A whole answer." in texts
    assert "Half an ans" not in texts


def test_a_problem_only_root_can_fix_is_not_retried(client: TestClient) -> None:
    balance = AiProviderError(
        "HTTP 402: Insufficient Balance",
        status_code=402,
        provider_error_type="unknown_error",
        provider_error_message="Insufficient Balance",
        provider_request_id="req-402",
    )
    fake = ScriptedChatGenerator([balance])
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    body = _send(client, conversation_id, "Hello.")
    assert fake.calls == 1
    assert body["run"]["status"] == "failed"
    assert body["error_code"] == "provider_insufficient_balance"
    stored = body["assistant_entry"]["data"]["error"]
    assert "run out of credit" in stored["detail"]
    assert stored["provider"] == {
        "category": "provider_insufficient_balance",
        "status_code": 402,
        "error_type": "unknown_error",
        "message": "Insufficient Balance",
        "request_id": "req-402",
        "model": stored["provider"]["model"],
        "attempt": 1,
        "max_attempts": 4,
    }
    # The details survive a reload.
    reloaded = [
        entry for entry in _entries(client, conversation_id) if entry["kind"] == "pi.assistant"
    ]
    assert reloaded[-1]["data"]["error"]["provider"]["status_code"] == 402
