"""Immutable runtime limits for the agent turn loop.

The database stores the mutable source of truth. A request loads it once into
this frozen value object and passes that snapshot to ``AgentService``, so an
active SSE run never observes a settings change made by another request.

Provider and model selection are deliberately absent: they remain in the
database-backed AI runtime settings (``/api/v1/settings/ai``) so there is only
one source of truth for which model answers.
"""

from dataclasses import dataclass

from app.module.agent.domain.agent_domain import (
    AUTO_COMPACTION_ENABLED,
    CHAT_ATTACHMENT_CLEANUP_INTERVAL_SECONDS,
    CHAT_ATTACHMENT_STAGED_TTL_HOURS,
    COMPACTION_BUDGET_CHARS,
    COMPACTION_DISPLAY_SUMMARY_CHARS,
    COMPACTION_LAST_USER_PERCENT,
    COMPACTION_MAX_OUTPUT_TOKENS,
    COMPACTION_THRESHOLD_TOKENS,
    COMPACTION_TRIGGER_PERCENT,
    CONTEXT_WINDOW_TOKENS,
    DEFAULT_COMPACTION_PROMPT,
    MAX_COMPACTION_BUDGET_CHARS,
    MAX_COMPACTION_DISPLAY_SUMMARY_CHARS,
    MAX_COMPACTION_LAST_USER_PERCENT,
    MAX_COMPACTION_TRIGGER_PERCENT,
    MAX_PAGE_CONTEXT_CHARS,
    MAX_PARALLEL_TOOLS,
    MAX_PLOT_BYTES,
    MAX_PLOT_NODES,
    MAX_PLOT_POINTS,
    MAX_TOOL_RESULT_CHARS,
    MIN_COMPACTION_BUDGET_CHARS,
    MIN_COMPACTION_DISPLAY_SUMMARY_CHARS,
    MIN_COMPACTION_LAST_USER_PERCENT,
    MIN_COMPACTION_TRIGGER_PERCENT,
    PARALLEL_TOOLS_ENABLED,
    SAVE_MEMORY_REQUIRES_APPROVAL,
    split_compaction_budget,
)
from app.module.agent.domain.compaction_domain import validate_compaction_template


