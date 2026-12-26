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
from sqlalchemy.exc import DBAPIError

from app.infrastructure.ai.deepseek_client import NullTextGenerator
from app.infrastructure.ai.probe import ProbeOutcome
from app.infrastructure.ai.user_models import (
    ChatAssignment,
    ConversationRoute,
    SlotValues,
    backup_values,
    build_user_text_generator,
    conversation_assignment,
    endpoint_effort,
    resolve_endpoint,
    schedule_values,
    slot_values,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from tests.conftest import UserClient, rls_connection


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
        prompt: str | None = None,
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
    chat = next(group for group in response.json()["capabilities"] if group["capability"] == "chat")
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
    schedule_id: int | None = None,
    schedule_backup_id: int | None = None,
    granted: list[int] | None = None,
    threshold: int | None = None,
) -> dict[str, Any]:
    return {
        "chat_provider_config_id": primary_id,
        "aux_provider_config_id": auxiliary_id,
        "chat_backup_provider_config_id": primary_backup_id,
        "aux_backup_provider_config_id": auxiliary_backup_id,
        "schedule_provider_config_id": schedule_id,
        "schedule_backup_provider_config_id": schedule_backup_id,
        "granted_endpoint_ids": granted or [],
        "compaction_threshold_tokens": threshold,
    }


def _stored_schedule(engine: Engine, user_id: int) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT schedule_provider_config_id, schedule_backup_provider_config_id "
                    "FROM app_user WHERE id = :user_id"
                ),
                {"user_id": user_id},
            ).one()
        )


def _stored_grants(engine: Engine, user_id: int) -> list[int]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT chat_provider_config_id FROM account_chat_endpoint_grant "
                    "WHERE user_id = :user_id ORDER BY chat_provider_config_id"
                ),
                {"user_id": user_id},
            ).scalars()
        )


def _stored_assignment(engine: Engine, user_id: int) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT chat_provider_config_id, aux_provider_config_id, "
                    "chat_backup_provider_config_id, aux_backup_provider_config_id, "
                    "chat_compaction_threshold_tokens "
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
        client,
        label="auxiliary",
        model="my-gateway-model",
        effort=None,
        provider="openai-compatible",
        base_url="https://llm.example.com/v1",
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
        primary_id,
        auxiliary_id,
        None,
        None,
        None,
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
        (_payload(active_id, schedule_id=keyless_id), "schedule"),
        (_payload(active_id, schedule_backup_id=disabled_id), "schedule_backup"),
        (_payload(active_id, granted=[inactive_id]), "granted"),
        (_payload(active_id, granted=[keyless_id]), "granted"),
        (_payload(active_id, granted=[999_999]), "granted"),
    )
    for payload, slot in cases:
        response = client.put(url, json=payload)
        assert response.status_code == 422, response.text
        assert response.json()["error"] == "invalid_model_assignment"
        assert response.json()["detail"].startswith(f"{slot}:")
    assert probe.calls == []
    assert _stored_assignment(owner_engine, target.user_id)[0] is None
    assert _stored_grants(owner_engine, target.user_id) == []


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

    again = client.put(url, json=_payload(shared_id, shared_id, threshold=85_000))
    assert again.status_code == 200, again.text
    assert again.json()["chat_compaction_threshold_tokens"] == 85_000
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


def test_removed_context_window_field_is_rejected(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    """The threshold is the only context limit; a window field is unknown."""
    shared_id = _create_chat_row(client, label="shared")
    target: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json={**_payload(shared_id), "context_window_tokens": 90_000},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"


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
            threshold=100_000,
        ),
    )
    assert saved.status_code == 200, saved.text

    reset = client.delete(url)
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["chat_provider_config_id"] is None
    assert body["aux_provider_config_id"] is None
    assert body["chat_compaction_threshold_tokens"] is None
    assert body["source"] == "unassigned"
    assert body["warnings"] == []
    assert _stored_assignment(owner_engine, target.user_id) == (None,) * 5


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
    item = next(entry for entry in endpoints.json()["items"] if entry["id"] == row_id)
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
# Schedule slot and per-conversation grants
# ---------------------------------------------------------------------------


