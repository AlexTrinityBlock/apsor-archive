"""Saving an AI endpoint runs its connection test; a failure saves nothing.

The probe is the real ``ProviderProbe`` fed by a stub factory, so timeout
handling, the HTTP status and error class in the refusal, detail clipping, and
key redaction are exercised without a network call. No test reaches a provider.
"""

import asyncio
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.ai.probe import ProviderProbe
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import AiProviderError
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

CHAT_URL = "/api/v1/settings/providers/chat"


class _SuccessGenerator:
    def __init__(self) -> None:
        self.prompts: list[str | None] = []

    async def probe(
        self,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_tokens: int = 16,
        prompt: str | None = None,
    ) -> AiCompletion:
        del model, reasoning_effort, max_tokens
        self.prompts.append(prompt)
        return AiCompletion(text="OK", model="gateway-model", usage={"output_tokens": 1})


class _RaisingGenerator:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def probe(self, **kwargs: Any) -> AiCompletion:
        del kwargs
        raise self.error


class _SlowGenerator:
    async def probe(self, **kwargs: Any) -> AiCompletion:
        del kwargs
        await asyncio.sleep(1)
        return AiCompletion(text="OK", model="slow", usage={})


class _StubFactory:
    """Duck-typed provider factory returning one prepared generator."""

    def __init__(self, generator: Any) -> None:
        self.generator = generator
        self.settings = SimpleNamespace(chat_probe_timeout_seconds=20.0)
        self.configs: list[ProviderConfig] = []

    def build_text_generator(self, config: ProviderConfig) -> Any:
        self.configs.append(config)
        return self.generator


def _install(
    client: TestClient,
    generator: Any,
    *,
    timeout_seconds: float = 20.0,
) -> _StubFactory:
    factory = _StubFactory(generator)
    client.app.state.provider_probe = ProviderProbe(
        factory,  # type: ignore[arg-type]
        timeout_seconds=timeout_seconds,
    )
    return factory


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "provider": "deepseek",
        "label": "Tested endpoint",
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "reasoning_effort": "high",
        "api_key": "sk-endpoint-key-1234",
        "activate": True,
    }
    body.update(overrides)
    return body


def _chat_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    chat = next(group for group in payload["capabilities"] if group["capability"] == "chat")
    return list(chat["providers"])


def _row(client: TestClient, label: str) -> dict[str, Any] | None:
    registry = client.get("/api/v1/settings/providers")
    assert registry.status_code == 200, registry.text
    return next((row for row in _chat_rows(registry.json()) if row["label"] == label), None)


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    body = _body(**overrides)
    response = client.post(CHAT_URL, json=body)
    assert response.status_code == 200, response.text
    row = _row(client, body["label"])
    assert row is not None
    return row


def test_create_runs_the_test_with_the_endpoint_values_and_stamps_it(
    client: TestClient,
) -> None:
    factory = _install(client, _SuccessGenerator())

    row = _create(client)

    assert len(factory.configs) == 1
    tested = factory.configs[0]
    assert tested.model == "deepseek-flash"
    assert tested.reasoning_effort == "high"
    assert tested.api_key == "sk-endpoint-key-1234"
    assert row["verified_at"] is not None
    assert row["reasoning_effort"] == "high"


def test_the_test_message_is_sent_once_and_never_stored(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    generator = _SuccessGenerator()
    _install(client, generator)

    created = _create(client, test_prompt="  Hello there, are you awake?  ")
    body = _body(test_prompt="Say hi in French.")
    del body["api_key"]
    updated = client.put(f"{CHAT_URL}/{created['id']}", json=body)
    assert updated.status_code == 200, updated.text
    # Omitted, the probe falls back to its default natural greeting.
    _create(client, label="Default message")

    assert generator.prompts == ["Hello there, are you awake?", "Say hi in French.", None]
    assert "test_prompt" not in created
    with owner_engine.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'chat_provider_config'"
            )
        ).scalars()
        assert not any("prompt" in column for column in columns)


