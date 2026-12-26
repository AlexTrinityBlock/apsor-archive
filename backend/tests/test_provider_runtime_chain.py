"""Runtime builds ordered chains and only wraps when a backup exists."""

import asyncio
from typing import Any

from cryptography.fernet import Fernet

from app.infrastructure.ai.anthropic_client import (
    ANTHROPIC_UNKNOWN_MODEL_OUTPUT_TOKENS,
    AnthropicClient,
)
from app.infrastructure.ai.deepseek_client import DeepSeekClient, NullTextGenerator
from app.infrastructure.ai.fallbacks import FallbackEmbedder, FallbackTextGenerator
from app.infrastructure.ai.model_catalog import chat_output_cap
from app.infrastructure.ai.provider_factory import (
    ProviderFactory,
    provider_defaults_from_settings,
)
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.config.settings import Settings
from app.infrastructure.security.secret_cipher import SecretCipher
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.model.provider_config_model import (
    ChatProviderConfigModel,
    EmbeddingProviderConfigModel,
)


class _ChainRepository:
    def __init__(self, chains: dict[str, list[Any]]) -> None:
        self.chains = chains

    async def list_active_chain(self, spec: Any) -> list[Any]:
        return self.chains.get(spec.capability, [])

    async def get_active(self, spec: Any) -> Any:
        chain = self.chains.get(spec.capability, [])
        return chain[0] if chain else None


def _chat_row(
    *,
    ciphertext: str | None,
    priority: int,
    model: str = "deepseek-flash",
    provider: str = "deepseek",
    base_url: str = "https://api.deepseek.com",
) -> ChatProviderConfigModel:
    return ChatProviderConfigModel(
        provider=provider,
        label=f"chat {priority}",
        model=model,
        base_url=base_url,
        api_key_ciphertext=ciphertext,
        dimension=None,
        is_active=True,
        priority=priority,
    )


def test_runtime_wraps_a_multi_row_chain_and_keeps_the_primary_config() -> None:
    settings = Settings(deepseek_api_key="ds-environment-key")
    cipher = SecretCipher(Fernet.generate_key())
    repository = _ChainRepository(
        {
            "chat": [
                _chat_row(ciphertext=None, priority=0, model="deepseek-chat"),
                _chat_row(ciphertext=cipher.encrypt("sk-backup-key"), priority=1),
            ]
        }
    )
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=cipher,
        defaults=provider_defaults_from_settings(settings),
    )

    asyncio.run(runtime.reload(repository))  # type: ignore[arg-type]

    assert [config.provider for config in runtime.chat_chain] == [
        "deepseek",
        "deepseek",
    ]
    assert runtime.chat_config is runtime.chat_chain[0]
    assert runtime.chat_config.api_key == "ds-environment-key"
    assert runtime.chat_chain[1].api_key == "sk-backup-key"
    assert isinstance(runtime.text_generator, FallbackTextGenerator)
    assert runtime.text_generator.configured is True


def test_runtime_keeps_the_single_client_path_for_one_row() -> None:
    settings = Settings(deepseek_api_key="ds-environment-key")
    repository = _ChainRepository(
        {
            "chat": [_chat_row(ciphertext=None, priority=0)],
        }
    )
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    asyncio.run(runtime.reload(repository))  # type: ignore[arg-type]

    assert len(runtime.chat_chain) == 1
    assert isinstance(runtime.text_generator, DeepSeekClient)


def test_runtime_never_builds_chat_or_embedding_from_the_environment() -> None:
    # Keys alone come from the environment; with no active row there is no
    # model to call, whatever keys are present.
    settings = Settings(
        _env_file=None,
        deepseek_api_key="ds-environment-key",
        anthropic_api_key="an-environment-key",
        embedding_api_key="emb-environment-key",
    )
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    changed = asyncio.run(runtime.reload(_ChainRepository({})))  # type: ignore[arg-type]

    assert changed is False
    assert runtime.chat_chain == ()
    assert runtime.embedding_chain == ()
    assert isinstance(runtime.text_generator, NullTextGenerator)
    assert runtime.embedder.dimension == 0
    assert runtime.vector_enabled is False
    for config in (runtime.chat_config, runtime.embedding_config):
        assert config.provider == "none"
        assert config.model is None
        assert config.api_key is None
        assert config.enabled is False


