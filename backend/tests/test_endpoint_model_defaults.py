"""Chat endpoint defaults: stored effort/version, named endpoints, inheritance.

An endpoint row carries its default model, default reasoning effort, and a
model-version note. An account slot whose model or effort is NULL uses the
endpoint's default at call time; an explicit value overrides it, and an empty
effort omits the field. Every provider call is a deterministic fake.
"""

from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.ai.user_models import (
    ChatAssignment,
    SlotValues,
    apply_endpoint_defaults,
    backup_values,
    build_user_text_generator,
    slot_values,
    usable_endpoint,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from tests.conftest import UserClient
from tests.test_model_assignments import FakeProviderProbe

CHAT_URL = "/api/v1/settings/providers/chat"


def _chat_group(response: Any) -> dict[str, Any]:
    return next(
        group
        for group in response.json()["capabilities"]
        if group["capability"] == "chat"
    )


def _create_endpoint(
    client: TestClient,
    *,
    label: str,
    model: str = "deepseek-chat",
    effort: str | None = None,
    version: str | None = None,
) -> int:
    body: dict[str, Any] = {
        "provider": "deepseek",
        "label": label,
        "model": model,
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-endpoint-defaults-1234",
        "activate": True,
        "reasoning_effort": effort,
        "model_version": version,
    }
    response = client.post(CHAT_URL, json=body)
    assert response.status_code == 200, response.text
    return int(
        next(item["id"] for item in _chat_group(response)["providers"] if item["label"] == label)
    )


def _update_endpoint(
    client: TestClient,
    row_id: int,
    *,
    label: str,
    model: str,
    effort: str | None,
) -> None:
    response = client.put(
        f"{CHAT_URL}/{row_id}",
        json={
            "provider": "deepseek",
            "label": label,
            "model": model,
            "base_url": "https://api.deepseek.com",
            "reasoning_effort": effort,
        },
    )
    assert response.status_code == 200, response.text


def _stored(engine: Engine, user_id: int) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT chat_provider_config_id, chat_model, chat_reasoning_effort, "
                    "aux_provider_config_id, aux_model, aux_reasoning_effort "
                    "FROM app_user WHERE id = :user_id"
                ),
                {"user_id": user_id},
            ).one()
        )


# ---------------------------------------------------------------------------
# Endpoint rows
# ---------------------------------------------------------------------------


def test_endpoint_stores_effort_and_version_and_lists_them(client: TestClient) -> None:
    row_id = _create_endpoint(
        client, label="Team DeepSeek", effort=" high ", version=" V4 2026-11 "
    )
    registry = client.get("/api/v1/settings/providers")
    assert registry.status_code == 200, registry.text
    item = next(i for i in _chat_group(registry)["providers"] if i["id"] == row_id)
    assert item["label"] == "Team DeepSeek"
    assert item["reasoning_effort"] == "high"
    assert item["model_version"] == "V4 2026-11"

    endpoints = client.get("/api/v1/chat-endpoints")
    assert endpoints.status_code == 200, endpoints.text
    listed = next(i for i in endpoints.json()["items"] if i["id"] == row_id)
    assert listed["label"] == "Team DeepSeek"
    assert listed["model"] == "deepseek-chat"
    assert listed["reasoning_effort"] == "high"
    assert listed["model_version"] == "V4 2026-11"

    # Blank values clear both defaults.
    _update_endpoint(client, row_id, label="Team DeepSeek", model="deepseek-chat", effort="  ")
    listed = next(
        i for i in client.get("/api/v1/chat-endpoints").json()["items"] if i["id"] == row_id
    )
    assert listed["reasoning_effort"] is None
    assert listed["model_version"] is None