@dataclass(frozen=True)
class AgentRuntimeConfig:
    """One validated, immutable snapshot of the agent runtime limits."""

    compaction_threshold_tokens: int = COMPACTION_THRESHOLD_TOKENS
    context_window_tokens: int = CONTEXT_WINDOW_TOKENS
    max_parallel_tools: int = MAX_PARALLEL_TOOLS
    max_tool_result_chars: int = MAX_TOOL_RESULT_CHARS
    max_page_context_chars: int = MAX_PAGE_CONTEXT_CHARS
    compaction_budget_chars: int = COMPACTION_BUDGET_CHARS
    compaction_last_user_percent: int = COMPACTION_LAST_USER_PERCENT
    compaction_display_summary_chars: int = COMPACTION_DISPLAY_SUMMARY_CHARS
    compaction_trigger_percent: int = COMPACTION_TRIGGER_PERCENT
    model_escalation_enabled: bool = True
    compaction_prompt: str = DEFAULT_COMPACTION_PROMPT
    compaction_max_output_tokens: int = COMPACTION_MAX_OUTPUT_TOKENS
    agent_max_output_tokens: int = 64_000
    auto_compaction_enabled: bool = AUTO_COMPACTION_ENABLED
    parallel_tools_enabled: bool = PARALLEL_TOOLS_ENABLED
    save_memory_requires_approval: bool = SAVE_MEMORY_REQUIRES_APPROVAL
    chat_attachment_staged_ttl_hours: int = CHAT_ATTACHMENT_STAGED_TTL_HOURS
    chat_attachment_cleanup_interval_seconds: int = (
        CHAT_ATTACHMENT_CLEANUP_INTERVAL_SECONDS
    )
    max_plot_points: int = MAX_PLOT_POINTS
    max_plot_bytes: int = MAX_PLOT_BYTES
    max_plot_nodes: int = MAX_PLOT_NODES

    def __post_init__(self) -> None:
        """Reject values the database constraints also reject."""
        ranges = (
            (
                "compaction_threshold_tokens",
                self.compaction_threshold_tokens,
                1_000,
                1_000_000,
            ),
            (
                "context_window_tokens",
                self.context_window_tokens,
                8_000,
                2_000_000,
            ),
            ("max_parallel_tools", self.max_parallel_tools, 1, 24),
            ("max_tool_result_chars", self.max_tool_result_chars, 1_000, 200_000),
            ("max_page_context_chars", self.max_page_context_chars, 500, 50_000),
            (
                "compaction_budget_chars",
                self.compaction_budget_chars,
                MIN_COMPACTION_BUDGET_CHARS,
                MAX_COMPACTION_BUDGET_CHARS,
            ),
            (
                "compaction_last_user_percent",
                self.compaction_last_user_percent,
                MIN_COMPACTION_LAST_USER_PERCENT,
                MAX_COMPACTION_LAST_USER_PERCENT,
            ),
            (
                "compaction_display_summary_chars",
                self.compaction_display_summary_chars,
                MIN_COMPACTION_DISPLAY_SUMMARY_CHARS,
                MAX_COMPACTION_DISPLAY_SUMMARY_CHARS,
            ),
            (
                "compaction_trigger_percent",
                self.compaction_trigger_percent,
                MIN_COMPACTION_TRIGGER_PERCENT,
                MAX_COMPACTION_TRIGGER_PERCENT,
            ),
            (
                "compaction_max_output_tokens",
                self.compaction_max_output_tokens,
                256,
                16_384,
            ),
            (
                "agent_max_output_tokens",
                self.agent_max_output_tokens,
                256,
                131_072,
            ),
            (
                "chat_attachment_staged_ttl_hours",
                self.chat_attachment_staged_ttl_hours,
                1,
                168,
            ),
            (
                "chat_attachment_cleanup_interval_seconds",
                self.chat_attachment_cleanup_interval_seconds,
                60,
                86_400,
            ),
            ("max_plot_points", self.max_plot_points, 100, 50_000),
            ("max_plot_bytes", self.max_plot_bytes, 10_000, 2_000_000),
            ("max_plot_nodes", self.max_plot_nodes, 1_000, 500_000),
        )
        for name, value, minimum, maximum in ranges:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{name} must be an integer.")
            if value < minimum or value > maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}.")
        if not isinstance(self.compaction_prompt, str):
            raise ValueError("compaction_prompt must be a string.")
        if not 1 <= len(self.compaction_prompt) <= 20_000:
            raise ValueError(
                "compaction_prompt must be between 1 and 20000 characters."
            )
        try:
            validate_compaction_template(self.compaction_prompt)
        except ValueError as exc:
            raise ValueError(f"compaction_prompt is invalid: {exc}") from exc
        if self.compaction_threshold_tokens >= self.context_window_tokens:
            raise ValueError(
                "compaction_threshold_tokens must be less than context_window_tokens."
            )
        if self.max_plot_nodes < self.max_plot_points:
            raise ValueError("max_plot_nodes must be greater than or equal to max_plot_points.")

    @property
    def compaction_trigger_tokens(self) -> int:
        """Estimated tokens at which the agent writes its own handoff note.

        It is ``compaction_trigger_percent`` of the (account-effective)
        ``compaction_threshold_tokens``, so the compaction turn has room for
        its tool results and the note before the threshold itself.
        """
        return max(1, self.compaction_threshold_tokens * self.compaction_trigger_percent // 100)

    @property
    def max_compaction_last_user_chars(self) -> int:
        """Characters kept verbatim from the latest user request."""
        return split_compaction_budget(
            self.compaction_budget_chars, self.compaction_last_user_percent
        )[0]

    @property
    def max_compaction_requests_chars(self) -> int:
        """Characters for the ``<user_requests>`` log of earlier requests."""
        return split_compaction_budget(
            self.compaction_budget_chars, self.compaction_last_user_percent
        )[1]

    @property
    def max_compaction_summary_chars(self) -> int:
        """Characters for the deterministic (fallback) summary of earlier turns.

        A model-written summary uses ``compaction_display_summary_chars``.
        """
        return split_compaction_budget(
            self.compaction_budget_chars, self.compaction_last_user_percent
        )[2]


__all__ = ["AgentRuntimeConfig"]
