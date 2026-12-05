"""Per-account backup chat endpoints: resolution, failover, and the save gate.

Every provider call is offline: resolver tests use a recording builder, the
failover tests drive the real DeepSeek/Anthropic clients through
``httpx.MockTransport``, and the API tests install a fake probe. No test opens
a socket to a provider.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.ai import anthropic_client, deepseek_client, http_deadline
from app.infrastructure.ai.anthropic_client import AnthropicClient
from app.infrastructure.ai.deepseek_client import DeepSeekClient, NullTextGenerator
from app.infrastructure.ai.fallbacks import FallbackTextGenerator, FallbackVisionExtractor
from app.infrastructure.ai.probe import ProbeOutcome
from app.infrastructure.ai.user_models import (
    ChatAssignment,
    SlotValues,
    backup_values,
    build_user_text_generator,
    slot_endpoints,
)
from app.module.agent.dependencies import AgentModelPlan
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiProviderError,
    VisionExtractionError,
)
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from tests.conftest import UserClient
from tests.test_model_assignments import _create_chat_row, _payload

PRIMARY_HOST = "primary.example.com"
BACKUP_HOST = "backup.example.com"

# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


class _RecordingBuilder:
    def __init__(self) -> None:
        self.configs: list[ProviderConfig] = []

    def build_text_generator(self, config: ProviderConfig) -> object:
        self.configs.append(config)
        return SimpleNamespace(configured=True, model_name=config.model, row=config.row_id)


def _config(
    row_id: int | None,
    *,
    provider: str = "deepseek",
    api_key: str | None = "secret",
    enabled: bool = True,
    source: str = "database",
) -> ProviderConfig:
    return ProviderConfig(
        capability="chat",
        provider=provider,
        label=f"row-{row_id}",
        model="row-default",
        base_url="https://api.example.com",
        api_key=api_key,
        dimension=None,
        enabled=enabled,
        source=source,  # type: ignore[arg-type]
        row_id=row_id,
    )


def _runtime(*chain: ProviderConfig) -> Any:
    return SimpleNamespace(chat_chain=tuple(chain), builder=_RecordingBuilder(), reporter=None)


def _assignment(**overrides: Any) -> ChatAssignment:
    values: dict[str, Any] = {
        "user_id": 42,
        "provider_config_id": 1,
        "model": "primary-model",
        "reasoning_effort": "high",
        "aux_provider_config_id": None,
        "aux_model": None,
        "aux_reasoning_effort": "low",
        "context_window_tokens": None,
        "compaction_threshold_tokens": None,
    }
    values.update(overrides)
    return ChatAssignment(**values)


def test_no_backup_keeps_the_single_endpoint() -> None:
    runtime = _runtime(_config(1))
    built = build_user_text_generator(runtime, _assignment(), slot="primary")
    assert not isinstance(built.generator, FallbackTextGenerator)
    assert built.provider_config_id == 1
    assert built.backup_provider_config_id is None
    assert backup_values(_assignment(), "primary") is None


def test_usable_backup_builds_a_primary_then_backup_chain() -> None:
    runtime = _runtime(_config(1), _config(2, provider="anthropic"))
    assignment = _assignment(
        backup_provider_config_id=2,
        backup_model="backup-model",
        backup_reasoning_effort="medium",
    )
    built = build_user_text_generator(runtime, assignment, slot="primary")
    assert isinstance(built.generator, FallbackTextGenerator)
    assert built.model == "primary-model"
    assert built.provider == "deepseek"
    assert built.provider_config_id == 1
    assert built.backup_model == "backup-model"
    assert built.backup_provider == "anthropic"
    assert built.backup_provider_config_id == 2
    assert [(c.row_id, c.model, c.reasoning_effort) for c in runtime.builder.configs] == [
        (1, "primary-model", "high"),
        (2, "backup-model", "medium"),
    ]


def test_unusable_primary_is_served_by_the_backup() -> None:
    runtime = _runtime(_config(1, enabled=False), _config(2))
    assignment = _assignment(backup_provider_config_id=2, backup_model="backup-model")
    built = build_user_text_generator(runtime, assignment, slot="primary")
    assert not isinstance(built.generator, (FallbackTextGenerator, NullTextGenerator))
    assert built.provider_config_id == 2
    assert built.model == "backup-model"


def test_unusable_backup_leaves_the_primary_alone() -> None:
    runtime = _runtime(_config(1), _config(2, api_key=None))
    assignment = _assignment(backup_provider_config_id=2, backup_model="backup-model")
    built = build_user_text_generator(runtime, assignment, slot="primary")
    assert not isinstance(built.generator, FallbackTextGenerator)
    assert built.provider_config_id == 1
    assert [c.row_id for c in runtime.builder.configs] == [1]


def test_no_usable_endpoint_is_null_and_never_uses_the_environment() -> None:
    environment = _config(None, source="environment", api_key="deployment-key")
    runtime = _runtime(environment)
    assignment = _assignment(backup_provider_config_id=2, backup_model="backup-model")
    built = build_user_text_generator(runtime, assignment, slot="primary")
    assert isinstance(built.generator, NullTextGenerator)
    assert built.provider == "none"
    assert runtime.builder.configs == []


def test_auxiliary_inherits_the_primary_backup_only_while_inheriting() -> None:
    assignment = _assignment(backup_provider_config_id=2, backup_model="backup-model")
    inherited = backup_values(assignment, "auxiliary")
    assert inherited == SlotValues(row_id=2, model="backup-model", effort="low", inherited=True)

    explicit_aux = replace(assignment, aux_provider_config_id=3, aux_model="aux-model")
    assert backup_values(explicit_aux, "auxiliary") is None

    own_backup = replace(
        assignment,
        aux_backup_provider_config_id=4,
        aux_backup_model="aux-backup",
        aux_backup_reasoning_effort="minimal",
    )
    assert backup_values(own_backup, "auxiliary") == SlotValues(
        row_id=4, model="aux-backup", effort="minimal"
    )

    runtime = _runtime(_config(1), _config(2))
    endpoints = slot_endpoints(runtime, assignment, slot="auxiliary")
    assert [(c.row_id, c.model, c.reasoning_effort) for c in endpoints] == [
        (1, "primary-model", "low"),
        (2, "backup-model", "low"),
    ]


# ---------------------------------------------------------------------------
# Failover through the real clients
# ---------------------------------------------------------------------------


def _install(monkeypatch: pytest.MonkeyPatch, handler: Callable[..., Any]) -> None:
    real_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(deepseek_client.httpx, "AsyncClient", factory)


def _deepseek(host: str, model: str) -> DeepSeekClient:
    return DeepSeekClient(
        api_key=f"sk-{host}",
        base_url=f"https://{host}",
        model=model,
        timeout_seconds=5.0,
        max_tokens=256,
        chat_max_tokens=512,
        temperature=0.2,
    )


def _chain() -> FallbackTextGenerator:
    return FallbackTextGenerator(
        [
            ("primary_primary:row=1:deepseek", _deepseek(PRIMARY_HOST, "primary-model")),
            ("primary_backup:row=2:deepseek", _deepseek(BACKUP_HOST, "backup-model")),
        ],
        log_context={"user_id": 42, "slot": "primary"},
    )


def _ok_completion(model: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [{"message": {"content": "from backup"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        },
    )


def _ok_stream() -> httpx.Response:
    body = (
        'data: {"choices":[{"delta":{"content":"from backup"}}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        "data: [DONE]\n\n"
    )
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)


class _Calls:
    def __init__(self) -> None:
        self.hosts: list[str] = []

    def count(self, host: str) -> int:
        return self.hosts.count(host)


def _primary_failure(kind: str) -> Callable[[httpx.Request], httpx.Response]:
    def fail(request: httpx.Request) -> httpx.Response:
        if kind == "timeout":
            raise httpx.ReadTimeout("read timed out", request=request)
        if kind == "connect":
            raise httpx.ConnectError("connection refused", request=request)
        if kind == "malformed":
            return httpx.Response(200, json={"unexpected": True})
        if kind == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.example.com"})
        status = int(kind)
        return httpx.Response(status, json={"error": {"message": f"failure {status}"}})

    return fail


@pytest.mark.parametrize(
    "kind",
    [
        "timeout",
        "connect",
        "malformed",
        "redirect",
        "400",
        "401",
        "403",
        "404",
        "429",
        "500",
        "503",
    ],
)
def test_text_primary_failure_switches_to_backup_without_retrying(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    calls = _Calls()
    fail = _primary_failure(kind)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.hosts.append(request.url.host)
        if request.url.host == PRIMARY_HOST:
            return fail(request)
        return _ok_completion("backup-model")

    _install(monkeypatch, handler)
    result = asyncio.run(_chain().complete_text("system", "user"))
    assert result.text == "from backup"
    # Immediate switch: the primary is tried exactly once.
    assert calls.count(PRIMARY_HOST) == 1
    assert calls.count(BACKUP_HOST) == 1


@pytest.mark.parametrize("kind", ["timeout", "401", "404", "429", "500"])
def test_streamed_chat_primary_failure_switches_before_output(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    calls = _Calls()
    fail = _primary_failure(kind)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.hosts.append(request.url.host)
        if request.url.host == PRIMARY_HOST:
            return fail(request)
        return _ok_stream()

    _install(monkeypatch, handler)
    deltas: list[str] = []

    async def on_delta(piece: str) -> None:
        deltas.append(piece)

    result = asyncio.run(
        _chain().complete_chat(
            [{"role": "user", "content": "hi"}],
            [],
            model="primary-model",
            stream=True,
            on_text_delta=on_delta,
        )
    )
    assert result.text == "from backup"
    assert deltas == ["from backup"]
    assert calls.count(PRIMARY_HOST) == 1
    assert calls.count(BACKUP_HOST) == 1


def test_truncated_tool_call_stream_switches_to_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    truncated = (
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1",'
        '"function":{"name":"search","arguments":"{\\"q\\": "}}]}}]}\n\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, text=truncated
            )
        return _ok_stream()

    _install(monkeypatch, handler)
    result = asyncio.run(
        _chain().complete_chat([{"role": "user", "content": "hi"}], [], stream=True)
    )
    assert result.text == "from backup"


class _BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
        raise httpx.ReadError("connection reset")


def test_no_switch_after_streamed_output(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _Calls()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.hosts.append(request.url.host)
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=_BrokenStream()
            )
        return _ok_stream()

    _install(monkeypatch, handler)
    deltas: list[str] = []

    async def on_delta(piece: str) -> None:
        deltas.append(piece)

    with pytest.raises(AiProviderError):
        asyncio.run(
            _chain().complete_chat(
                [{"role": "user", "content": "hi"}], [], stream=True, on_text_delta=on_delta
            )
        )
    assert deltas == ["partial"]
    assert calls.count(BACKUP_HOST) == 0


def test_context_window_error_is_not_failed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _Calls()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.hosts.append(request.url.host)
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(
                400,
                json={"error": {"message": "This model's maximum context length is 1000"}},
            )
        return _ok_stream()

    _install(monkeypatch, handler)
    with pytest.raises(AiContextWindowError):
        asyncio.run(_chain().complete_chat([{"role": "user", "content": "hi"}], [], stream=True))
    assert calls.count(BACKUP_HOST) == 0


def test_brief_completion_fails_over(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(500, json={"error": {"message": "down"}})
        return _ok_completion("backup-model")

    _install(monkeypatch, handler)
    result = asyncio.run(_chain().complete_brief("system", "user", max_tokens=32))
    assert result.text == "from backup"


def test_non_stream_total_deadline_trips_and_switches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deepseek_client, "non_stream_deadline", lambda _timeout: 0.05)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PRIMARY_HOST:
            # A queued request whose keep-alives never reach a read timeout.
            await asyncio.sleep(2)
        return _ok_completion("backup-model")

    _install(monkeypatch, handler)
    result = asyncio.run(_chain().complete_text("system", "user"))
    assert result.text == "from backup"


def test_stream_idle_watch_ignores_keepalives(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr(http_deadline.time, "monotonic", lambda: clock[0])
    watch = http_deadline.StreamIdleWatch(10.0)
    clock[0] = 105.0
    watch.check()
    watch.progress()
    clock[0] = 114.0
    watch.check()
    clock[0] = 116.0
    with pytest.raises(httpx.ReadTimeout):
        watch.check()


def test_keepalive_only_stream_times_out_and_switches(monkeypatch: pytest.MonkeyPatch) -> None:
    # A stream that only sends keep-alive comments must not hang the call.
    monkeypatch.setattr(
        deepseek_client,
        "StreamIdleWatch",
        lambda _timeout: _ExpiredWatch(),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=": keep-alive\n\n: keep-alive\n\n",
            )
        return _ok_stream()

    _install(monkeypatch, handler)
    result = asyncio.run(
        _chain().complete_chat([{"role": "user", "content": "hi"}], [], stream=True)
    )
    assert result.text == "from backup"


class _ExpiredWatch:
    def __init__(self) -> None:
        self.data_seen = False

    def progress(self) -> None:
        self.data_seen = True

    def check(self) -> None:
        if not self.data_seen:
            raise httpx.ReadTimeout("stream made no progress within the timeout")


def test_anthropic_non_2xx_switches_to_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(404, json={"type": "error", "error": {"type": "not_found_error"}})
        return _ok_completion("backup-model")

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        del args
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(anthropic_client.httpx, "AsyncClient", factory)
    primary = AnthropicClient(
        api_key="test-key",
        base_url=f"https://{PRIMARY_HOST}",
        model="claude-haiku-5-5",
        timeout_seconds=5.0,
        max_tokens=256,
        chat_max_tokens=512,
    )
    chain = FallbackTextGenerator(
        [("primary", primary), ("backup", _deepseek(BACKUP_HOST, "backup-model"))]
    )
    result = asyncio.run(chain.complete_text("system", "user"))
    assert result.text == "from backup"


def test_failover_log_names_account_slot_and_row_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PRIMARY_HOST:
            return httpx.Response(401, json={"error": {"message": "bad key"}})
        return _ok_completion("backup-model")

    _install(monkeypatch, handler)
    with caplog.at_level(logging.WARNING, logger="app.infrastructure.ai.fallbacks"):
        asyncio.run(_chain().complete_text("secret system prompt", "user"))
    lines = [r.getMessage() for r in caplog.records if "provider fallback" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    assert "user_id=42" in line
    assert "slot=primary" in line
    assert "row=1" in line
    assert "status=401" in line
    assert "error_class=AiProviderError" in line
    assert f"sk-{PRIMARY_HOST}" not in line
    assert "secret system prompt" not in line


# ---------------------------------------------------------------------------
# Vision and escalation keep the backup
# ---------------------------------------------------------------------------


class _FakeExtractor:
    configured = True

    def __init__(self, model_name: str, *, fail: bool) -> None:
        self.model_name = model_name
        self.fail = fail
        self.calls = 0

    async def extract(
        self, data: bytes, mime_type: str, *, system_prompt: str, mode: str = "image"
    ) -> VisionDocument:
        del data, mime_type, system_prompt, mode
        self.calls += 1
        if self.fail:
            raise VisionExtractionError("HTTP 503")
        return VisionDocument(
            text="seen",
            caption="",
            ocr_text="seen",
            title="t",
            summary="",
            document_type="other",
            tags=[],
            language="en",
        )


def test_vision_extraction_fails_over_to_the_backup() -> None:
    primary = _FakeExtractor("primary-vision", fail=True)
    backup = _FakeExtractor("backup-vision", fail=False)
    extractor = FallbackVisionExtractor([("primary", primary), ("backup", backup)])
    assert extractor.configured is True
    assert extractor.model_name == "primary-vision"
    document = asyncio.run(extractor.extract(b"x", "image/png", system_prompt="s"))
    assert document.text == "seen"
    assert (primary.calls, backup.calls) == (1, 1)


def test_escalated_client_keeps_the_backup_behind_it() -> None:
    runtime = _runtime(_config(1))
    backup = SimpleNamespace(configured=True, model_name="backup-model")
    plan = AgentModelPlan(
        runtime=runtime,
        endpoint=_config(1),
        effort=None,
        primary_model="deepseek-flash",
        escalation_model="deepseek-pro",
        backup=backup,  # type: ignore[arg-type]
        user_id=42,
    )
    escalated = plan.generator_for("deepseek-pro")
    assert isinstance(escalated, FallbackTextGenerator)
    assert runtime.builder.configs[0].model == "deepseek-pro"

    without_backup = replace(plan, backup=None)
    assert not isinstance(without_backup.generator_for("deepseek-pro"), FallbackTextGenerator)


# ---------------------------------------------------------------------------
# Assignment API and save gate
# ---------------------------------------------------------------------------


class _SelectiveProbe:
    """Probe fake that fails one endpoint row and records every candidate."""

    def __init__(self, *, failing_row: int | None = None) -> None:
        self.failing_row = failing_row
        self.calls: list[tuple[int | None, str, str | None]] = []

    async def probe(
        self, config: ProviderConfig, *, model: str, reasoning_effort: str | None
    ) -> ProbeOutcome:
        self.calls.append((config.row_id, model, reasoning_effort))
        if config.row_id == self.failing_row:
            return ProbeOutcome(
                ok=False, latency_ms=1, resolved_model=None, usage={}, detail="HTTP 401"
            )
        return ProbeOutcome(ok=True, latency_ms=1, resolved_model=model, usage={}, detail=None)


def _backup_columns(engine: Engine, user_id: int) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT chat_backup_provider_config_id, chat_backup_model, "
                    "chat_backup_reasoning_effort, aux_backup_provider_config_id, "
                    "aux_backup_model, aux_backup_reasoning_effort "
                    "FROM app_user WHERE id = :user_id"
                ),
                {"user_id": user_id},
            ).one()
        )


def test_backup_round_trip_probe_and_clear(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    probe = _SelectiveProbe()
    client.app.state.provider_probe = probe
    primary_id = _create_chat_row(client, label="primary")
    backup_id = _create_chat_row(client, label="backup")
    target: UserClient = user_client_factory()
    payload = {
        **_payload(primary_id, primary_id),
        "chat_backup_provider_config_id": backup_id,
        "chat_backup_model": "deepseek-pro",
        "chat_backup_reasoning_effort": " ",
        "aux_backup_provider_config_id": backup_id,
        "aux_backup_model": "deepseek-flash",
        "aux_backup_reasoning_effort": "low",
    }

    response = client.put(f"/api/v1/model-assignments/{target.user_id}", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chat_backup_provider_config_id"] == backup_id
    assert body["chat_backup_model"] == "deepseek-pro"
    # A blank effort is the explicit "omit", stored as the empty string.
    assert body["chat_backup_reasoning_effort"] == ""
    assert body["effective_chat_backup_effort"] is None
    assert body["chat_backup_provider_label"] == "backup"
    assert body["effective_chat_backup_model"] == "deepseek-pro"
    assert body["effective_aux_backup_model"] == "deepseek-flash"
    assert body["aux_backup_provider_label"] == "backup"
    assert "backup_unusable" not in body["warnings"]
    assert (backup_id, "deepseek-pro", None) in probe.calls
    assert (backup_id, "deepseek-flash", "low") in probe.calls
    assert _backup_columns(owner_engine, target.user_id) == (
        backup_id,
        "deepseek-pro",
        "",
        backup_id,
        "deepseek-flash",
        "low",
    )

    # An unchanged backup is not probed again.
    probe.calls.clear()
    again = client.put(f"/api/v1/model-assignments/{target.user_id}", json=payload)
    assert again.status_code == 200, again.text
    assert probe.calls == []

    # Omitting the backup clears it (PUT is a full replacement).
    cleared = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json=_payload(primary_id, primary_id),
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["chat_backup_provider_config_id"] is None
    assert _backup_columns(owner_engine, target.user_id) == (None,) * 6

    me = target.client.get("/api/v1/model-assignments/me")
    assert me.status_code == 200
    assert me.json()["effective_chat_backup_model"] is None


def test_failed_backup_probe_rejects_the_whole_write(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    backup_id = _create_chat_row(client, label="backup")
    client.app.state.provider_probe = _SelectiveProbe(failing_row=backup_id)
    target: UserClient = user_client_factory()
    payload = {
        **_payload(primary_id, primary_id),
        "chat_backup_provider_config_id": backup_id,
        "chat_backup_model": "deepseek-pro",
    }
    response = client.put(f"/api/v1/model-assignments/{target.user_id}", json=payload)
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "model_probe_failed"
    assert "primary_backup" in response.json()["detail"]
    assert _backup_columns(owner_engine, target.user_id) == (None,) * 6
    with owner_engine.connect() as connection:
        stored = connection.execute(
            text("SELECT chat_provider_config_id FROM app_user WHERE id = :id"),
            {"id": target.user_id},
        ).scalar_one()
    assert stored is None


def test_half_backup_pair_and_unusable_backup_are_rejected(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    client.app.state.provider_probe = _SelectiveProbe()
    primary_id = _create_chat_row(client, label="primary")
    inactive_id = _create_chat_row(client, label="inactive", activate=False)
    target: UserClient = user_client_factory()

    # A backup model needs an endpoint; an endpoint alone uses its own model.
    half = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json={**_payload(primary_id, primary_id), "chat_backup_model": "deepseek-pro"},
    )
    assert half.status_code == 422, half.text
    assert half.json()["error"] == "invalid_model_assignment"

    inactive = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json={
            **_payload(primary_id, primary_id),
            "aux_backup_provider_config_id": inactive_id,
            "aux_backup_model": "deepseek-flash",
        },
    )
    assert inactive.status_code == 422, inactive.text
    assert inactive.json()["error"] == "invalid_model_assignment"
    assert "auxiliary_backup" in inactive.json()["detail"]


def test_reset_clears_the_backups(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    client.app.state.provider_probe = _SelectiveProbe()
    primary_id = _create_chat_row(client, label="primary")
    target: UserClient = user_client_factory()
    saved = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json={
            **_payload(primary_id, primary_id),
            "chat_backup_provider_config_id": primary_id,
            "chat_backup_model": "deepseek-pro",
        },
    )
    assert saved.status_code == 200, saved.text
    reset = client.delete(f"/api/v1/model-assignments/{target.user_id}")
    assert reset.status_code == 200, reset.text
    assert _backup_columns(owner_engine, target.user_id) == (None,) * 6


def test_backup_columns_have_set_null_foreign_keys(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT conname, confdeltype FROM pg_constraint "
                "WHERE conrelid = 'app_user'::regclass AND contype = 'f' "
                "AND conname LIKE '%backup%' ORDER BY conname"
            )
        ).all()
    assert [(name, action) for name, action in rows] == [
        ("fk_app_user_aux_backup_provider_config_id_chat_provider_config", "n"),
        ("fk_app_user_chat_backup_provider_config_id_chat_provider_config", "n"),
    ]