def test_a_blank_or_oversized_test_message_is_refused(client: TestClient) -> None:
    generator = _SuccessGenerator()
    _install(client, generator)

    for value in ("   ", "x" * 501):
        response = client.post(CHAT_URL, json=_body(test_prompt=value))
        assert response.status_code == 400, response.text
        assert response.json()["error"] == "invalid_request"
    assert generator.prompts == []


def test_failed_create_is_refused_with_status_and_class_and_saves_nothing(
    client: TestClient,
) -> None:
    secret = "sk-endpoint-secret-9876"
    _install(
        client,
        _RaisingGenerator(
            AiProviderError(f"the provider rejected API key {secret}", status_code=401)
        ),
    )

    response = client.post(CHAT_URL, json=_body(api_key=secret))

    assert response.status_code == 422, response.text
    assert secret not in response.text
    body = response.json()
    assert body["error"] == "endpoint_test_failed"
    assert "HTTP 401" in body["detail"]
    assert "AiProviderError" in body["detail"]
    assert "[redacted]" in body["detail"]
    assert _row(client, "Tested endpoint") is None


def test_timeout_is_refused(client: TestClient) -> None:
    _install(client, _SlowGenerator(), timeout_seconds=0.01)

    response = client.post(CHAT_URL, json=_body())

    assert response.status_code == 422, response.text
    assert "TimeoutError" in response.json()["detail"]
    assert _row(client, "Tested endpoint") is None


def test_update_with_a_blank_key_tests_with_the_stored_key(client: TestClient) -> None:
    created = _create(client)
    factory = _install(client, _SuccessGenerator())

    body = _body(label="Tested endpoint", reasoning_effort="max")
    del body["api_key"]
    body["activate"] = False
    response = client.put(f"{CHAT_URL}/{created['id']}", json=body)

    assert response.status_code == 200, response.text
    assert factory.configs[-1].api_key == "sk-endpoint-key-1234"
    assert factory.configs[-1].reasoning_effort == "max"
    row = _row(client, "Tested endpoint")
    assert row is not None and row["reasoning_effort"] == "max"


def test_failed_update_keeps_the_stored_endpoint(client: TestClient) -> None:
    created = _create(client)
    _install(client, _RaisingGenerator(AiProviderError("bad model", status_code=404)))

    response = client.put(
        f"{CHAT_URL}/{created['id']}",
        json=_body(model="deepseek-v4-pro", reasoning_effort="max", api_key="sk-new-key-0000"),
    )

    assert response.status_code == 422, response.text
    assert "HTTP 404" in response.json()["detail"]
    row = _row(client, "Tested endpoint")
    assert row is not None
    assert row["model"] == "deepseek-flash"
    assert row["reasoning_effort"] == "high"
    assert row["key_hint"] == "...1234"


def test_environment_key_row_is_tested_with_its_environment_key(
    client: TestClient,
) -> None:
    runtime = client.app.state.ai_runtime
    runtime.defaults = runtime.defaults.model_copy(
        update={"deepseek_api_key": "sk-from-environment-5555"}
    )
    factory = _install(client, _SuccessGenerator())

    body = _body(label="DeepSeek (deployment default)")
    del body["api_key"]
    response = client.post(CHAT_URL, json=body)

    assert response.status_code == 200, response.text
    assert factory.configs[-1].api_key == "sk-from-environment-5555"
    assert "sk-from-environment-5555" not in response.text


def test_keyless_endpoint_is_refused_without_calling_out(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())
    body = _body(provider="openai-compatible", base_url="https://llm.example.com/v1")
    del body["api_key"]

    response = client.post(CHAT_URL, json=body)

    assert response.status_code == 422, response.text
    assert response.json()["error"] == "endpoint_test_failed"
    assert factory.configs == []


def test_a_client_tested_flag_is_not_accepted(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())

    response = client.post(CHAT_URL, json={**_body(), "tested": True})

    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"
    assert factory.configs == []


