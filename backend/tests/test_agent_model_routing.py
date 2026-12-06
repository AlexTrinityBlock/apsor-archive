"""Assignment-driven model selection, pinning, and the escalation ladder.

Every provider call is a deterministic fake built by a recording factory; the
suite never reaches a real endpoint. Assignments are written through the root
API with the provider probe seam, exactly as an operator would write them.
"""

import json
from typing import Any

from fastapi.testclient import TestClient

from app.infrastructure.ai.probe import ProbeOutcome
from app.infrastructure.ai.runtime import AiRuntime
from app.module.agent.protocol.chat_generator_protocol import ChatGeneratorProtocol
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from tests.conftest import UserClient


class FakeProviderProbe:
    """Deterministic probe so an assignment save never calls a provider."""

    async def probe(
        self,
        config: ProviderConfig,
        *,
        model: str,
        reasoning_effort: str | None,
    ) -> ProbeOutcome:
        del config, model, reasoning_effort
        return ProbeOutcome(
            ok=True,
            latency_ms=2,
            resolved_model="ok",
            usage={"input_tokens": 1, "output_tokens": 1},
            detail=None,
        )


class RecordingBuilder:
    """Return one scripted fake per model string and record every build."""

    def __init__(self, generators: dict[str, FakeChatGenerator]) -> None:
        self.generators = generators
        self.built_models: list[str] = []
        self.configs: list[ProviderConfig] = []

    def build_text_generator(self, config: ProviderConfig) -> ChatGeneratorProtocol:
        model = config.model or ""
        self.built_models.append(model)
        self.configs.append(config)
        generator = self.generators.get(model)
        if generator is None:
            generator = FakeChatGenerator.from_texts(f"No generator for {model}.")
            self.generators[model] = generator
        return generator


def _create_chat_row(
    client: TestClient,
    *,
    label: str,
    model: str,
    provider: str,
    base_url: str,
    effort: str | None = None,
    api_key: str = "sk-routing-key-1234",
) -> int:
    response = client.post(
        "/api/v1/settings/providers/chat",
        json={
            "provider": provider,
            "label": label,
            "model": model,
            "reasoning_effort": effort,
            "base_url": base_url,
            "api_key": api_key,
            "activate": True,
        },
    )
    assert response.status_code == 200, response.text
    chat = next(
        group
        for group in response.json()["capabilities"]
        if group["capability"] == "chat"
    )
    return int(next(item["id"] for item in chat["providers"] if item["label"] == label))


def _assign(
    client: TestClient,
    user_id: int,
    row_id: int,
    *,
    threshold: int | None = None,
) -> None:
    response = client.put(
        f"/api/v1/model-assignments/{user_id}",
        json={
            "chat_provider_config_id": row_id,
            "aux_provider_config_id": row_id,
            "compaction_threshold_tokens": threshold,
        },
    )
    assert response.status_code == 200, response.text


def _new_conversation(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/v1/agent/conversations", json={"title": "Routing"})
    assert response.status_code == 201, response.text
    return response.json()


def _send(client: TestClient, conversation_id: int, content: str = "Hello.") -> Any:
    return client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )


def _install_builder(client: TestClient, builder: RecordingBuilder) -> None:
    runtime = client.app.state.ai_runtime
    assert isinstance(runtime, AiRuntime)
    runtime.builder = builder


def _notices(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in body["entries"] if entry["kind"] == "ui.notice"]


