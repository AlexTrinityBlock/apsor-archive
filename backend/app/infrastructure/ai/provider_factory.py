"""Build clients from resolved provider configuration."""

import logging
from typing import cast

from app.infrastructure.ai.anthropic_client import (
    ANTHROPIC_UNKNOWN_MODEL_OUTPUT_TOKENS,
    AnthropicClient,
)
from app.infrastructure.ai.deepseek_client import DeepSeekClient, NullTextGenerator
from app.infrastructure.ai.gemini_client import GeminiClient
from app.infrastructure.ai.mistral_client import MistralClient
from app.infrastructure.ai.model_catalog import chat_output_cap
from app.infrastructure.ai.openai_responses_client import OpenAIResponsesClient
from app.infrastructure.ai.probe_prompt import PROBE_SYSTEM_PROMPT, PROBE_USER_PROMPT
from app.infrastructure.ai.zai_client import ZaiClient
from app.infrastructure.config.settings import Settings
from app.infrastructure.embedding.hashing_embedder import HashingEmbedder
from app.infrastructure.embedding.http_embedder import (
    DisabledEmbedder,
    OpenAICompatibleEmbedder,
)
from app.module.knowledge.domain.effort_preset_domain import lowest_effort
from app.module.knowledge.domain.provider_config_domain import (
    CAPABILITY_CHAT,
    CAPABILITY_EMBEDDING,
    CAPABILITY_WEB_FETCH,
    CAPABILITY_WEB_SEARCH,
    CHAT_TABLE_SPEC,
    EMBEDDING_TABLE_SPEC,
    ProviderCapability,
)
from app.module.knowledge.domain.provider_runtime_domain import (
    ProviderConfig,
    ProviderDefaults,
)
from app.module.knowledge.protocol.embedder_protocol import EmbedderProtocol
from app.module.knowledge.protocol.provider_builder_protocol import WebClientProtocol
from app.module.knowledge.protocol.provider_tester_protocol import (
    ProviderTesterProtocol,
    ProviderTestOutcome,
)
from app.module.knowledge.protocol.text_generator_protocol import TextGeneratorProtocol

logger = logging.getLogger(__name__)


class NullWebClient:
    """A disabled web client used when no web provider is configured."""

    provider = "none"
    configured = False

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        search_depth: str,
        include_domains: list[str],
        exclude_domains: list[str],
        objective: str = "",
    ) -> object:
        del query, max_results, search_depth, include_domains, exclude_domains, objective
        raise RuntimeError("No web search provider is configured.")

    async def fetch(self, url: str, *, max_chars: int) -> object:
        raise RuntimeError("No web fetch provider is configured.")