def test_blank_label_falls_back_to_the_provider_and_is_never_blank(
    client: TestClient, owner_engine: Engine
) -> None:
    response = client.post(
        CHAT_URL,
        json={
            "provider": "deepseek",
            "label": "   ",
            "model": "deepseek-chat",
            "api_key": "sk-endpoint-defaults-1234",
        },
    )
    assert response.status_code == 200, response.text
    labels = [item["label"] for item in _chat_group(response)["providers"]]
    assert labels == ["deepseek"]
    with owner_engine.connect() as connection:
        blank = connection.execute(
            text("SELECT count(*) FROM chat_provider_config WHERE btrim(label) = ''")
        ).scalar_one()
    assert blank == 0


def test_effort_and_version_are_chat_only(client: TestClient) -> None:
    for field, value in (("reasoning_effort", "high"), ("model_version", "v2")):
        response = client.post(
            "/api/v1/settings/providers/web_search",
            json={"provider": "tavily", "label": "search", field: value},
        )
        assert response.status_code == 422, response.text
        assert response.json()["error"] == "invalid_provider_config"


def test_endpoint_test_sends_the_default_model_and_effort(client: TestClient) -> None:
    seen: list[ProviderConfig] = []

    class _Tester:
        async def test(self, capability: str, config: ProviderConfig) -> Any:
            seen.append(config)
            return SimpleNamespace(ok=True, detail="ok")

    client.app.state.provider_tester = _Tester()
    row_id = _create_endpoint(client, label="tested", model="deepseek-pro", effort="max")
    response = client.post(f"{CHAT_URL}/{row_id}/test")
    assert response.status_code == 200, response.text
    assert seen[-1].model == "deepseek-pro"
    assert seen[-1].reasoning_effort == "max"


# ---------------------------------------------------------------------------
# Account assignments that inherit or override the endpoint defaults
# ---------------------------------------------------------------------------


def _defaults_payload(row_id: int, **overrides: Any) -> dict[str, Any]:
    return {
        "chat_provider_config_id": row_id,
        "chat_model": None,
        "chat_reasoning_effort": None,
        "aux_provider_config_id": row_id,
        "aux_model": None,
        "aux_reasoning_effort": None,
        **overrides,
    }


