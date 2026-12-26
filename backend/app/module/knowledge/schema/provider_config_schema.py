"""HTTP schemas for the unified provider registry.

No schema in this module contains a plaintext API key.  ``api_key_hint`` and
``key_hint`` are the only key-derived values that may cross the HTTP boundary.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ProviderCapability = Literal["chat", "embedding", "web_search", "web_fetch"]
KeySource = Literal["database", "environment", "none"]
ProviderSource = Literal["database", "environment", "default"]
# The user message of one chat endpoint save test. It is sent once and never
# stored or logged; omitted, the test sends the default natural greeting.
EndpointTestPrompt = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]


class ProviderReadSchema(BaseModel):
    """Safe provider state; the API key is never included."""

    model_config = ConfigDict(frozen=True)

    id: int | None
    capability: ProviderCapability
    provider: str
    label: str
    model: str | None
    base_url: str | None
    dimension: int | None
    # Defaulted so a registry cache entry written by the previous release still
    # validates during a rolling deploy.
    max_output_tokens: int | None = None
    # Chat only: whether the endpoint's models accept image input. ``None``
    # means automatic (model catalog, then provider kind).
    supports_vision: bool | None = None
    # Chat only: the effort every account slot naming the endpoint sends
    # (``None`` omits the field), a free-text model-version note that is never
    # sent to a provider, and when the endpoint last passed its save test.
    reasoning_effort: str | None = None
    model_version: str | None = None
    verified_at: datetime | None = None
    is_active: bool
    priority: int
    configured: bool
    key_hint: str | None
    key_source: KeySource
    source: ProviderSource
    updated_at: datetime | None


class ProviderCapabilityReadSchema(BaseModel):
    """One capability group in the registry UI."""

    model_config = ConfigDict(frozen=True)

    capability: ProviderCapability
    title: str
    description: str
    allowed_providers: list[str]
    keyless_providers: list[str]
    default_base_url: str | None
    supports_model: bool
    supports_dimension: bool
    active: ProviderReadSchema | None
    chain: list[ProviderReadSchema]
    providers: list[ProviderReadSchema]


class ProviderRegistryReadSchema(BaseModel):
    """The complete registry plus vector/re-index advice."""

    model_config = ConfigDict(frozen=True)

    capabilities: list[ProviderCapabilityReadSchema]
    vector_enabled: bool
    reindex_required: bool


class ProviderCreateSchema(BaseModel):
    """Create one provider row; add it to the chain immediately by default.

    ``label`` is the endpoint's display name; a blank label falls back to the
    provider id so the stored name is never empty. ``reasoning_effort`` and
    ``model_version`` are chat-only; blank means "none". Saving a chat row
    runs a connection test first and is refused with ``422
    endpoint_test_failed`` when it fails. ``test_prompt`` replaces that test's
    user message (1 to 500 characters); it is sent once and never stored.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=32)
    label: str = Field(default="", max_length=80)
    model: str | None = Field(default=None, max_length=128)
    base_url: str | None = Field(default=None, max_length=500)
    dimension: int | None = Field(default=None, ge=16, le=4096)
    max_output_tokens: int | None = Field(default=None, ge=256, le=131072)
    supports_vision: bool | None = None
    reasoning_effort: str | None = Field(default=None, max_length=32)
    model_version: str | None = Field(default=None, max_length=64)
    api_key: str | None = Field(default=None, max_length=500)
    activate: bool = True
    test_prompt: EndpointTestPrompt | None = None


class ProviderUpdateSchema(BaseModel):
    """Full replacement of one provider row.

    Omit ``api_key`` to keep the stored key; set ``clear_api_key`` to remove it.
    ``activate`` defaults to ``False`` so editing an inactive saved provider
    never silently adds it to the chain; activation must be explicit.  When
    ``activate`` is false the row keeps its current active state and priority.
    When it is true on an inactive row, the row is appended to the chain.
    Saving a chat row runs a connection test first, exactly like create,
    with the same optional, unstored ``test_prompt``.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=32)
    label: str = Field(default="", max_length=80)
    model: str | None = Field(default=None, max_length=128)
    base_url: str | None = Field(default=None, max_length=500)
    dimension: int | None = Field(default=None, ge=16, le=4096)
    max_output_tokens: int | None = Field(default=None, ge=256, le=131072)
    supports_vision: bool | None = None
    reasoning_effort: str | None = Field(default=None, max_length=32)
    model_version: str | None = Field(default=None, max_length=64)
    api_key: str | None = Field(default=None, max_length=500)
    clear_api_key: bool = False
    activate: bool = False
    test_prompt: EndpointTestPrompt | None = None


class ProviderTestResultSchema(BaseModel):
    """The outcome of one provider connection test."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    capability: ProviderCapability
    provider_id: int
    provider: str
    label: str
    latency_ms: int
    detail: str


__all__ = [
    "KeySource",
    "ProviderCapability",
    "ProviderCapabilityReadSchema",
    "ProviderCreateSchema",
    "ProviderReadSchema",
    "ProviderRegistryReadSchema",
    "ProviderSource",
    "ProviderTestResultSchema",
    "ProviderUpdateSchema",
]