def test_schedule_slot_is_saved_and_reported(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary", effort="max")
    backup_id = _create_chat_row(client, label="backup", effort="low")
    schedule_id = _create_chat_row(
        client,
        label="nightly",
        model="night-model",
        effort=None,
        provider="openai-compatible",
        base_url="https://llm.example.com/v1",
    )
    target: UserClient = user_client_factory()
    url = f"/api/v1/model-assignments/{target.user_id}"

    inherited = client.put(url, json=_payload(primary_id, primary_backup_id=backup_id))
    assert inherited.status_code == 200, inherited.text
    body = inherited.json()
    assert body["schedule_provider_config_id"] is None
    assert body["schedule_inherited"] is True
    assert body["schedule_backup_inherited"] is True
    assert body["schedule_provider_label"] == "primary"
    assert body["schedule_backup_provider_label"] == "backup"
    assert body["effective_schedule_model"] == "deepseek-flash"
    assert body["effective_schedule_effort"] == "max"
    assert body["effective_schedule_backup_effort"] == "low"
    assert "schedule_inherited_from_primary" in body["warnings"]

    own = client.put(
        url,
        json=_payload(primary_id, primary_backup_id=backup_id, schedule_id=schedule_id),
    )
    assert own.status_code == 200, own.text
    body = own.json()
    assert body["schedule_provider_config_id"] == schedule_id
    assert body["schedule_inherited"] is False
    # An explicit schedule endpoint does not inherit the primary backup.
    assert body["schedule_backup_inherited"] is False
    assert body["schedule_backup_provider_label"] is None
    assert body["effective_schedule_model"] == "night-model"
    assert body["effective_schedule_provider"] == "openai-compatible"
    assert body["effective_schedule_effort"] is None
    assert "schedule_inherited_from_primary" not in body["warnings"]
    assert _stored_schedule(owner_engine, target.user_id) == (schedule_id, None)

    with_backup = client.put(
        url,
        json=_payload(primary_id, schedule_id=schedule_id, schedule_backup_id=backup_id),
    )
    assert with_backup.status_code == 200, with_backup.text
    assert with_backup.json()["effective_schedule_backup_model"] == "deepseek-flash"
    assert _stored_schedule(owner_engine, target.user_id) == (schedule_id, backup_id)

    listed = client.get("/api/v1/model-assignments").json()["items"]
    row = next(item for item in listed if item["user_id"] == target.user_id)
    assert row["schedule_provider_label"] == "nightly"
    assert row["schedule_backup_provider_label"] == "backup"

    # PUT is a full replacement: omitting the schedule slots clears them.
    cleared = client.put(url, json={"chat_provider_config_id": primary_id})
    assert cleared.status_code == 200, cleared.text
    assert _stored_schedule(owner_engine, target.user_id) == (None, None)


def test_an_unverified_schedule_endpoint_is_probed_once(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    legacy_id = _create_chat_row(client, label="legacy", effort="low")
    _clear_verified(owner_engine, legacy_id)
    target: UserClient = user_client_factory()
    url = f"/api/v1/model-assignments/{target.user_id}"

    client.app.state.provider_probe = FakeProviderProbe(ok=False, detail="refused")
    failed = client.put(url, json=_payload(primary_id, schedule_id=legacy_id))
    assert failed.status_code == 422, failed.text
    assert failed.json()["error"] == "model_probe_failed"
    assert failed.json()["detail"] == "schedule: refused"
    assert _stored_schedule(owner_engine, target.user_id) == (None, None)

    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    saved = client.put(
        url,
        json=_payload(primary_id, schedule_backup_id=legacy_id, granted=[legacy_id]),
    )
    assert saved.status_code == 200, saved.text
    # One never-verified row named twice is probed once.
    assert probe.calls == [(legacy_id, "deepseek-flash", "low")]
    assert _verified_at(owner_engine, legacy_id) is not None


def test_an_unverified_granted_endpoint_is_probed(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    legacy_id = _create_chat_row(client, label="legacy")
    _clear_verified(owner_engine, legacy_id)
    client.app.state.provider_probe = FakeProviderProbe(ok=False, detail="refused")
    target: UserClient = user_client_factory()

    failed = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json=_payload(primary_id, granted=[legacy_id]),
    )
    assert failed.status_code == 422, failed.text
    assert failed.json()["detail"] == "granted: refused"
    assert _stored_grants(owner_engine, target.user_id) == []


@pytest.mark.parametrize(
    "granted",
    [[0], [-3], [5, 5], list(range(1, 52))],
)
def test_malformed_grant_lists_are_rejected(
    client: TestClient,
    user_client_factory: Any,
    granted: list[int],
) -> None:
    target: UserClient = user_client_factory()
    response = client.put(
        f"/api/v1/model-assignments/{target.user_id}",
        json={"chat_provider_config_id": 1, "granted_endpoint_ids": granted},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"


def test_grants_are_replaced_and_reset(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    first_id = _create_chat_row(client, label="first")
    second_id = _create_chat_row(client, label="second")
    schedule_id = _create_chat_row(client, label="schedule")
    target: UserClient = user_client_factory()
    other: UserClient = user_client_factory()
    url = f"/api/v1/model-assignments/{target.user_id}"

    saved = client.put(url, json=_payload(primary_id, granted=[second_id, first_id]))
    assert saved.status_code == 200, saved.text
    assert saved.json()["granted_endpoint_ids"] == sorted([first_id, second_id])
    other_saved = client.put(
        f"/api/v1/model-assignments/{other.user_id}",
        json=_payload(primary_id, granted=[first_id]),
    )
    assert other_saved.status_code == 200, other_saved.text

    replaced = client.put(url, json=_payload(primary_id, granted=[second_id]))
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["granted_endpoint_ids"] == [second_id]
    assert _stored_grants(owner_engine, target.user_id) == [second_id]
    listed = client.get("/api/v1/model-assignments").json()["items"]
    by_user = {item["user_id"]: item for item in listed}
    assert by_user[target.user_id]["granted_endpoint_ids"] == [second_id]
    assert by_user[other.user_id]["granted_endpoint_ids"] == [first_id]

    with_schedule = client.put(
        url,
        json=_payload(primary_id, schedule_id=schedule_id, granted=[first_id]),
    )
    assert with_schedule.status_code == 200, with_schedule.text
    reset = client.delete(url)
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["granted_endpoint_ids"] == []
    assert body["schedule_provider_config_id"] is None
    assert body["schedule_backup_provider_config_id"] is None
    assert _stored_grants(owner_engine, target.user_id) == []
    assert _stored_schedule(owner_engine, target.user_id) == (None, None)
    # Another account's grants are untouched.
    assert _stored_grants(owner_engine, other.user_id) == [first_id]


def test_me_lists_only_usable_selectable_endpoints(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    secret = "sk-selectable-secret-9876"
    primary_id = _create_chat_row(client, label="Primary", api_key=secret)
    backup_id = _create_chat_row(client, label="backup", model="backup-model")
    schedule_id = _create_chat_row(client, label="nightly", model="night-model")
    granted_id = _create_chat_row(client, label="alpha", model="alpha-model")
    retired_id = _create_chat_row(client, label="retired")
    _create_chat_row(client, label="not-granted")
    member: UserClient = user_client_factory()

    saved = client.put(
        f"/api/v1/model-assignments/{member.user_id}",
        json=_payload(
            primary_id,
            primary_backup_id=backup_id,
            schedule_id=schedule_id,
            granted=[granted_id, retired_id],
        ),
    )
    assert saved.status_code == 200, saved.text
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chat_provider_config SET is_active = false WHERE id = :id"),
            {"id": retired_id},
        )

    me = member.client.get("/api/v1/model-assignments/me")
    assert me.status_code == 200, me.text
    assert secret not in me.text
    body = me.json()
    assert body["granted_endpoint_ids"] == sorted([granted_id, retired_id])
    # Granted plus every assigned slot endpoint, usable only, ordered by label.
    assert body["selectable_endpoints"] == [
        {"id": granted_id, "label": "alpha", "model": "alpha-model"},
        {"id": backup_id, "label": "backup", "model": "backup-model"},
        {"id": schedule_id, "label": "nightly", "model": "night-model"},
        {"id": primary_id, "label": "Primary", "model": "deepseek-flash"},
    ]
    for entry in body["selectable_endpoints"]:
        assert set(entry) == {"id", "label", "model"}

    # An unassigned account has nothing to choose.
    stranger: UserClient = user_client_factory()
    empty = stranger.client.get("/api/v1/model-assignments/me").json()
    assert empty["selectable_endpoints"] == []


def test_grants_are_owner_read_and_root_write_under_rls(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    primary_id = _create_chat_row(client, label="primary")
    granted_id = _create_chat_row(client, label="granted")
    alice: UserClient = user_client_factory()
    bob: UserClient = user_client_factory()
    saved = client.put(
        f"/api/v1/model-assignments/{alice.user_id}",
        json=_payload(primary_id, granted=[granted_id]),
    )
    assert saved.status_code == 200, saved.text

    count = "SELECT count(*) FROM account_chat_endpoint_grant"
    with rls_connection(owner_engine, user_id=alice.user_id, role="user") as connection:
        assert connection.execute(text(count)).scalar_one() == 1
    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        assert connection.execute(text(count)).scalar_one() == 0
        assert connection.execute(text("DELETE FROM account_chat_endpoint_grant")).rowcount == 0
    with rls_connection(owner_engine, user_id=alice.user_id, role="user") as connection:
        assert connection.execute(text("DELETE FROM account_chat_endpoint_grant")).rowcount == 0
    for user_id in (alice.user_id, bob.user_id):
        with (
            rls_connection(owner_engine, user_id=user_id, role="user") as connection,
            pytest.raises(DBAPIError),
        ):
            connection.execute(
                text(
                    "INSERT INTO account_chat_endpoint_grant "
                    "(user_id, chat_provider_config_id) VALUES (:user_id, :endpoint_id)"
                ),
                {"user_id": user_id, "endpoint_id": primary_id},
            )
    with rls_connection(owner_engine, user_id=1, role="root") as connection:
        assert connection.execute(text(count)).scalar_one() == 1
    assert _stored_grants(owner_engine, alice.user_id) == [granted_id]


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


def test_schedule_values_inherit_the_primary_and_its_backup() -> None:
    inherited = _assignment(backup_provider_config_id=9)
    assert schedule_values(inherited) == (
        SlotValues(row_id=7, inherited=True),
        SlotValues(row_id=9, inherited=True),
    )
    # An inheriting slot with its own backup keeps that backup.
    own_backup = _assignment(backup_provider_config_id=9, schedule_backup_provider_config_id=11)
    assert schedule_values(own_backup) == (
        SlotValues(row_id=7, inherited=True),
        SlotValues(row_id=11),
    )
    # An explicit schedule endpoint never inherits the primary backup.
    own = _assignment(backup_provider_config_id=9, schedule_provider_config_id=10)
    assert schedule_values(own) == (SlotValues(row_id=10), None)
    assert schedule_values(_assignment(provider_config_id=None)) == (
        SlotValues(row_id=None, inherited=True),
        None,
    )


def test_selectable_endpoint_ids_are_grants_plus_assigned_slots() -> None:
    assignment = _assignment(
        aux_provider_config_id=8,
        backup_provider_config_id=9,
        aux_backup_provider_config_id=None,
        schedule_provider_config_id=10,
        schedule_backup_provider_config_id=11,
        granted_endpoint_ids=frozenset({20, 7}),
    )
    assert assignment.selectable_endpoint_ids() == frozenset({7, 8, 9, 10, 11, 20})
    assert _assignment(provider_config_id=None).selectable_endpoint_ids() == frozenset()


def _runtime(*row_ids: int, unusable: tuple[int, ...] = ()) -> Any:
    chain = tuple(_config(row_id=row_id, enabled=row_id not in unusable) for row_id in row_ids)
    return SimpleNamespace(chat_chain=chain, builder=_RecordingBuilder())


def _route_pair(assignment: ChatAssignment) -> tuple[int | None, int | None]:
    return assignment.provider_config_id, assignment.backup_provider_config_id


def test_conversation_assignment_order_is_choice_then_schedule_then_primary() -> None:
    runtime = _runtime(7, 9, 10, 11, 20)
    assignment = _assignment(
        backup_provider_config_id=9,
        schedule_provider_config_id=10,
        schedule_backup_provider_config_id=11,
        granted_endpoint_ids=frozenset({20}),
    )

    plain = conversation_assignment(runtime, assignment, ConversationRoute())
    assert plain is assignment
    scheduled = conversation_assignment(runtime, assignment, ConversationRoute(scheduled=True))
    assert _route_pair(scheduled) == (10, 11)
    # A choice replaces only the endpoint; the slot's backup stays behind it.
    chosen = conversation_assignment(runtime, assignment, ConversationRoute(endpoint_id=20))
    assert _route_pair(chosen) == (20, 9)
    chosen_scheduled = conversation_assignment(
        runtime, assignment, ConversationRoute(endpoint_id=20, scheduled=True)
    )
    assert _route_pair(chosen_scheduled) == (20, 11)
    # Only the primary pair changes; the other slots are untouched.
    assert chosen.schedule_provider_config_id == 10
    assert chosen.aux_provider_config_id is None


def test_conversation_assignment_inherits_the_primary_backup_for_schedules() -> None:
    runtime = _runtime(7, 9)
    assignment = _assignment(backup_provider_config_id=9)
    scheduled = conversation_assignment(runtime, assignment, ConversationRoute(scheduled=True))
    assert _route_pair(scheduled) == (7, 9)


def test_conversation_assignment_ignores_a_revoked_or_unusable_choice() -> None:
    assignment = _assignment(
        backup_provider_config_id=9,
        schedule_provider_config_id=10,
        granted_endpoint_ids=frozenset({20}),
    )
    revoked = conversation_assignment(
        _runtime(7, 9, 10, 20, 30), assignment, ConversationRoute(endpoint_id=30)
    )
    assert _route_pair(revoked) == (7, 9)
    unusable = conversation_assignment(
        _runtime(7, 9, 10, 20, unusable=(20,)), assignment, ConversationRoute(endpoint_id=20)
    )
    assert _route_pair(unusable) == (7, 9)
    missing = conversation_assignment(
        _runtime(7, 9, 10), assignment, ConversationRoute(endpoint_id=20, scheduled=True)
    )
    assert _route_pair(missing) == (10, None)
    # An endpoint already assigned to a slot is selectable without a grant.
    slot_choice = conversation_assignment(
        _runtime(7, 9, 10), assignment, ConversationRoute(endpoint_id=10)
    )
    assert _route_pair(slot_choice) == (10, 9)
