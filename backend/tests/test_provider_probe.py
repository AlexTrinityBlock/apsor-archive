"""The endpoint connection probe's outcome rules (offline, fake factory)."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

from app.infrastructure.ai.probe import ProviderProbe
from app.infrastructure.ai.provider_factory import ProviderFactory
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import AiOutputLimitError, AiProviderError


class _Generator:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def probe(self, **_kwargs: Any) -> Any:
        raise self.error


class _Factory:
    settings = SimpleNamespace(chat_probe_timeout_seconds=5)

    def __init__(self, error: Exception) -> None:
        self.error = error

    def build_text_generator(self, _config: ProviderConfig) -> _Generator:
        return _Generator(self.error)


def _config() -> ProviderConfig:
    return ProviderConfig(
        capability="chat",
        provider="openai-compatible",
        label="GLM",
        model="glm-test",
        base_url="https://llm.example.com/v1",
        api_key="not-a-real-key",
        dimension=None,
        enabled=True,
        source="database",
        row_id=1,
    )


def test_output_limit_counts_as_a_working_endpoint() -> None:
    """A reasoning model that spends the probe's tokens thinking still answered."""
    probe = ProviderProbe(cast(ProviderFactory, _Factory(AiOutputLimitError(max_tokens=16))))
    outcome = asyncio.run(probe.probe(_config(), model="glm-test", reasoning_effort=None))
    assert outcome.ok is True
    assert outcome.error_type is None


def test_other_provider_errors_still_fail() -> None:
    probe = ProviderProbe(cast(ProviderFactory, _Factory(AiProviderError("bad key"))))
    outcome = asyncio.run(probe.probe(_config(), model="glm-test", reasoning_effort=None))
    assert outcome.ok is False
    assert outcome.error_type == "AiProviderError"


def test_compatible_kind_omits_temperature_when_sending_an_effort() -> None:
    """Mistral rejects a temperature next to ``reasoning_effort``; DeepSeek accepts both."""
    from app.infrastructure.ai.deepseek_client import DeepSeekClient

    def payload(*, supports_thinking: bool, effort: str | None) -> dict[str, Any]:
        generator = DeepSeekClient.__new__(DeepSeekClient)
        generator.model_name = "mistral-test"
        generator.send_temperature = True
        generator.temperature = 0.2
        generator.supports_thinking = supports_thinking
        generator.max_tokens = 256
        generator.chat_max_tokens = 256
        generator.cap_field = "max_tokens"
        generator._chat_cap_rejected = False
        generator._effective_effort = lambda value, _model: value  # type: ignore[method-assign]
        return generator._base_payload(None, reasoning_effort=effort)

    assert "temperature" not in payload(supports_thinking=False, effort="low")
    assert payload(supports_thinking=False, effort=None)["temperature"] == 0.2
    assert payload(supports_thinking=True, effort="high")["temperature"] == 0.2


def test_the_test_message_reaches_the_client_probe() -> None:
    seen: list[dict[str, Any]] = []

    class _Recording:
        async def probe(self, **kwargs: Any) -> Any:
            seen.append(kwargs)
            return SimpleNamespace(model="glm-test", usage={})

    class _RecordingFactory:
        settings = SimpleNamespace(chat_probe_timeout_seconds=5)

        def build_text_generator(self, _config: ProviderConfig) -> _Recording:
            return _Recording()

    probe = ProviderProbe(cast(ProviderFactory, _RecordingFactory()))
    outcome = asyncio.run(
        probe.probe(_config(), model="glm-test", reasoning_effort=None, prompt="Hello!")
    )
    assert outcome.ok is True
    assert seen[0]["prompt"] == "Hello!"
    asyncio.run(probe.probe(_config(), model="glm-test", reasoning_effort=None))
    assert seen[1]["prompt"] is None