def test_null_model_and_effort_follow_the_endpoint(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    row_id = _create_endpoint(client, label="shared", model="deepseek-pro", effort="high")
    member: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{member.user_id}", json=_defaults_payload(row_id)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert _stored(owner_engine, member.user_id) == (row_id, None, None, row_id, None, None)
    assert body["chat_model"] is None
    assert body["effective_chat_model"] == "deepseek-pro"
    assert body["effective_chat_effort"] == "high"
    assert body["effective_aux_model"] == "deepseek-pro"
    assert body["effective_aux_effort"] == "high"
    assert body["chat_provider_label"] == "shared"
    assert body["degraded_reason"] is None
    # Both slots resolve to the same connection, so it is probed once with the
    # resolved values.
    assert probe.calls == [(row_id, "deepseek-pro", "high")]

    # Root changes the endpoint defaults; the account follows without a write.
    _update_endpoint(client, row_id, label="shared", model="deepseek-flash", effort="low")
    mine = member.client.get("/api/v1/model-assignments/me")
    assert mine.status_code == 200, mine.text
    assert mine.json()["effective_chat_model"] == "deepseek-flash"
    assert mine.json()["effective_chat_effort"] == "low"
    assert _stored(owner_engine, member.user_id) == (row_id, None, None, row_id, None, None)


def test_explicit_values_override_and_empty_effort_omits(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_endpoint(client, label="shared", model="deepseek-pro", effort="high")
    member: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{member.user_id}",
        json=_defaults_payload(
            row_id,
            chat_model="deepseek-max",
            chat_reasoning_effort="max",
            aux_reasoning_effort="  ",
        ),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert _stored(owner_engine, member.user_id) == (
        row_id,
        "deepseek-max",
        "max",
        row_id,
        None,
        "",
    )
    assert body["effective_chat_model"] == "deepseek-max"
    assert body["effective_chat_effort"] == "max"
    assert body["effective_aux_model"] == "deepseek-pro"
    assert body["aux_reasoning_effort"] == ""
    assert body["effective_aux_effort"] is None


def test_switching_to_an_identical_endpoint_default_needs_no_probe(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    row_id = _create_endpoint(client, label="shared", model="deepseek-pro", effort="high")
    member: UserClient = user_client_factory()
    explicit = _defaults_payload(
        row_id,
        chat_model="deepseek-pro",
        chat_reasoning_effort="high",
        aux_model="deepseek-pro",
        aux_reasoning_effort="high",
    )
    assert client.put(
        f"/api/v1/model-assignments/{member.user_id}", json=explicit
    ).status_code == 200
    assert len(probe.calls) == 1

    response = client.put(
        f"/api/v1/model-assignments/{member.user_id}", json=_defaults_payload(row_id)
    )
    assert response.status_code == 200, response.text
    assert len(probe.calls) == 1


def test_backup_endpoint_alone_uses_its_default_model(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    probe = FakeProviderProbe()
    client.app.state.provider_probe = probe
    primary_id = _create_endpoint(client, label="primary", model="deepseek-pro")
    backup_id = _create_endpoint(client, label="backup", model="deepseek-flash", effort="low")
    member: UserClient = user_client_factory()

    response = client.put(
        f"/api/v1/model-assignments/{member.user_id}",
        json=_defaults_payload(primary_id, chat_backup_provider_config_id=backup_id),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chat_backup_model"] is None
    assert body["effective_chat_backup_model"] == "deepseek-flash"
    assert body["effective_chat_backup_effort"] == "low"
    assert body["chat_backup_provider_label"] == "backup"
    assert (backup_id, "deepseek-flash", "low") in probe.calls
    # The auxiliary slot names its own row, so it does not inherit the backup.
    assert body["effective_aux_backup_model"] is None


def test_deleting_an_endpoint_pins_inherited_models_so_aux_never_inherits(
    client: TestClient,
    user_client_factory: Any,
    owner_engine: Engine,
) -> None:
    client.app.state.provider_probe = FakeProviderProbe()
    primary_id = _create_endpoint(client, label="primary", model="deepseek-pro")
    aux_id = _create_endpoint(client, label="aux", model="deepseek-flash")
    member: UserClient = user_client_factory()
    response = client.put(
        f"/api/v1/model-assignments/{member.user_id}",
        json={**_defaults_payload(primary_id), "aux_provider_config_id": aux_id},
    )
    assert response.status_code == 200, response.text

    deleted = client.delete(f"{CHAT_URL}/{aux_id}")
    assert deleted.status_code == 200, deleted.text

    # The foreign key cleared the row id; the copied model marks the slot as
    # "endpoint deleted" rather than the inheriting (NULL, NULL) shape.
    assert _stored(owner_engine, member.user_id) == (
        primary_id,
        None,
        None,
        None,
        "deepseek-flash",
        None,
    )
    body = member.client.get("/api/v1/model-assignments/me").json()
    assert body["degraded_reason"] == "aux_no_active_provider"
    assert "aux_inherited_from_primary" not in body["warnings"]
    assert body["effective_chat_model"] == "deepseek-pro"


def test_a_backup_model_without_an_endpoint_is_rejected(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    client.app.state.provider_probe = FakeProviderProbe()
    row_id = _create_endpoint(client, label="shared")
    member: UserClient = user_client_factory()
    response = client.put(
        f"/api/v1/model-assignments/{member.user_id}",
        json=_defaults_payload(row_id, aux_backup_model="deepseek-flash"),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "invalid_model_assignment"


# ---------------------------------------------------------------------------
# Resolver units
# ---------------------------------------------------------------------------


def _endpoint(
    row_id: int, *, model: str = "endpoint-model", effort: str | None = "high"
) -> ProviderConfig:
    return ProviderConfig(
        capability="chat",
        provider="deepseek",
        label=f"row {row_id}",
        model=model,
        base_url="https://api.deepseek.com",
        api_key="secret",
        dimension=None,
        enabled=True,
        source="database",
        row_id=row_id,
        default_reasoning_effort=effort,
    )


class _RecordingBuilder:
    def __init__(self) -> None:
        self.configs: list[ProviderConfig] = []

    def build_text_generator(self, config: ProviderConfig) -> object:
        self.configs.append(config)
        return object()


def _assignment(**fields: Any) -> ChatAssignment:
    base: dict[str, Any] = {
        "user_id": 1,
        "provider_config_id": 7,
        "model": None,
        "reasoning_effort": None,
        "aux_provider_config_id": None,
        "aux_model": None,
        "aux_reasoning_effort": None,
        "context_window_tokens": None,
        "compaction_threshold_tokens": None,
    }
    base.update(fields)
    return ChatAssignment(**base)


def test_apply_endpoint_defaults_precedence() -> None:
    assert apply_endpoint_defaults(SlotValues(7, None, None), "m", "high") == ("m", "high")
    assert apply_endpoint_defaults(SlotValues(7, "own", "low"), "m", "high") == ("own", "low")
    assert apply_endpoint_defaults(SlotValues(7, None, ""), "m", "high") == ("m", None)
    assert apply_endpoint_defaults(SlotValues(7, None, None), "m", None) == ("m", None)
    assert apply_endpoint_defaults(SlotValues(7, None, None), None, None) == (None, None)


def test_pair_validity_is_keyed_on_the_row_id() -> None:
    assert SlotValues(None, None, None).pair_valid
    assert not SlotValues(None, None, None).assigned
    assert SlotValues(7, None, None).pair_valid
    assert SlotValues(7, None, None).assigned
    assert not SlotValues(None, "orphan", None).pair_valid


def test_generator_uses_endpoint_defaults_and_keeps_explicit_omit() -> None:
    builder = _RecordingBuilder()
    runtime = SimpleNamespace(chat_chain=(_endpoint(7),), builder=builder)

    built = build_user_text_generator(runtime, _assignment(), slot="primary")  # type: ignore[arg-type]
    assert built.model == "endpoint-model"
    assert built.effort == "high"
    assert builder.configs[-1].model == "endpoint-model"
    assert builder.configs[-1].reasoning_effort == "high"

    omitted = _assignment(reasoning_effort="")
    built = build_user_text_generator(runtime, omitted, slot="primary")  # type: ignore[arg-type]
    assert built.effort is None
    assert builder.configs[-1].reasoning_effort is None

    # The inheriting auxiliary slot uses the primary row and model, with the
    # auxiliary effort (or the endpoint default when that is NULL).
    built = build_user_text_generator(runtime, _assignment(), slot="auxiliary")  # type: ignore[arg-type]
    assert built.model == "endpoint-model"
    assert built.effort == "high"
    inherited = _assignment(aux_reasoning_effort="low")
    assert slot_values(inherited, "auxiliary").inherited
    built = build_user_text_generator(runtime, inherited, slot="auxiliary")  # type: ignore[arg-type]
    assert built.effort == "low"


def test_inherited_aux_backup_follows_the_primary_backup_defaults() -> None:
    runtime = SimpleNamespace(
        chat_chain=(_endpoint(7), _endpoint(9, model="backup-model", effort="medium")),
        builder=_RecordingBuilder(),
    )
    assignment = _assignment(backup_provider_config_id=9)
    values = backup_values(assignment, "auxiliary")
    assert values == SlotValues(row_id=9, model=None, effort=None, inherited=True)
    resolved = usable_endpoint(runtime, values)  # type: ignore[arg-type]
    assert resolved is not None
    assert resolved.model == "backup-model"
    assert resolved.reasoning_effort == "medium"
    # A deleted backup (row NULL, model set) never resolves.
    broken = _assignment(backup_model="gone")
    assert usable_endpoint(runtime, backup_values(broken, "primary")) is None  # type: ignore[arg-type]