def test_deactivate_delete_and_disabled_rows_are_not_tested(
    client: TestClient,
) -> None:
    created = _create(client)
    factory = _install(client, _RaisingGenerator(RuntimeError("never called")))

    deactivated = client.post(f"{CHAT_URL}/{created['id']}/deactivate")
    assert deactivated.status_code == 200, deactivated.text
    disabled = client.post(
        CHAT_URL,
        json={"provider": "none", "label": "Disabled", "model": "none", "activate": False},
    )
    assert disabled.status_code == 200, disabled.text
    deleted = client.delete(f"{CHAT_URL}/{created['id']}")
    assert deleted.status_code == 200, deleted.text
    assert factory.configs == []


def test_the_test_button_still_tests_a_saved_endpoint(client: TestClient) -> None:
    created = _create(client)
    seen: list[ProviderConfig] = []

    class _Tester:
        async def test(self, capability: str, config: ProviderConfig) -> Any:
            del capability
            seen.append(config)
            return SimpleNamespace(ok=True, detail="Connected.")

    client.app.state.provider_tester = _Tester()
    response = client.post(f"{CHAT_URL}/{created['id']}/test")

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert seen[-1].model == "deepseek-flash"
    assert seen[-1].reasoning_effort == "high"


def test_a_known_model_accepts_only_its_documented_efforts(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())

    wrong = client.post(CHAT_URL, json=_body(reasoning_effort="medium"))
    assert wrong.status_code == 422, wrong.text
    assert wrong.json()["error"] == "invalid_provider_config"
    assert "DeepSeek" in wrong.json()["detail"]
    no_effort = client.post(
        CHAT_URL,
        json=_body(
            provider="anthropic",
            label="Haiku 4.5",
            model="claude-haiku-4-5",
            base_url=None,
            reasoning_effort="low",
        ),
    )
    assert no_effort.status_code == 422, no_effort.text
    assert factory.configs == []

    omitted = client.post(CHAT_URL, json=_body(label="Omitted", reasoning_effort=None))
    assert omitted.status_code == 200, omitted.text
    custom = client.post(
        CHAT_URL,
        json=_body(
            provider="openai-compatible",
            label="Custom",
            model="my-local-model",
            base_url="https://llm.example.com/v1",
            reasoning_effort="turbo",
        ),
    )
    assert custom.status_code == 200, custom.text


