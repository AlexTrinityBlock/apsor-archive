"""Root assignment API: endpoint-only slots, validation, inheritance, reset.

An account names AI endpoints by row id and nothing else: the model, the
reasoning effort, and the key always come from the endpoint row. Every provider
call is a deterministic fake installed on ``app.state``; the suite never
reaches a real endpoint and uses the migrated disposable database.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.ai.deepseek_client import NullTextGenerator
from app.infrastructure.ai.probe import ProbeOutcome
from app.infrastructure.ai.user_models import (
    ChatAssignment,
    SlotValues,
    backup_values,
    build_user_text_generator,
    endpoint_effort,
    resolve_endpoint,
    slot_values,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from tests.conftest import UserClient


class FakeProviderProbe:
    """Deterministic probe that records every candidate it was asked to test."""

    def __init__(self, *, ok: bool = True, detail: str | None = None) -> None:
        self.ok = ok
        self.detail = detail
        self.calls: list[tuple[int | None, str, str | None]] = []

    async def probe(
        self,
        config: ProviderConfig,
        *,
        model: str,
        reasoning_effort: str | None,
    ) -> ProbeOutcome:
        self.calls.append((config.row_id, model, reasoning_effort))
        if not self.ok:
            return ProbeOutcome(
                ok=False,
                latency_ms=3,
                resolved_model=None,
                usage={},
                detail=self.detail or "the provider rejected the request",
            )
        return ProbeOutcome(
            ok=True,
            latency_ms=7,
            resolved_model=model,
            usage={"input_tokens": 5, "output_tokens": 1},
            detail=None,
        )


def _create_chat_row(
    client: TestClient,
    *,
    label: str,
    model: str = "deepseek-flash",
    effort: str | None = "high",
    api_key: str | None = "sk-assignment-key-1234",
    provider: str = "deepseek",
    base_url: str | None = "https://api.deepseek.com",
    activate: bool = True,
) -> int:
    body: dict[str, Any] = {
        "provider": provider,
        "label": label,
        "model": model,
        "base_url": base_url,
        "reasoning_effort": effort,
        "activate": activate,
    }
    if api_key is not None:
        body["api_key"] = api_key
    response = client.post("/api/v1/settings/providers/chat", json=body)
    assert response.status_code == 200, response.text
    chat = next(
        group
        for group in response.json()["capabilities"]
        if group["capability"] == "chat"
    )
    return int(next(item["id"] for item in chat["providers"] if item["label"] == label))


def _insert_raw_row(
    engine: Engine,
    *,
    label: str,
    provider: str = "openai-compatible",
    model: str = "local-model",
    is_active: bool = True,
) -> int:
    """Insert a chat row directly (no save test), e.g. a keyless legacy row."""
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.user_role', 'root', true)"))
        return int(
            connection.execute(
                text(
                    "INSERT INTO chat_provider_config "
                    "(provider, label, model, base_url, is_active, priority) "
                    "VALUES (:provider, :label, :model, 'https://gateway.example.com', "
                    ":active, 50) RETURNING id"
                ),
                {
                    "provider": provider,
                    "label": label,
                    "model": model,
                    "active": is_active,
                },
            ).scalar_one()
        )


def _clear_verified(engine: Engine, row_id: int) -> None:
    """Make a row look like one saved before endpoint saves were tested."""
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.user_role', 'root', true)"))
        connection.execute(
            text("UPDATE chat_provider_config SET verified_at = NULL WHERE id = :id"),
            {"id": row_id},
        )


def _verified_at(engine: Engine, row_id: int) -> Any:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT verified_at FROM chat_provider_config WHERE id = :id"),
            {"id": row_id},
        ).scalar_one()


def _payload(
    primary_id: int,
    auxiliary_id: int | None = None,
    *,
    primary_backup_id: int | None = None,
    auxiliary_backup_id: int | None = None,
    window: int | None = None,
    threshold: int | None = None,
) -> dict[str, Any]:
    return {
        "chat_provider_config_id": primary_id,
        "aux_provider_config_id": auxiliary_id,
        "chat_backup_provider_config_id": primary_backup_id,
        "aux_backup_provider_config_id": auxiliary_backup_id,
        "context_window_tokens": window,
        "compaction_threshold_tokens": threshold,
    }


def _stored_assignment(engine: Engine, user_id: int) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT chat_provider_config_id, aux_provider_config_id, "
                    "chat_backup_provider_config_id, aux_backup_provider_config_id, "
                    "chat_context_window_tokens, chat_compaction_threshold_tokens "
                    "FROM app_user WHERE id = :user_id"
                ),
                {"user_id": user_id},
            ).one()
        )


def test_non_root_cannot_write_but_can_read_me(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    member: UserClient = user_client_factory()

    writes = (
        member.client.put(
            f"/api/v1/model-assignments/{member.user_id}",
            json=_payload(primary_id),
        ),
        member.client.delete(f"/api/v1/model-assignments/{member.user_id}"),
        member.client.get("/api/v1/model-assignments"),
        member.client.get("/api/v1/chat-endpoints"),
        member.client.get("/api/v1/model-catalog"),
        member.client.get("/api/v1/model-catalog/reasoning-efforts"),
    )
    for response in writes:
        assert response.status_code == 403, response.text
        assert response.json()["error"] == "forbidden"

    me = member.client.get("/api/v1/model-assignments/me")
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["user_id"] == member.user_id
    assert body["source"] == "unassigned"
    assert body["chat_provider_config_id"] is None
    assert "chat_model" not in body
    assert "aux_reasoning_effort" not in body


@pytest.mark.parametrize(
    "field",
    [
        "chat_model",
        "chat_reasoning_effort",
        "aux_model",
        "aux_reasoning_effort",
        "chat_backup_model",
        "chat_backup_reasoning_effort",
        "aux_backup_model",
        "aux_backup_reasoning_effort",
        "api_key",
    ],
)
def test_old_per_account_fields_are_rejected(
    client: TestClient,
    user_client_factory: Any,
    field: str,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    target: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json={**_payload(primary_id), field: "x"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"


def test_assignment_uses_the_endpoint_model_and_effort(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    primary_id = _create_chat_row(client, label="primary", effort="max")
    auxiliary_id = _create_chat_row(
        client, label="auxiliary", model="my-gateway-model", effort=None,
        provider="openai-compatible", base_url="https://llm.example.com/v1",
    )
    probe.calls.clear()
    target: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json=_payload(primary_id, auxiliary_id),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["effective_chat_model"] == "deepseek-flash"
    assert body["effective_chat_effort"] == "max"
    assert body["effective_aux_model"] == "my-gateway-model"
    assert body["effective_aux_effort"] is None
    assert body["chat_provider_label"] == "primary"
    assert body["aux_provider_label"] == "auxiliary"
    assert body["aux_inherited"] is False
    assert body["source"] == "account"
    assert body["degraded_reason"] is None
    assert "unknown_model" in body["warnings"]
    # Both endpoints passed their save-time test; no provider is called again.
    assert probe.calls == []
    assert _stored_assignment(owner_engine, target.user_id) == (
        primary_id, auxiliary_id, None, None, None, None,
    )


def test_editing_an_endpoint_changes_every_assigned_account(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    primary_id = _create_chat_row(client, label="shared", effort="high")
    first: UserClient = user_client_factory()
    second: UserClient = user_client_factory()
    for account in (first, second):
        saved = client.put(
            f"/api/v1/model-assignments/{account.user_id}", json=_payload(primary_id)
        )
        assert saved.status_code == 200, saved.text

    edited = client.put(
        f"/api/v1/settings/providers/chat/{primary_id}",
        json={
            "provider": "deepseek",
            "label": "shared",
            "model": "deepseek-v4-pro",
            "base_url": "https://api.deepseek.com",
            "reasoning_effort": "max",
        },
    )
    assert edited.status_code == 200, edited.text

    for account in (first, second):
        me = account.client.get("/api/v1/model-assignments/me").json()
        assert me["effective_chat_model"] == "deepseek-v4-pro"
        assert me["effective_chat_effort"] == "max"
        assert me["effective_aux_model"] == "deepseek-v4-pro"
        assert me["effective_aux_effort"] == "max"


def test_primary_slot_is_required(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    target: UserClient = user_client_factory()
    payload = _payload(1)
    payload.pop("chat_provider_config_id")

    response = client.put(f"/api/v1/model-assignments/{target.user_id}", json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"


def test_inactive_disabled_keyless_and_missing_endpoints_are_rejected(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    active_id = _create_chat_row(client, label="active")
    inactive_id = _create_chat_row(client, label="inactive", activate=False)
    disabled = client.post(
        "/api/v1/settings/providers/chat",
        json={"provider": "none", "label": "disabled", "model": "none", "activate": True},
    )
    assert disabled.status_code == 200, disabled.text
    disabled_id = next(
        item["id"]
        for group in disabled.json()["capabilities"]
        if group["capability"] == "chat"
        for item in group["providers"]
        if item["label"] == "disabled"
    )
    keyless_id = _insert_raw_row(owner_engine, label="keyless")
    target: UserClient = user_client_factory()
    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    url = f"/api/v1/model-assignments/{target.user_id}"

    cases = (
        (_payload(inactive_id), "primary"),
        (_payload(active_id, disabled_id), "auxiliary"),
        (_payload(active_id, keyless_id), "auxiliary"),
        (_payload(active_id, primary_backup_id=999_999), "primary_backup"),
        (_payload(active_id, auxiliary_backup_id=inactive_id), "auxiliary_backup"),
    )
    for payload, slot in cases:
        response = client.put(url, json=payload)
        assert response.status_code == 422, response.text
        assert response.json()["error"] == "invalid_model_assignment"
        assert response.json()["detail"].startswith(f"{slot}:")
    assert probe.calls == []
    assert _stored_assignment(owner_engine, target.user_id)[0] is None


def test_an_unverified_endpoint_is_probed_once_then_stamped(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    shared_id = _create_chat_row(client, label="legacy", effort="low")
    _clear_verified(owner_engine, shared_id)
    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    target: UserClient = user_client_factory()
    url = f"/api/v1/model-assignments/{target.user_id}"

    first = client.put(url, json=_payload(shared_id, shared_id))
    assert first.status_code == 200, first.text
    # Both slots name one never-verified row: it is tested once, with its own
    # model and effort, and stamped.
    assert probe.calls == [(shared_id, "deepseek-flash", "low")]
    assert _verified_at(owner_engine, shared_id) is not None

    again = client.put(url, json=_payload(shared_id, shared_id, window=90_000, threshold=85_000))
    assert again.status_code == 200, again.text
    assert again.json()["chat_context_window_tokens"] == 90_000
    assert len(probe.calls) == 1


def test_failed_probe_of_an_unverified_endpoint_keeps_the_stored_row(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    legacy_id = _create_chat_row(client, label="legacy")
    target: UserClient = user_client_factory()
    url = f"/api/v1/model-assignments/{target.user_id}"
    saved = client.put(url, json=_payload(primary_id))
    assert saved.status_code == 200, saved.text
    before = _stored_assignment(owner_engine, target.user_id)

    _clear_verified(owner_engine, legacy_id)
    client.app.state.provider_probe = FakeProviderProbe(
        ok=False, detail="the provider rejected the model"
    )
    failed = client.put(url, json=_payload(primary_id, legacy_id))
    assert failed.status_code == 422, failed.text
    assert failed.json()["error"] == "model_probe_failed"
    assert failed.json()["detail"] == "auxiliary: the provider rejected the model"
    assert _stored_assignment(owner_engine, target.user_id) == before
    assert _verified_at(owner_engine, legacy_id) is None


def test_budget_order_violation_is_rejected(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    shared_id = _create_chat_row(client, label="shared")
    target: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json=_payload(shared_id, window=90_000, threshold=90_000),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "invalid_model_assignment"


def test_null_auxiliary_inherits_the_primary_endpoint_and_backup(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    primary_id = _create_chat_row(client, label="primary", effort="max")
    backup_id = _create_chat_row(client, label="backup", effort="low")
    member: UserClient = user_client_factory()
    saved = client.put(
        f"/api/v1/model-assignments/{member.user_id}",
        json=_payload(primary_id, primary_backup_id=backup_id),
    )
    assert saved.status_code == 200, saved.text

    body = member.client.get("/api/v1/model-assignments/me").json()
    assert body["aux_provider_config_id"] is None
    assert body["aux_inherited"] is True
    assert body["aux_backup_inherited"] is True
    assert body["effective_aux_model"] == "deepseek-flash"
    assert body["effective_aux_provider"] == "deepseek"
    # The inherited auxiliary runs at the endpoint's effort; there is no
    # separate per-account auxiliary effort any more.
    assert body["effective_aux_effort"] == "max"
    assert body["aux_provider_label"] == "primary"
    assert body["degraded_reason"] is None
    assert "aux_inherited_from_primary" in body["warnings"]


def test_reset_clears_every_assignment_column(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    auxiliary_id = _create_chat_row(client, label="auxiliary")
    target: UserClient = user_client_factory()
    url = f"/api/v1/model-assignments/{target.user_id}"

    saved = client.put(
        url,
        json=_payload(
            primary_id,
            auxiliary_id,
            primary_backup_id=auxiliary_id,
            auxiliary_backup_id=primary_id,
            window=120_000,
            threshold=100_000,
        ),
    )
    assert saved.status_code == 200, saved.text

    reset = client.delete(url)
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["chat_provider_config_id"] is None
    assert body["aux_provider_config_id"] is None
    assert body["chat_context_window_tokens"] is None
    assert body["source"] == "unassigned"
    assert body["warnings"] == []
    assert _stored_assignment(owner_engine, target.user_id) == (None,) * 6


def test_deleting_an_endpoint_unassigns_its_slots(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    auxiliary_id = _create_chat_row(client, label="auxiliary")
    target: UserClient = user_client_factory()
    saved = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json=_payload(primary_id, auxiliary_id),
    )
    assert saved.status_code == 200, saved.text

    deleted = client.delete(f"/api/v1/settings/providers/chat/{auxiliary_id}")
    assert deleted.status_code == 200, deleted.text
    stored = _stored_assignment(owner_engine, target.user_id)
    assert stored[:2] == (primary_id, None)


def test_endpoint_and_catalog_listings_never_expose_keys_or_full_urls(
    client: TestClient,
) -> None:
    secret = "sk-endpoint-secret-4321"
    row_id = _create_chat_row(
        client,
        label="primary",
        api_key=secret,
        provider="anthropic",
        base_url=None,
        model="claude-haiku-5-5",
        effort="medium",
    )

    endpoints = client.get("/api/v1/chat-endpoints")
    assert endpoints.status_code == 200, endpoints.text
    assert secret not in endpoints.text
    item = next(
        entry for entry in endpoints.json()["items"] if entry["id"] == row_id
    )
    assert item["key_source"] == "database"
    assert item["configured"] is True
    assert item["verified_at"] is not None
    assert "api_key" not in item

    catalog = client.get("/api/v1/model-catalog")
    assert catalog.status_code == 200, catalog.text
    entries = {entry["model"]: entry for entry in catalog.json()["items"]}
    haiku = entries["claude-haiku-5-5"]
    assert haiku["tier"] == "economy"
    assert haiku["pricing"]["input"] == 0.1
    assert entries["deepseek-flash"]["pricing"] is None


# ---------------------------------------------------------------------------
# Resolver unit tests: no fallback, inheritance, endpoint values only
# ---------------------------------------------------------------------------


class _RecordingBuilder:
    def __init__(self) -> None:
        self.configs: list[ProviderConfig] = []

    def build_text_generator(self, config: ProviderConfig) -> object:
        self.configs.append(config)
        return object()


def _config(
    *,
    row_id: int | None,
    provider: str = "deepseek",
    base_url: str | None = "https://api.deepseek.com",
    api_key: str | None = "secret",
    enabled: bool = True,
    source: str = "database",
    model: str | None = "deepseek-chat",
    effort: str | None = None,
) -> ProviderConfig:
    return ProviderConfig(
        capability="chat",
        provider=provider,
        label=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        dimension=None,
        enabled=enabled,
        source=source,  # type: ignore[arg-type]
        row_id=row_id,
        default_reasoning_effort=effort,
    )


def _assignment(**values: Any) -> ChatAssignment:
    base: dict[str, Any] = {
        "user_id": 1,
        "provider_config_id": 7,
        "aux_provider_config_id": None,
        "context_window_tokens": None,
        "compaction_threshold_tokens": None,
    }
    base.update(values)
    return ChatAssignment(**base)


def test_resolve_endpoint_never_matches_an_environment_fallback() -> None:
    environment = _config(row_id=None, api_key="deployment-key", source="environment")
    assert resolve_endpoint([environment], 1) is None
    assert resolve_endpoint([environment, _config(row_id=2)], 2) is not None


def test_slot_and_backup_inheritance() -> None:
    inherited = _assignment(backup_provider_config_id=9)
    assert slot_values(inherited, "primary") == SlotValues(row_id=7)
    assert slot_values(inherited, "auxiliary") == SlotValues(row_id=7, inherited=True)
    assert backup_values(inherited, "primary") == SlotValues(row_id=9)
    assert backup_values(inherited, "auxiliary") == SlotValues(row_id=9, inherited=True)

    own = _assignment(aux_provider_config_id=8, backup_provider_config_id=9)
    assert slot_values(own, "auxiliary") == SlotValues(row_id=8)
    # An explicit auxiliary endpoint does not inherit the primary backup.
    assert backup_values(own, "auxiliary") is None

    own_backup = _assignment(aux_backup_provider_config_id=10, backup_provider_config_id=9)
    assert backup_values(own_backup, "auxiliary") == SlotValues(row_id=10)


def test_endpoint_effort_omits_blank_values() -> None:
    assert endpoint_effort(None) is None
    assert endpoint_effort("  ") is None
    assert endpoint_effort(" max ") == "max"


def test_build_user_text_generator_uses_endpoint_values_without_fallback() -> None:
    builder = _RecordingBuilder()
    assignment = _assignment(aux_provider_config_id=8)

    missing = SimpleNamespace(chat_chain=(), builder=builder)
    built = build_user_text_generator(missing, assignment, slot="primary")  # type: ignore[arg-type]
    assert isinstance(built.generator, NullTextGenerator)
    assert built.provider == "none"

    inactive = SimpleNamespace(
        chat_chain=(_config(row_id=7, enabled=False),),
        builder=builder,
    )
    built = build_user_text_generator(inactive, assignment, slot="primary")  # type: ignore[arg-type]
    assert isinstance(built.generator, NullTextGenerator)
    assert built.provider_config_id == 7
    assert builder.configs == []

    keyless = SimpleNamespace(chat_chain=(_config(row_id=7, api_key=None),), builder=builder)
    built = build_user_text_generator(keyless, assignment, slot="primary")  # type: ignore[arg-type]
    assert isinstance(built.generator, NullTextGenerator)
    assert builder.configs == []

    active = SimpleNamespace(
        chat_chain=(_config(row_id=7, model="endpoint-model", effort="high"),),
        builder=builder,
    )
    built = build_user_text_generator(active, assignment, slot="primary")  # type: ignore[arg-type]
    assert not isinstance(built.generator, NullTextGenerator)
    assert built.provider == "deepseek"
    assert built.model == "endpoint-model"
    assert built.effort == "high"
    assert built.provider_config_id == 7
    assert builder.configs[0].model == "endpoint-model"
    assert builder.configs[0].reasoning_effort == "high"

    # The auxiliary slot resolves its own row only, never the primary's.
    built = build_user_text_generator(active, assignment, slot="auxiliary")  # type: ignore[arg-type]
    assert isinstance(built.generator, NullTextGenerator)
    assert built.provider_config_id == 8