def provider_defaults_from_settings(settings: Settings) -> ProviderDefaults:
    """Project the environment's API keys (and the web fallback) into defaults."""
    tavily_key = (
        settings.tavily_api_key.get_secret_value() if settings.tavily_api_key is not None else None
    )
    exa_key = settings.exa_api_key.get_secret_value() if settings.exa_api_key is not None else None
    deepseek_key = (
        settings.deepseek_api_key.get_secret_value()
        if settings.deepseek_api_key is not None
        else None
    )
    anthropic_key = (
        settings.anthropic_api_key.get_secret_value()
        if settings.anthropic_api_key is not None
        else None
    )
    openai_key = (
        settings.openai_api_key.get_secret_value() if settings.openai_api_key is not None else None
    )
    gemini_key = (
        settings.gemini_api_key.get_secret_value() if settings.gemini_api_key is not None else None
    )
    mistral_key = (
        settings.mistral_api_key.get_secret_value()
        if settings.mistral_api_key is not None
        else None
    )
    zai_key = settings.zai_api_key.get_secret_value() if settings.zai_api_key is not None else None
    # Both web capabilities prefer DeepSeek when its key exists, then Tavily,
    # then Exa. The two capabilities remain independently selectable in
    # Settings, and a saved database row always takes precedence.
    search_provider, search_base_url, search_api_key = _first_web_provider(
        (
            ("deepseek", deepseek_key, settings.deepseek_base_url),
            ("tavily", tavily_key, settings.tavily_base_url),
            ("exa", exa_key, settings.exa_base_url),
        ),
        settings.tavily_base_url,
    )
    fetch_provider, fetch_base_url, fetch_api_key = _first_web_provider(
        (
            ("deepseek", deepseek_key, settings.deepseek_base_url),
            ("tavily", tavily_key, settings.tavily_base_url),
            ("exa", exa_key, settings.exa_base_url),
        ),
        settings.tavily_base_url,
    )
    # Chat and embedding have no environment default: their models come only
    # from database rows, and the environment lends a row its key.
    return ProviderDefaults(
        embedding_api_key=(
            settings.embedding_api_key.get_secret_value()
            if settings.embedding_api_key is not None
            else None
        ),
        # Environment fallbacks for the two independent web capabilities; an
        # active database row always takes precedence.
        web_search_provider=search_provider,
        web_search_base_url=search_base_url,
        web_search_api_key=search_api_key,
        web_fetch_provider=fetch_provider,
        web_fetch_base_url=fetch_base_url,
        web_fetch_api_key=fetch_api_key,
        tavily_api_key=tavily_key,
        exa_api_key=exa_key,
        deepseek_api_key=deepseek_key,
        anthropic_api_key=anthropic_key,
        openai_api_key=openai_key,
        gemini_api_key=gemini_key,
        mistral_api_key=mistral_key,
        zai_api_key=zai_key,
    )


def _first_web_provider(
    candidates: tuple[tuple[str, str | None, str], ...],
    fallback_base_url: str,
) -> tuple[str, str, str | None]:
    """Return the first web provider with a usable environment key."""
    for provider, api_key, base_url in candidates:
        if api_key:
            return provider, base_url, api_key
    return "none", fallback_base_url, None


# The offline signed-hashing embedder's size when its row leaves the
# dimension blank (the Settings dialog says "384 for hashing").
HASHING_DEFAULT_DIMENSION = 384


def embedding_config_problem(config: ProviderConfig) -> str | None:
    """Say why an embedding configuration cannot build an embedder, if it cannot.

    Only the row decides the model and (for a hosted model) the dimension, so a
    missing one makes the row unusable instead of borrowing a default.
    """
    if not config.model:
        return "Set the embedding model."
    if config.provider == "hashing":
        return None
    if not config.base_url:
        return "Set the embedding base URL."
    if config.dimension is None:
        return "Set the embedding dimension."
    return None


