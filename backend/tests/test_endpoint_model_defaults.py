"""Chat endpoint values: stored model, effort, and version note; named rows.

An endpoint row carries the model, the reasoning effort, and a model-version
note that every account assigned to it uses; accounts never override them. An
empty effort omits the field. Every provider call is a deterministic fake.
"""

from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig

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