def test_primary_assignment_is_used_instead_of_the_runtime_default(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """The assigned endpoint supplies the model, not ``runtime.chat_config``."""
    client.app.state.provider_probe = FakeProviderProbe()
    _create_chat_row(
        client,
        label="deployment default",
        model="deepseek-flash",
        provider="deepseek",
        base_url="https://api.deepseek.com",
    )
    row_id = _create_chat_row(
        client,
        label="primary",
        model="claude-haiku-5-5",
        provider="deepseek",
        base_url="https://api.deepseek.com",
        effort="high",
    )
    _assign(client, root_account.user_id, row_id)
    runtime = client.app.state.ai_runtime
    assert runtime.chat_config.model != "claude-haiku-5-5"

    haiku = FakeChatGenerator.from_texts("Assigned answer.")
    builder = RecordingBuilder({"claude-haiku-5-5": haiku})
    _install_builder(client, builder)

    conversation = _new_conversation(client)
    builder.built_models.clear()
    assert conversation["model"] == "claude-haiku-5-5"
    assert conversation["provider"] == "deepseek"

    turn = _send(client, int(conversation["id"]))
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Assigned answer."
    assert builder.built_models == ["claude-haiku-5-5"]
    assert haiku.requests[0].model == "claude-haiku-5-5"
    assert builder.configs[-1].reasoning_effort == "high"
    assert not _notices(body)


def test_unknown_model_is_pinned_without_escalation(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """An unknown primary has ``tier=None``: it never escalates."""
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_chat_row(
        client,
        label="primary",
        model="totally-unknown-model",
        provider="anthropic",
        base_url="https://api.anthropic.com",
    )
    _assign(client, root_account.user_id, row_id)
    pinned = FakeChatGenerator(
        [text_result("Pinned refusal.", finish_reason="refusal")]
    )
    builder = RecordingBuilder({"totally-unknown-model": pinned})
    _install_builder(client, builder)

    conversation = _new_conversation(client)
    builder.built_models.clear()
    turn = _send(client, int(conversation["id"]))
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Pinned refusal."
    assert builder.built_models == ["totally-unknown-model"]
    assert len(pinned.requests) == 1
    assert not _notices(body)


def test_refusal_escalates_once_to_the_next_catalog_tier(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """One refusal swaps to the next tier on the same row and notices it."""
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_chat_row(
        client,
        label="primary",
        model="claude-haiku-5-5",
        provider="anthropic",
        base_url="https://api.anthropic.com",
    )
    _assign(client, root_account.user_id, row_id)
    haiku = FakeChatGenerator(
        [text_result("I cannot help with that.", finish_reason="refusal")]
    )
    sonnet = FakeChatGenerator.from_texts("Escalated answer.")
    builder = RecordingBuilder(
        {"claude-haiku-5-5": haiku, "claude-sonnet-5-5": sonnet}
    )
    _install_builder(client, builder)

    conversation = _new_conversation(client)
    builder.built_models.clear()
    turn = _send(client, int(conversation["id"]))
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Escalated answer."
    assert builder.built_models == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    assert haiku.requests[0].model == "claude-haiku-5-5"
    assert sonnet.requests[0].model == "claude-sonnet-5-5"
    notices = _notices(body)
    assert len(notices) == 1
    assert notices[0]["data"] == {
        "reason": "refusal",
        "from_model": "claude-haiku-5-5",
        "to_model": "claude-sonnet-5-5",
    }


def test_escalated_reply_records_the_endpoint_and_model_that_served_it(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """The stored reply names the escalated model, so the next measure of the
    primary model never reuses its reported input count as a baseline."""
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_chat_row(
        client,
        label="primary",
        model="claude-haiku-5-5",
        provider="anthropic",
        base_url="https://api.anthropic.com",
    )
    _assign(client, root_account.user_id, row_id)
    haiku = FakeChatGenerator(
        [
            text_result("I cannot help with that.", finish_reason="refusal"),
            text_result("Second turn."),
        ]
    )
    sonnet = FakeChatGenerator.from_texts("Escalated answer.")
    _install_builder(
        client, RecordingBuilder({"claude-haiku-5-5": haiku, "claude-sonnet-5-5": sonnet})
    )

    conversation = _new_conversation(client)
    first = _send(client, int(conversation["id"]))
    assert first.status_code == 200, first.text
    second = _send(client, int(conversation["id"]), "Again.")
    assert second.status_code == 200, second.text

    rows = (
        client.get(f"/api/v1/agent/conversations/{conversation['id']}")
        .json()["entries"]
    )
    served = [
        entry["data"]["served_by"]
        for entry in rows
        if entry["kind"] == "pi.assistant" and "served_by" in (entry.get("data") or {})
    ]
    endpoint = f"primary_primary:row={row_id}:anthropic"
    assert served == [
        {"endpoint": endpoint, "model": "claude-sonnet-5-5"},
        {"endpoint": endpoint, "model": "claude-haiku-5-5"},
    ]


def test_top_tier_primary_has_no_escalation_target(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """A frontier primary is legal, pinned, and never escalates."""
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_chat_row(
        client,
        label="primary",
        model="claude-fable-5-2",
        provider="anthropic",
        base_url="https://api.anthropic.com",
    )
    _assign(client, root_account.user_id, row_id)
    fable = FakeChatGenerator(
        [text_result("Frontier refusal.", finish_reason="refusal")]
    )
    builder = RecordingBuilder({"claude-fable-5-2": fable})
    _install_builder(client, builder)

    conversation = _new_conversation(client)
    builder.built_models.clear()
    turn = _send(client, int(conversation["id"]))
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Frontier refusal."
    assert builder.built_models == ["claude-fable-5-2"]
    assert len(fable.requests) == 1
    assert not _notices(body)


def test_account_threshold_compacts_and_never_trims_the_message(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """The account's threshold is the only context limit: it compacts, never trims.

    A long message past a tiny threshold starts a self-compaction; the message
    itself reaches the model whole, with no truncation notice.
    """
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_chat_row(
        client,
        label="primary",
        model="claude-haiku-5-5",
        provider="anthropic",
        base_url="https://api.anthropic.com",
    )
    _assign(
        client,
        root_account.user_id,
        row_id,
        threshold=1_000,
    )
    fake = FakeChatGenerator.from_texts(
        "Handoff: the person sent one long message; answer it next.",
        "Budgeted answer.",
    )
    builder = RecordingBuilder({"claude-haiku-5-5": fake})
    _install_builder(client, builder)

    conversation = _new_conversation(client)
    builder.built_models.clear()
    turn = _send(client, int(conversation["id"]), "BEGIN " + "q" * 31_900)
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Budgeted answer."
    assert not [
        notice
        for notice in _notices(body)
        if notice["data"].get("reason") == "context_budget_truncated"
    ]
    final = json.dumps(fake.requests[-1].messages, ensure_ascii=False)
    assert "BEGIN " + "q" * 31_900 in final


def test_anthropic_is_an_accepted_conversation_provider(client: TestClient) -> None:
    """The transcript provider literal accepts the native Anthropic adapter."""
    response = client.post(
        "/api/v1/agent/conversations",
        json={"provider": "anthropic", "model": "claude-haiku-5-5"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["provider"] == "anthropic"
    assert body["model"] == "claude-haiku-5-5"


def test_missing_assignment_is_a_configuration_error(client: TestClient) -> None:
    """No assignment is 409 ``model_not_assigned`` before the stream starts."""
    conversation = _new_conversation(client)
    turn = _send(client, int(conversation["id"]))
    assert turn.status_code == 409, turn.text
    assert turn.json()["error"] == "model_not_assigned"


def test_inactive_endpoint_is_a_provider_configuration_error(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """Deactivating the assigned row becomes 409 ``provider_inactive``."""
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_chat_row(
        client,
        label="primary",
        model="claude-haiku-5-5",
        provider="anthropic",
        base_url="https://api.anthropic.com",
    )
    _assign(client, root_account.user_id, row_id)
    deactivated = client.post(
        f"/api/v1/settings/providers/chat/{row_id}/deactivate"
    )
    assert deactivated.status_code == 200, deactivated.text

    conversation = _new_conversation(client)
    turn = _send(client, int(conversation["id"]))
    assert turn.status_code == 409, turn.text
    assert turn.json()["error"] == "provider_inactive"


def test_settings_round_trip_has_no_removed_limits(client: TestClient) -> None:
    """The settings surface has no context window, output, or template fields."""
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    for removed in (
        "context_window_tokens",
        "max_tool_result_chars",
        "compaction_prompt",
        "compaction_max_output_tokens",
        "agent_max_output_tokens",
    ):
        assert removed not in defaults
    assert defaults["model_escalation_enabled"] is True

    updated = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "model_escalation_enabled": False},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()["config"]
    assert body["model_escalation_enabled"] is False
    rejected = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "agent_max_output_tokens": 32_000},
    )
    assert rejected.status_code == 400, rejected.text

    reset = client.post("/api/v1/agent/settings/reset")
    assert reset.status_code == 200, reset.text
    assert reset.json()["config"] == defaults