def test_settings_have_no_model_fields(monkeypatch: Any) -> None:
    for name in (
        "APSOR_DEEPSEEK_MODEL",
        "APSOR_ANTHROPIC_MODEL",
        "APSOR_OPENAI_CHAT_MODEL",
        "APSOR_GEMINI_MODEL",
        "APSOR_EMBEDDING_PROVIDER",
        "APSOR_EMBEDDING_MODEL",
        "APSOR_EMBEDDING_DIMENSION",
        "APSOR_EMBEDDING_BASE_URL",
    ):
        monkeypatch.setenv(name, "from-the-environment")
    settings = Settings(_env_file=None)
    for field in (
        "deepseek_model",
        "anthropic_model",
        "openai_chat_model",
        "gemini_model",
        "embedding_provider",
        "embedding_model",
        "embedding_dimension",
        "embedding_base_url",
    ):
        assert not hasattr(settings, field)
    defaults = provider_defaults_from_settings(settings)
    assert "from-the-environment" not in defaults.model_dump_json()


def test_a_chat_row_without_a_model_is_unusable() -> None:
    settings = Settings(_env_file=None, deepseek_api_key="ds-environment-key")
    config = ProviderConfig(
        capability="chat",
        provider="deepseek",
        label="no model",
        model=None,
        base_url="https://api.deepseek.com",
        api_key="sk-row",
        dimension=None,
        enabled=True,
        source="database",
        row_id=1,
    )

    assert isinstance(ProviderFactory(settings).build_text_generator(config), NullTextGenerator)


def test_an_embedding_row_needs_its_own_model_and_dimension() -> None:
    factory = ProviderFactory(Settings(_env_file=None))

    def config(**changes: Any) -> ProviderConfig:
        values: dict[str, Any] = {
            "capability": "embedding",
            "provider": "openai-compatible",
            "label": "row",
            "model": "blink-multilingual-64M",
            "base_url": "http://embedding:8000/v1",
            "api_key": None,
            "dimension": 256,
            "enabled": True,
            "source": "database",
            "row_id": 1,
        }
        values.update(changes)
        return ProviderConfig(**values)

    complete = factory.build_embedder(config())
    assert (complete.model_name, complete.dimension) == ("blink-multilingual-64M", 256)
    assert factory.build_embedder(config(dimension=None)).dimension == 0
    assert factory.build_embedder(config(model=None)).dimension == 0
    assert factory.build_embedder(config(base_url=None)).dimension == 0
    # Hashing is offline and has a documented size for a blank dimension.
    hashing = factory.build_embedder(
        config(provider="hashing", base_url=None, model="apsor-hash-384", dimension=None)
    )
    assert (hashing.model_name, hashing.dimension) == ("apsor-hash-384", 384)


def test_embedding_chain_skips_a_different_vector_space_defensively() -> None:
    settings = Settings(_env_file=None)
    repository = _ChainRepository(
        {
            "embedding": [
                EmbeddingProviderConfigModel(
                    provider="hashing",
                    label="primary",
                    model="apsor-hash-384",
                    dimension=384,
                    is_active=True,
                    priority=0,
                ),
                EmbeddingProviderConfigModel(
                    provider="hashing",
                    label="backup",
                    model="apsor-hash-384",
                    dimension=384,
                    is_active=True,
                    priority=1,
                ),
                EmbeddingProviderConfigModel(
                    provider="hashing",
                    label="wrong",
                    model="apsor-hash-768",
                    dimension=768,
                    is_active=True,
                    priority=2,
                ),
            ]
        }
    )
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    asyncio.run(runtime.reload(repository))  # type: ignore[arg-type]

    assert isinstance(runtime.embedder, FallbackEmbedder)
    assert runtime.embedder.model_name == "apsor-hash-384"
    assert runtime.embedder.dimension == 384


def test_row_config_carries_row_identity_and_no_effort() -> None:
    settings = Settings(deepseek_api_key="ds-environment-key")
    cipher = SecretCipher(Fernet.generate_key())
    row = _chat_row(ciphertext=cipher.encrypt("sk-row-key"), priority=0)
    row.id = 41
    row.max_output_tokens = 32_000
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=cipher,
        defaults=provider_defaults_from_settings(settings),
    )

    asyncio.run(runtime.reload(_ChainRepository({"chat": [row]})))  # type: ignore[arg-type]

    config = runtime.chat_chain[0]
    assert config.row_id == 41
    # Effort is a per-account assignment, never read from the shared row.
    assert config.reasoning_effort is None
    assert config.max_output_tokens == 32_000
    assert config.api_key == "sk-row-key"


def test_an_empty_runtime_has_no_row_identity_and_no_key() -> None:
    settings = Settings(deepseek_api_key="ds-environment-key")
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    assert runtime.chat_config.row_id is None
    assert runtime.chat_config.reasoning_effort is None
    # The DeepSeek key is lent only to a DeepSeek row, never used on its own.
    assert runtime.chat_config.api_key is None
    assert runtime.chat_config.enabled is False