class ProviderFactory:
    """The only place that turns configuration into concrete clients."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_text_generator(self, config: ProviderConfig) -> TextGeneratorProtocol:
        if (
            not config.enabled
            or config.provider not in CHAT_TABLE_SPEC.allowed_providers
            or config.provider == "none"
            or not config.api_key
        ):
            return NullTextGenerator()
        model = config.model
        if not model:
            # The model is chosen only on the endpoint row; there is no
            # environment default to borrow, so a row without one is unusable.
            logger.error(
                "The %s chat endpoint has no model; it stays unconfigured.",
                config.provider,
            )
            return NullTextGenerator()
        if config.provider == "anthropic":
            # ``max_tokens`` is required by the Messages API. A chat call sends
            # the endpoint's explicit cap, else the catalog's maximum output,
            # else the adapter's documented fallback for an unknown model (a
            # 400 naming a lower limit is retried once at that limit). Base
            # URL, model, key, version, and effort come from the configuration.
            return AnthropicClient(
                api_key=config.api_key,
                base_url=config.base_url or self.settings.anthropic_base_url,
                model=model,
                timeout_seconds=self.settings.anthropic_timeout_seconds,
                max_tokens=self.settings.anthropic_max_tokens,
                chat_max_tokens=(
                    chat_output_cap(model, config.max_output_tokens)
                    or ANTHROPIC_UNKNOWN_MODEL_OUTPUT_TOKENS
                ),
                reasoning_effort=config.reasoning_effort,
                anthropic_version=self.settings.anthropic_version,
            )
        if config.provider == "gemini":
            # The official google-genai SDK. A chat call sends the endpoint's
            # explicit cap, else the catalog's maximum output; an unknown model
            # omits ``max_output_tokens`` and gets the model's own maximum.
            return GeminiClient(
                api_key=config.api_key,
                base_url=config.base_url or self.settings.gemini_base_url,
                model=model,
                timeout_seconds=self.settings.gemini_timeout_seconds,
                max_tokens=self.settings.gemini_max_tokens,
                chat_max_tokens=chat_output_cap(model, config.max_output_tokens),
                reasoning_effort=config.reasoning_effort,
                brief_reasoning_effort=lowest_effort("gemini", model),
            )
        if config.provider == "openai":
            # OpenAI's own API on the official openai SDK: the cap is sent as
            # ``max_completion_tokens``, ``temperature`` is never sent (its
            # reasoning models reject both the legacy field and a non-default
            # temperature), and there is no DeepSeek thinking switch.
            return DeepSeekClient(
                api_key=config.api_key,
                base_url=config.base_url or self.settings.openai_base_url,
                model=model,
                timeout_seconds=self.settings.openai_timeout_seconds,
                max_tokens=self.settings.openai_max_tokens,
                chat_max_tokens=chat_output_cap(model, config.max_output_tokens),
                temperature=self.settings.deepseek_temperature,
                supports_thinking=False,
                reasoning_effort=config.reasoning_effort,
                official_tokenizer=False,
                send_temperature=False,
                output_cap_field="max_completion_tokens",
                brief_reasoning_effort=lowest_effort("openai", model),
            )
        if config.provider == "openai-responses":
            # An OpenAI-compatible server's Responses API on the official
            # openai SDK: stateless (``store=False``, the whole conversation as
            # ``input``), the cap as ``max_output_tokens``, and the effort as
            # ``reasoning.effort`` without a temperature. It shares the
            # compatible kind's timeout, extraction budget, and temperature.
            return OpenAIResponsesClient(
                api_key=config.api_key,
                base_url=config.base_url or "",
                model=model,
                timeout_seconds=self.settings.deepseek_timeout_seconds,
                max_tokens=self.settings.deepseek_max_tokens,
                chat_max_tokens=chat_output_cap(model, config.max_output_tokens),
                temperature=self.settings.deepseek_temperature,
                reasoning_effort=config.reasoning_effort,
                brief_reasoning_effort=lowest_effort("openai-responses", model),
            )
        if config.provider == "mistral":
            # The official mistralai SDK: the effort as ``reasoning_effort``,
            # thinking chunks read as reasoning, retries and redirects off.
            return MistralClient(
                api_key=config.api_key,
                base_url=config.base_url or self.settings.mistral_base_url,
                model=model,
                timeout_seconds=self.settings.mistral_timeout_seconds,
                max_tokens=self.settings.mistral_max_tokens,
                chat_max_tokens=chat_output_cap(model, config.max_output_tokens),
                temperature=self.settings.deepseek_temperature,
                reasoning_effort=config.reasoning_effort,
                brief_reasoning_effort=lowest_effort("mistral", model),
            )
        if config.provider == "zai":
            # The official zai-sdk: the effort through GLM's ``thinking`` switch
            # and ``reasoning_effort``, ``reasoning_content`` read as
            # reasoning, retries and redirects off.
            return ZaiClient(
                api_key=config.api_key,
                base_url=config.base_url or self.settings.zai_base_url,
                model=model,
                timeout_seconds=self.settings.zai_timeout_seconds,
                max_tokens=self.settings.zai_max_tokens,
                chat_max_tokens=chat_output_cap(model, config.max_output_tokens),
                temperature=self.settings.deepseek_temperature,
                reasoning_effort=config.reasoning_effort,
                brief_reasoning_effort=lowest_effort("zai", model),
            )
        # OpenAI-compatible chat calls send the endpoint's explicit cap, else
        # the catalog's maximum output (a provider default can be far smaller);
        # an unknown model omits ``max_tokens`` and gets the provider's limit.
        return DeepSeekClient(
            api_key=config.api_key,
            base_url=config.base_url or self.settings.deepseek_base_url,
            model=model,
            timeout_seconds=self.settings.deepseek_timeout_seconds,
            max_tokens=self.settings.deepseek_max_tokens,
            chat_max_tokens=chat_output_cap(model, config.max_output_tokens),
            temperature=self.settings.deepseek_temperature,
            supports_thinking=config.provider == "deepseek",
            reasoning_effort=config.reasoning_effort,
            official_tokenizer=config.provider == "deepseek",
        )

    def build_embedder(self, config: ProviderConfig) -> EmbedderProtocol:
        if not config.enabled or config.provider not in EMBEDDING_TABLE_SPEC.allowed_providers:
            return DisabledEmbedder()
        if config.provider == "none":
            return DisabledEmbedder()
        problem = embedding_config_problem(config)
        model, base_url, dimension = config.model, config.base_url, config.dimension
        if problem is not None or not model:
            # The model and dimension are chosen only on the row; there is no
            # environment default to borrow, so an incomplete row is unusable.
            logger.error("The %s embedding row is unusable: %s", config.provider, problem)
            return DisabledEmbedder()
        if config.provider == "hashing":
            return HashingEmbedder(
                dimension=dimension or HASHING_DEFAULT_DIMENSION,
                model_name=model,
            )
        if not base_url or dimension is None:  # pragma: no cover - checked above
            return DisabledEmbedder()
        return OpenAICompatibleEmbedder(
            base_url=base_url,
            api_key=config.api_key,
            model=model,
            dimension=dimension,
            timeout_seconds=self.settings.embedding_timeout_seconds,
        )

    def build_web_client(self, config: ProviderConfig) -> WebClientProtocol:
        """Build a web client lazily so knowledge never imports web code at boot.

        The web-research slice owns ``app/infrastructure/web``. The imports are
        deferred here so knowledge can still boot while that slice does not
        exist; tests swap the real client out through the provider-tester seam,
        so no external request is made.
        """
        if not config.enabled or config.provider == "none" or not config.api_key:
            return NullWebClient()
        timeout_seconds = (
            self.settings.web_search_timeout_seconds
            if config.capability == CAPABILITY_WEB_SEARCH
            else self.settings.web_fetch_timeout_seconds
        )
        if config.provider == "exa":
            try:
                from app.infrastructure.web.exa_client import ExaWebClient
            except ImportError:  # The web slice is optional at boot time.
                logger.warning("Exa client is unavailable; web capabilities stay disabled.")
                return NullWebClient()
            return cast(
                WebClientProtocol,
                ExaWebClient(
                    api_key=config.api_key,
                    base_url=_web_base_url(
                        config,
                        default=self.settings.exa_base_url,
                        wrong_provider_defaults=(
                            "https://api.tavily.com",
                            "https://api.deepseek.com",
                        ),
                    ),
                    timeout_seconds=timeout_seconds,
                ),
            )
        if config.provider == "deepseek":
            try:
                from app.infrastructure.web.deepseek_web_client import DeepSeekWebClient
            except ImportError:  # The web slice is optional at boot time.
                logger.warning("DeepSeek client is unavailable; web capabilities stay disabled.")
                return NullWebClient()
            return cast(
                WebClientProtocol,
                DeepSeekWebClient(
                    api_key=config.api_key,
                    base_url=_web_base_url(
                        config,
                        default=self.settings.deepseek_base_url,
                        wrong_provider_defaults=(
                            "https://api.tavily.com",
                            "https://api.exa.ai",
                        ),
                    ),
                    timeout_seconds=timeout_seconds,
                ),
            )
        if config.provider != "tavily":
            return NullWebClient()
        try:
            from app.infrastructure.web.tavily_client import TavilyWebClient
        except ImportError:  # The web slice is optional at boot time.
            logger.warning("Tavily client is unavailable; web capabilities stay disabled.")
            return NullWebClient()
        return cast(
            WebClientProtocol,
            TavilyWebClient(
                api_key=config.api_key,
                base_url=_web_base_url(
                    config,
                    default=self.settings.tavily_base_url,
                    wrong_provider_defaults=(
                        "https://api.exa.ai",
                        "https://api.deepseek.com",
                    ),
                ),
                timeout_seconds=timeout_seconds,
                extract_depth=self.settings.tavily_extract_depth,
            ),
        )


def _web_base_url(
    config: ProviderConfig,
    *,
    default: str,
    wrong_provider_defaults: tuple[str, ...] = (),
) -> str:
    """Resolve a web provider origin, ignoring stale other-provider defaults."""
    base = (config.base_url or "").rstrip("/")
    stale = {value.rstrip("/") for value in wrong_provider_defaults}
    if not base or base in stale:
        return default
    return base


class ProviderClientTester(ProviderTesterProtocol):
    """Production connection tester built from the same factory as the runtime."""

    def __init__(self, factory: ProviderFactory, settings: Settings) -> None:
        self.factory = factory
        self.settings = settings

    async def test(
        self,
        capability: ProviderCapability,
        config: ProviderConfig,
    ) -> ProviderTestOutcome:
        if config.provider == "none":
            return ProviderTestOutcome(ok=False, detail="No provider is selected.")
        # A saved row may be inactive; the test must still exercise its settings.
        enabled_config = config.model_copy(update={"enabled": True})
        try:
            if capability == CAPABILITY_CHAT:
                generator = self.factory.build_text_generator(enabled_config)
                if not generator.configured:
                    return ProviderTestOutcome(ok=False, detail="No chat API key is configured.")
                await generator.complete_text(PROBE_SYSTEM_PROMPT, PROBE_USER_PROMPT)
            elif capability == CAPABILITY_EMBEDDING:
                problem = embedding_config_problem(enabled_config)
                if problem is not None:
                    return ProviderTestOutcome(ok=False, detail=problem)
                embedder = self.factory.build_embedder(enabled_config)
                if embedder.dimension <= 0:
                    return ProviderTestOutcome(ok=False, detail="Embeddings are disabled.")
                await embedder.embed(["Apsor Archive connection test"])
            elif capability == CAPABILITY_WEB_SEARCH:
                client = self.factory.build_web_client(enabled_config)
                if not client.configured:
                    return ProviderTestOutcome(
                        ok=False,
                        detail="No web search API key is configured.",
                    )
                await client.search(
                    "Apsor Archive connection test",
                    max_results=1,
                    search_depth="basic",
                    include_domains=[],
                    exclude_domains=[],
                    objective="Verify the configured web search provider connection.",
                )
            elif capability == CAPABILITY_WEB_FETCH:
                client = self.factory.build_web_client(enabled_config)
                if not client.configured:
                    return ProviderTestOutcome(
                        ok=False,
                        detail="No web fetch API key is configured.",
                    )
                await client.fetch("https://example.com", max_chars=500)
            else:  # pragma: no cover - ProviderCapability is exhaustive.
                return ProviderTestOutcome(ok=False, detail="Unknown capability.")
        except Exception as exc:  # A connection failure must return a result, never a 500.
            logger.warning("Provider test failed for %s: %s", capability, exc)
            return ProviderTestOutcome(
                ok=False,
                detail=str(exc) or "The provider request failed.",
            )
        return ProviderTestOutcome(ok=True, detail="Connected.")


__all__ = [
    "HASHING_DEFAULT_DIMENSION",
    "NullWebClient",
    "ProviderClientTester",
    "ProviderFactory",
    "embedding_config_problem",
    "provider_defaults_from_settings",
]
