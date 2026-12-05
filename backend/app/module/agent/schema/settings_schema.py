"""Request and response contracts for agent runtime settings."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.module.agent.domain.agent_domain import (
    MAX_COMPACTION_BUDGET_CHARS,
    MAX_COMPACTION_DISPLAY_SUMMARY_CHARS,
    MAX_COMPACTION_LAST_USER_PERCENT,
    MAX_COMPACTION_TRIGGER_PERCENT,
    MIN_COMPACTION_BUDGET_CHARS,
    MIN_COMPACTION_DISPLAY_SUMMARY_CHARS,
    MIN_COMPACTION_LAST_USER_PERCENT,
    MIN_COMPACTION_TRIGGER_PERCENT,
)

AgentSettingsSource = Literal["database", "default"]


class AgentSettingsValuesSchema(BaseModel):
    """One complete, validated set of agent runtime limits.

    Every field is required so ``PUT /api/v1/agent/settings`` always writes a
    full snapshot instead of silently resetting omitted fields to defaults.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    compaction_threshold_tokens: int = Field(ge=1_000, le=1_000_000)
    context_window_tokens: int = Field(ge=8_000, le=2_000_000)
    max_parallel_tools: int = Field(ge=1, le=24)
    max_tool_result_chars: int = Field(ge=1_000, le=200_000)
    max_page_context_chars: int = Field(ge=500, le=50_000)
    # The character budget of a compaction's mechanical parts and the share
    # (percent) of it kept verbatim for the latest user request; a third of the
    # remainder goes to the earlier-request log and two thirds bound the
    # deterministic fallback summary.
    compaction_budget_chars: int = Field(
        ge=MIN_COMPACTION_BUDGET_CHARS, le=MAX_COMPACTION_BUDGET_CHARS
    )
    compaction_last_user_percent: int = Field(
        ge=MIN_COMPACTION_LAST_USER_PERCENT, le=MAX_COMPACTION_LAST_USER_PERCENT
    )
    # Soft target of the display summary of a model-written compaction; a
    # longer summary is kept whole as the full summary in the history.
    compaction_display_summary_chars: int = Field(
        ge=MIN_COMPACTION_DISPLAY_SUMMARY_CHARS, le=MAX_COMPACTION_DISPLAY_SUMMARY_CHARS
    )
    # Share (percent) of the compaction threshold at which the agent is asked
    # to write its own handoff note, leaving room for the compaction turn.
    compaction_trigger_percent: int = Field(
        ge=MIN_COMPACTION_TRIGGER_PERCENT, le=MAX_COMPACTION_TRIGGER_PERCENT
    )
    # Operator-editable instruction text for the deterministic compaction entry.
    # The placeholder invariant is enforced by AgentRuntimeConfig so a bad
    # template becomes 422 compaction_prompt_invalid instead of a generic
    # request-validation error.
    compaction_prompt: str = Field(min_length=1, max_length=20_000)
    compaction_max_output_tokens: int = Field(ge=256, le=16_384)
    model_escalation_enabled: bool
    agent_max_output_tokens: int = Field(ge=256, le=131_072)
    auto_compaction_enabled: bool
    parallel_tools_enabled: bool
    save_memory_requires_approval: bool
    chat_attachment_staged_ttl_hours: int = Field(ge=1, le=168)
    chat_attachment_cleanup_interval_seconds: int = Field(ge=60, le=86_400)
    max_plot_points: int = Field(ge=100, le=50_000)
    max_plot_bytes: int = Field(ge=10_000, le=2_000_000)
    max_plot_nodes: int = Field(ge=1_000, le=500_000)

    @model_validator(mode="after")
    def _cross_field_ranges(self) -> Self:
        """Enforce the invariants a single-field range cannot express."""
        if self.compaction_threshold_tokens >= self.context_window_tokens:
            raise ValueError(
                "compaction_threshold_tokens must be less than context_window_tokens."
            )
        if self.max_plot_nodes < self.max_plot_points:
            raise ValueError(
                "max_plot_nodes must be greater than or equal to max_plot_points."
            )
        return self


class AgentSettingsUpdateSchema(AgentSettingsValuesSchema):
    """Replace the whole stored runtime configuration."""


class AgentSettingsReadSchema(BaseModel):
    """The effective config, the defaults, and where the config came from."""

    model_config = ConfigDict(frozen=True)

    config: AgentSettingsValuesSchema
    defaults: AgentSettingsValuesSchema
    source: AgentSettingsSource
    updated_at: datetime | None


__all__ = [
    "AgentSettingsReadSchema",
    "AgentSettingsSource",
    "AgentSettingsUpdateSchema",
    "AgentSettingsValuesSchema",
]