def test_reasoning_effort_presets_are_exposed_to_root(client: TestClient) -> None:
    response = client.get("/api/v1/model-catalog/reasoning-efforts")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["omit_disables_thinking"] == ["deepseek"]
    presets = {item["key"]: item for item in body["items"]}
    assert presets["claude-opus-5-5"]["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert presets["claude-opus-5-5"]["provider_default"] == "medium"
    assert presets["deepseek-v4"]["efforts"] == ["low", "high", "max"]
    assert presets["claude-no-effort"]["efforts"] == []
    assert all(item["source_url"].startswith("https://") for item in body["items"])


def test_verified_at_is_not_writable_by_the_client(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    _install(client, _SuccessGenerator())
    response = client.post(CHAT_URL, json={**_body(), "verified_at": None})
    assert response.status_code == 400, response.text
    with owner_engine.connect() as connection:
        count = connection.execute(text("SELECT count(*) FROM chat_provider_config")).scalar_one()
    assert count == 0


def test_a_responses_endpoint_is_tested_with_its_values_and_saved(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())

    row = _create(
        client,
        provider="openai-responses",
        label="Responses gateway",
        model="gpt-oss-120b",
        base_url="https://api.example.com/v1",
        reasoning_effort="medium",
    )

    assert len(factory.configs) == 1
    tested = factory.configs[0]
    assert tested.provider == "openai-responses"
    assert tested.base_url == "https://api.example.com/v1"
    assert tested.model == "gpt-oss-120b"
    assert tested.reasoning_effort == "medium"
    assert row["provider"] == "openai-responses"
    assert row["verified_at"] is not None


def test_a_responses_endpoint_needs_a_base_url(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())
    body = _body(provider="openai-responses", label="No URL", model="gpt-oss-120b")
    del body["base_url"]

    response = client.post(CHAT_URL, json=body)

    assert response.status_code == 422, response.text
    assert response.json()["error"] == "invalid_provider_config"
    assert factory.configs == []
    assert _row(client, "No URL") is None


def test_mistral_and_zai_endpoints_default_to_their_vendor_api(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())

    mistral = _create(
        client,
        provider="mistral",
        label="Mistral",
        model="mistral-5-flash",
        base_url=None,
        reasoning_effort="high",
    )
    glm = _create(
        client,
        provider="zai",
        label="GLM",
        model="glm-5.3-flash",
        base_url=None,
        reasoning_effort="max",
    )

    assert [config.provider for config in factory.configs] == ["mistral", "zai"]
    assert factory.configs[0].base_url == "https://api.mistral.ai"
    assert factory.configs[1].base_url == "https://api.z.ai/api/paas/v4"
    assert factory.configs[1].reasoning_effort == "max"
    assert mistral["base_url"] == "https://api.mistral.ai"
    assert glm["base_url"] == "https://api.z.ai/api/paas/v4"
    assert mistral["verified_at"] is not None and glm["verified_at"] is not None


def test_zai_china_endpoint_and_glm_efforts_are_validated(client: TestClient) -> None:
    factory = _install(client, _SuccessGenerator())

    row = _create(
        client,
        provider="zai",
        label="GLM China",
        model="glm-5.3-flash",
        base_url="https://open.bigmodel.cn/api/paas/v4/",
        reasoning_effort="low",
    )
    assert row["base_url"] == "https://open.bigmodel.cn/api/paas/v4"

    # GLM-5.3 thinks by force: "none" is not a documented effort.
    response = client.post(
        CHAT_URL,
        json=_body(
            provider="zai",
            label="GLM off",
            model="glm-5.3-flash",
            base_url=None,
            reasoning_effort="none",
        ),
    )
    assert response.status_code in {400, 422}, response.text
    assert len(factory.configs) == 1
    assert _row(client, "GLM off") is None


def test_an_openai_compatible_row_can_move_to_the_mistral_kind(client: TestClient) -> None:
    _install(client, _SuccessGenerator())
    created = _create(
        client,
        provider="openai-compatible",
        label="Mistral via gateway",
        model="mistral-5-flash",
        base_url="https://api.mistral.ai/v1",
        reasoning_effort="high",
    )
    factory = _install(client, _SuccessGenerator())

    body = _body(
        provider="mistral",
        label="Mistral via gateway",
        model="mistral-5-flash",
        base_url=None,
        reasoning_effort="high",
    )
    del body["api_key"]
    body["activate"] = False
    response = client.put(f"{CHAT_URL}/{created['id']}", json=body)

    assert response.status_code == 200, response.text
    assert factory.configs[-1].provider == "mistral"
    # The stored key moves with the row.
    assert factory.configs[-1].api_key == "sk-endpoint-key-1234"
    row = _row(client, "Mistral via gateway")
    assert row is not None
    assert row["provider"] == "mistral"
    assert row["base_url"] == "https://api.mistral.ai"


def test_keyless_mistral_and_zai_rows_are_refused_like_openai_compatible(
    client: TestClient,
) -> None:
    # Mistral and Z.ai keys live only on the endpoint row: no deployment key,
    # not even another kind's, is lent to a row saved without one.
    runtime = client.app.state.ai_runtime
    runtime.defaults = runtime.defaults.model_copy(
        update={
            "deepseek_api_key": "sk-deepseek-environment-9999",
            "openai_api_key": "sk-openai-environment-6666",
        }
    )
    factory = _install(client, _SuccessGenerator())

    details = []
    for provider, model in (
        ("mistral", "mistral-5-flash"),
        ("zai", "glm-5.3-flash"),
        ("openai-compatible", "local-model"),
    ):
        base_url = "https://llm.example.com/v1" if provider == "openai-compatible" else None
        body = _body(provider=provider, label=f"{provider} keyless", model=model, base_url=base_url)
        del body["api_key"]
        del body["reasoning_effort"]
        response = client.post(CHAT_URL, json=body)
        assert response.status_code == 422, response.text
        assert response.json()["error"] == "endpoint_test_failed"
        details.append(response.json()["detail"])
        assert _row(client, f"{provider} keyless") is None

    assert factory.configs == []
    assert len(set(details)) == 1
    assert "no API key" in details[0]
