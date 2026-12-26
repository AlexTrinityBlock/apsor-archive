"""Provider configuration value objects shared by the service and runtime."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.module.knowledge.domain.provider_config_domain import ProviderCapability

ProviderSource = Literal["database", "environment", "default"]


class ProviderConfig(BaseModel):
    """Resolved provider settings; ``api_key`` is plaintext only in memory.

    This object is internal to the server.  It must never be returned from a
    router because it carries the decrypted API key.
    """

    model_config = ConfigDict(frozen=True)

    capability: ProviderCapability
    provider: str
    label: str
    model: str | None
    base_url: str | None
    api_key: str | None
    dimension: int | None
    enabled: bool
    source: ProviderSource
    # Database rows carry their identity so an account assignment can resolve
    # one exact endpoint. Environment and default fallbacks keep ``None`` so a
    # row-id lookup can never match them.
    row_id: int | None = None
    # The effort actually sent. It is filled with ``model_copy(update=...)`` by
    # the per-user resolver and stays ``None`` on every runtime/registry read,
    # so the global chain never starts sending an effort on its own.
    reasoning_effort: str | None = None
    # The chat endpoint row's default effort. The per-user resolver uses it for
    # an account slot whose stored effort is NULL; ``None`` means "omit".
    default_reasoning_effort: str | None = None
    # Per-row output cap for a chat endpoint. ``None`` means the deployment
    # default; only chat rows persist this column.
    max_output_tokens: int | None = None
    # Per-row image-input override for a chat endpoint. ``None`` means
    # automatic (model catalog, then provider kind); only chat rows persist it.
    supports_vision: bool | None = None


class ProviderDefaults(BaseModel):
    """Deployment values from the environment: API keys and the web fallback.

    Chat and embedding models are chosen only by database rows; the keys here
    are lent to a row that stores no ciphertext of its own (a "deployment-key
    row"). The web capabilities have no model, and with no active web row the
    first provider with an environment key serves them.
    """

    model_config = ConfigDict(frozen=True)

    embedding_api_key: str | None = None
    web_search_provider: str = "none"
    web_search_base_url: str = "https://api.tavily.com"
    web_search_api_key: str | None = None
    web_fetch_provider: str = "none"
    web_fetch_base_url: str = "https://api.tavily.com"
    web_fetch_api_key: str | None = None
    # Provider-specific environment fallbacks so a database row can select Exa
    # or DeepSeek without accidentally receiving another provider's key.
    tavily_api_key: str | None = None
    exa_api_key: str | None = None
    deepseek_api_key: str | None = None
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    gemini_api_key: str | None = None
    mistral_api_key: str | None = None
    zai_api_key: str | None = None


def chat_environment_key(defaults: ProviderDefaults, provider: str) -> str | None:
    """Return the deployment key a chat endpoint of ``provider`` may use.

    Chat keys are provider-specific: returning the DeepSeek key for an
    Anthropic, OpenAI, Gemini, Mistral, or Z.ai row would silently bill the wrong account, so
    each kind gets only its own key and ``openai-compatible`` (any gateway)
    gets none.
    """
    keys = {
        "anthropic": defaults.anthropic_api_key,
        "deepseek": defaults.deepseek_api_key,
        "openai": defaults.openai_api_key,
        "gemini": defaults.gemini_api_key,
        "mistral": defaults.mistral_api_key,
        "zai": defaults.zai_api_key,
    }
    return keys.get(provider)


@dataclass(frozen=True)
class ProviderSnapshot:
    """The four resolved capability slots loaded by ``AiRuntime.reload``.

    ``chat``/``embedding``/``web_search``/``web_fetch`` stay the primary
    configuration for compatibility. The ``*_chain`` tuples carry the full
    ordered chain (primary first) used to build fallback clients; they are empty
    when no database row (or, for the web capabilities, no enabled
    environment default) exists.
    """

    chat: ProviderConfig
    embedding: ProviderConfig
    web_search: ProviderConfig
    web_fetch: ProviderConfig
    chat_chain: tuple[ProviderConfig, ...] = ()
    embedding_chain: tuple[ProviderConfig, ...] = ()
    web_search_chain: tuple[ProviderConfig, ...] = ()
    web_fetch_chain: tuple[ProviderConfig, ...] = ()

    def chain_for(self, capability: ProviderCapability) -> tuple[ProviderConfig, ...]:
        """Return one capability's ordered chain without a dict at each call site."""
        if capability == "chat":
            return self.chat_chain
        if capability == "embedding":
            return self.embedding_chain
        if capability == "web_search":
            return self.web_search_chain
        return self.web_fetch_chain


__all__ = [
    "ProviderCapability",
    "ProviderConfig",
    "ProviderDefaults",
    "ProviderSnapshot",
    "ProviderSource",
    "chat_environment_key",
]