def test_anthropic_row_without_ciphertext_gets_only_the_anthropic_key() -> None:
    settings = Settings(
        deepseek_api_key="ds-environment-key",
        anthropic_api_key="an-environment-key",
    )
    row = _chat_row(
        ciphertext=None,
        priority=0,
        provider="anthropic",
        model="claude-haiku-5-5",
        base_url="https://api.anthropic.com",
    )
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    asyncio.run(runtime.reload(_ChainRepository({"chat": [row]})))  # type: ignore[arg-type]

    config = runtime.chat_chain[0]
    assert config.api_key == "an-environment-key"
    assert config.api_key != "ds-environment-key"
    assert isinstance(runtime.text_generator, AnthropicClient)


def test_decryption_failure_stays_keyless_instead_of_using_the_environment() -> None:
    settings = Settings(deepseek_api_key="ds-environment-key")
    row = _chat_row(ciphertext="not-a-valid-fernet-token", priority=0)
    runtime = AiRuntime(
        builder=ProviderFactory(settings),
        cipher=SecretCipher(Fernet.generate_key()),
        defaults=provider_defaults_from_settings(settings),
    )

    asyncio.run(runtime.reload(_ChainRepository({"chat": [row]})))  # type: ignore[arg-type]

    config = runtime.chat_chain[0]
    # The row is active but has no usable key; falling back to the deployment
    # key would hide the corrupted ciphertext.
    assert config.api_key is None
    assert config.enabled is True
    assert isinstance(runtime.text_generator, NullTextGenerator)


def test_factory_passes_effort_and_row_output_cap_to_the_clients() -> None:
    settings = Settings(anthropic_api_key="an-key", deepseek_api_key="ds-key")
    factory = ProviderFactory(settings)

    anthropic_config = ProviderConfig(
        capability="chat",
        provider="anthropic",
        label="claude",
        model="claude-haiku-5-5",
        base_url="https://api.anthropic.com",
        api_key="an-key",
        dimension=None,
        enabled=True,
        source="database",
        reasoning_effort="low",
        max_output_tokens=32_000,
    )
    anthropic = factory.build_text_generator(anthropic_config)
    assert isinstance(anthropic, AnthropicClient)
    assert anthropic.reasoning_effort == "low"
    assert anthropic.max_output_tokens == 32_000
    assert anthropic.max_tokens == settings.anthropic_max_tokens
    assert anthropic.anthropic_version == settings.anthropic_version

    deepseek_config = anthropic_config.model_copy(
        update={
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "ds-key",
            "reasoning_effort": "max",
        }
    )
    deepseek = factory.build_text_generator(deepseek_config)
    assert isinstance(deepseek, DeepSeekClient)
    assert deepseek.reasoning_effort == "max"
    # The endpoint's own output cap applies to every provider.
    assert deepseek.chat_max_tokens == 32_000


def test_factory_sends_the_catalog_maximum_without_an_endpoint_cap() -> None:
    """No per-call archive limit: the endpoint cap, else the model maximum."""
    settings = Settings(anthropic_api_key="an-key", deepseek_api_key="ds-key")
    factory = ProviderFactory(settings)
    base = ProviderConfig(
        capability="chat",
        provider="deepseek",
        label="flash",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
        api_key="ds-key",
        dimension=None,
        enabled=True,
        source="database",
    )
    deepseek = factory.build_text_generator(base)
    assert isinstance(deepseek, DeepSeekClient)
    catalog_max = chat_output_cap("deepseek-flash")
    assert catalog_max is not None and catalog_max > 20_000
    assert deepseek.chat_max_tokens == catalog_max
    assert deepseek._base_payload(None, chat=True)["max_tokens"] == catalog_max

    # An unknown OpenAI-compatible model omits max_tokens entirely.
    unknown = factory.build_text_generator(
        base.model_copy(update={"provider": "openai-compatible", "model": "my-local-model"})
    )
    assert isinstance(unknown, DeepSeekClient)
    assert chat_output_cap("my-local-model") is None
    assert "max_tokens" not in unknown._base_payload(None, chat=True)

    # Anthropic requires max_tokens: the catalog maximum, else a documented
    # large fallback for an unknown model.
    claude = factory.build_text_generator(
        base.model_copy(
            update={
                "provider": "anthropic",
                "model": "claude-haiku-5-5",
                "base_url": "https://api.anthropic.com",
                "api_key": "an-key",
            }
        )
    )
    assert isinstance(claude, AnthropicClient)
    assert claude.max_output_tokens == chat_output_cap("claude-haiku-5-5")
    unknown_claude = factory.build_text_generator(
        base.model_copy(
            update={
                "provider": "anthropic",
                "model": "claude-unknown-x",
                "base_url": "https://api.anthropic.com",
                "api_key": "an-key",
            }
        )
    )
    assert isinstance(unknown_claude, AnthropicClient)
    assert unknown_claude.max_output_tokens == ANTHROPIC_UNKNOWN_MODEL_OUTPUT_TOKENS
