"""HTTP contracts for account model assignments and chat endpoints.

No schema in this module carries key material. Endpoint rows expose a host name
only (never the full base URL) and a ``key_source`` derived from the stored
ciphertext or the provider-scoped environment key. Assignments expose the
stored endpoint ids, the endpoint values they resolve to, and advisory
warnings. An assignment never carries a model, an effort, or a key of its own.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ModelAssignmentSource = Literal["account", "unassigned"]
EndpointKeySource = Literal["database", "environment", "none"]

# The most extra endpoints root may grant one account.
MAX_GRANTED_ENDPOINTS = 50


class ModelPricingSchema(BaseModel):
    """USD per million tokens; ``cache_write`` is the five-minute write bucket."""

    model_config = ConfigDict(frozen=True)

    input: float
    output: float
    cache_write: float
    cache_read: float


class ModelAssignmentUpdateSchema(BaseModel):
    """Full replacement of one account's endpoint assignment.

    Every slot is an AI endpoint row id and nothing else: the model and the
    reasoning effort are always the endpoint's own, so the request has no
    model, effort, or key field (sending one is ``400 invalid_request``).
    ``chat_provider_config_id`` is required. A NULL
    ``aux_provider_config_id`` makes the auxiliary slot inherit the primary
    endpoint; a NULL backup means "no backup", except that while the auxiliary
    slot inherits, a NULL ``aux_backup_provider_config_id`` inherits the
    primary backup. The schedule slot (the account's daily schedules and
    their conversations) inherits the same way: a NULL
    ``schedule_provider_config_id`` is the primary endpoint and, while it is,
    a NULL ``schedule_backup_provider_config_id`` is the primary backup.
    ``granted_endpoint_ids`` lists the extra endpoints the account may choose
    for one conversation (endpoints already in one of its slots need no
    grant); the list replaces every stored grant. ``compaction_threshold_tokens``
    (the account's one total-context limit; NULL inherits the global value)
    matches the database CHECK.
    """

    model_config = ConfigDict(extra="forbid")

    chat_provider_config_id: int = Field(gt=0)
    aux_provider_config_id: int | None = Field(default=None, gt=0)
    chat_backup_provider_config_id: int | None = Field(default=None, gt=0)
    aux_backup_provider_config_id: int | None = Field(default=None, gt=0)
    schedule_provider_config_id: int | None = Field(default=None, gt=0)
    schedule_backup_provider_config_id: int | None = Field(default=None, gt=0)
    granted_endpoint_ids: list[int] = Field(
        default_factory=list,
        max_length=MAX_GRANTED_ENDPOINTS,
    )
    compaction_threshold_tokens: int | None = Field(
        default=None,
        ge=1_000,
        le=1_000_000,
    )

    @field_validator("granted_endpoint_ids")
    @classmethod
    def _unique_positive_ids(cls, value: list[int]) -> list[int]:
        if any(endpoint_id <= 0 for endpoint_id in value):
            raise ValueError("every granted endpoint id must be positive")
        if len(set(value)) != len(value):
            raise ValueError("granted endpoint ids must be unique")
        return value


class ModelAssignmentSchema(BaseModel):
    """One account assignment: stored endpoint ids, resolution, warnings.

    The ``*_provider_config_id`` fields are the stored endpoint ids (NULL is
    unassigned or inherited). ``aux_inherited`` / ``aux_backup_inherited`` and
    ``schedule_inherited`` / ``schedule_backup_inherited`` report the
    inheritance. The ``effective_*`` fields are the endpoint values actually
    sent after inheritance (an omitted effort is ``None``).
    ``granted_endpoint_ids`` are the stored per-conversation grants.
    """

    model_config = ConfigDict(frozen=True)

    user_id: int
    username: str
    chat_provider_config_id: int | None
    aux_provider_config_id: int | None
    chat_backup_provider_config_id: int | None
    aux_backup_provider_config_id: int | None
    aux_inherited: bool
    aux_backup_inherited: bool
    schedule_provider_config_id: int | None
    schedule_backup_provider_config_id: int | None
    schedule_inherited: bool
    schedule_backup_inherited: bool
    granted_endpoint_ids: list[int]
    chat_compaction_threshold_tokens: int | None
    chat_provider_label: str | None
    aux_provider_label: str | None
    chat_backup_provider_label: str | None
    aux_backup_provider_label: str | None
    schedule_provider_label: str | None
    schedule_backup_provider_label: str | None
    effective_chat_backup_model: str | None
    effective_chat_backup_provider: str | None
    effective_chat_backup_effort: str | None
    effective_aux_backup_model: str | None
    effective_aux_backup_provider: str | None
    effective_aux_backup_effort: str | None
    effective_chat_model: str | None
    effective_chat_provider: str
    effective_chat_effort: str | None
    effective_aux_model: str | None
    effective_aux_provider: str
    effective_aux_effort: str | None
    effective_schedule_model: str | None
    effective_schedule_provider: str
    effective_schedule_effort: str | None
    effective_schedule_backup_model: str | None
    effective_schedule_backup_provider: str | None
    effective_schedule_backup_effort: str | None
    effective_compaction_threshold_tokens: int | None
    chat_tier: str | None
    aux_tier: str | None
    chat_pricing: ModelPricingSchema | None
    aux_pricing: ModelPricingSchema | None
    source: ModelAssignmentSource
    degraded_reason: str | None
    warnings: list[str]
    updated_at: datetime


class SelectableEndpointSchema(BaseModel):
    """One endpoint the caller may choose for a conversation; no key or URL."""

    model_config = ConfigDict(frozen=True)

    id: int
    label: str
    model: str


class MyModelAssignmentSchema(ModelAssignmentSchema):
    """The caller's own assignment plus the endpoints it may choose.

    ``selectable_endpoints`` holds every granted endpoint and every endpoint
    assigned to one of the account's slots that is usable right now (active,
    not ``none``, keyed, with a model), ordered by label.
    """

    selectable_endpoints: list[SelectableEndpointSchema]


class ModelAssignmentListSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[ModelAssignmentSchema]


class ChatEndpointSchema(BaseModel):
    """One saved chat endpoint without key material or a full base URL."""

    model_config = ConfigDict(frozen=True)

    id: int
    label: str
    provider: str
    model: str | None
    base_url_host: str | None
    configured: bool
    key_source: EndpointKeySource
    is_active: bool
    priority: int
    max_output_tokens: int | None
    # The model above and this effort are what every account slot naming the
    # endpoint sends; ``reasoning_effort`` ``None`` omits the field.
    # ``model_version`` is a note for the operator only. ``verified_at`` is
    # when the endpoint last passed its save-time connection test.
    reasoning_effort: str | None = None
    model_version: str | None = None
    verified_at: datetime | None = None


class ChatEndpointListSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[ChatEndpointSchema]


class ModelCatalogEntrySchema(BaseModel):
    """One advisory catalog row; unknown models are legal and unpriced."""

    model_config = ConfigDict(frozen=True)

    model: str
    display_name: str
    provider: str
    tier: str | None
    context_window_tokens: int
    max_output_tokens: int
    supports_tools: bool
    supports_vision: bool
    pricing: ModelPricingSchema | None
    suggested_compaction_tokens: int | None
    status: str
    replacement_model: str | None


class ModelCatalogListSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[ModelCatalogEntrySchema]


class ReasoningEffortPresetSchema(BaseModel):
    """The documented reasoning-effort values of one model family.

    ``pattern`` is a JavaScript-compatible regular expression matched in full
    against the normalized model id (lower-cased, gateway ``vendor/`` prefix
    dropped, and on ``anthropic`` everything before ``claude-`` dropped).
    ``efforts`` is ordered from least to most reasoning and may be empty: the
    model accepts no effort, so the field must be omitted.
    """

    model_config = ConfigDict(frozen=True)

    key: str
    family: str
    providers: list[str]
    pattern: str
    efforts: list[str]
    provider_default: str | None
    recommended: str | None
    source_url: str


class ReasoningEffortPresetListSchema(BaseModel):
    """Every preset in match order, plus how each provider kind omits effort.

    ``omit_disables_thinking`` lists the provider kinds whose client turns an
    omitted effort into "thinking disabled" rather than the provider default.
    """

    model_config = ConfigDict(frozen=True)

    items: list[ReasoningEffortPresetSchema]
    omit_disables_thinking: list[str]


__all__ = [
    "MAX_GRANTED_ENDPOINTS",
    "ChatEndpointListSchema",
    "ChatEndpointSchema",
    "EndpointKeySource",
    "ModelAssignmentListSchema",
    "ModelAssignmentSchema",
    "ModelAssignmentSource",
    "ModelAssignmentUpdateSchema",
    "ModelCatalogEntrySchema",
    "ModelCatalogListSchema",
    "ModelPricingSchema",
    "MyModelAssignmentSchema",
    "ReasoningEffortPresetListSchema",
    "ReasoningEffortPresetSchema",
    "SelectableEndpointSchema",
]
