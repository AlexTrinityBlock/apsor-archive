"""Database-backed singleton for agent runtime limits."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Integer, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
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
    MAX_PAGE_CONTEXT_CHARS,
    MAX_PARALLEL_TOOLS,
    MAX_PLOT_BYTES,
    MAX_PLOT_NODES,
    MAX_PLOT_POINTS,
    MAX_TOOL_RESULT_CHARS,
    PARALLEL_TOOLS_ENABLED,
    SAVE_MEMORY_REQUIRES_APPROVAL,
)
from app.shared.time import utcnow


class AgentConfigModel(Base):
    """One row (id=1) whose columns are the effective agent runtime limits.

    Provider and model are intentionally not stored here; they belong to the
    existing AI settings row so the model selection has a single source of truth.
    """

    __tablename__ = "agent_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "compaction_threshold_tokens BETWEEN 1000 AND 1000000",
            name="compaction_threshold_tokens_range",
        ),
        CheckConstraint(
            "context_window_tokens BETWEEN 8000 AND 2000000",
            name="context_window_tokens_range",
        ),
        CheckConstraint(
            "max_parallel_tools BETWEEN 1 AND 24",
            name="max_parallel_tools_range",
        ),
        CheckConstraint(
            "max_tool_result_chars BETWEEN 1000 AND 200000",
            name="max_tool_result_chars_range",
        ),
        CheckConstraint(
            "max_page_context_chars BETWEEN 500 AND 50000",
            name="max_page_context_chars_range",
        ),
        CheckConstraint(
            "compaction_budget_chars BETWEEN 8000 AND 40000",
            name="compaction_budget_chars_range",
        ),
        CheckConstraint(
            "compaction_last_user_percent BETWEEN 10 AND 70",
            name="compaction_last_user_percent_range",
        ),
        CheckConstraint(
            "compaction_display_summary_chars BETWEEN 2000 AND 40000",
            name="compaction_display_summary_chars_range",
        ),
        CheckConstraint(
            "compaction_trigger_percent BETWEEN 50 AND 95",
            name="compaction_trigger_percent_range",
        ),
        CheckConstraint(
            "compaction_max_output_tokens BETWEEN 256 AND 16384",
            name="compaction_max_output_tokens",
        ),
        CheckConstraint(
            "agent_max_output_tokens BETWEEN 256 AND 131072",
            name="agent_max_output_tokens",
        ),
        CheckConstraint(
            "char_length(compaction_prompt) BETWEEN 1 AND 20000",
            name="compaction_prompt_length",
        ),
        CheckConstraint(
            "position('{max_output_tokens}' IN compaction_prompt) > 0",
            name="compaction_prompt_placeholder",
        ),
        CheckConstraint(
            "chat_attachment_staged_ttl_hours BETWEEN 1 AND 168",
            name="chat_attachment_staged_ttl_range",
        ),
        CheckConstraint(
            "chat_attachment_cleanup_interval_seconds BETWEEN 60 AND 86400",
            name="chat_attachment_cleanup_interval_range",
        ),
        CheckConstraint(
            "max_plot_points BETWEEN 100 AND 50000",
            name="max_plot_points_range",
        ),
        CheckConstraint(
            "max_plot_bytes BETWEEN 10000 AND 2000000",
            name="max_plot_bytes_range",
        ),
        CheckConstraint(
            "max_plot_nodes BETWEEN 1000 AND 500000",
            name="max_plot_nodes_range",
        ),
        CheckConstraint(
            "max_plot_nodes >= max_plot_points",
            name="plot_nodes_at_least_points",
        ),
        CheckConstraint(
            "compaction_threshold_tokens < context_window_tokens",
            name="compaction_below_context",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    compaction_threshold_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=COMPACTION_THRESHOLD_TOKENS,
        server_default=text(str(COMPACTION_THRESHOLD_TOKENS)),
    )
    context_window_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=CONTEXT_WINDOW_TOKENS,
        server_default=text(str(CONTEXT_WINDOW_TOKENS)),
    )
    max_parallel_tools: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=MAX_PARALLEL_TOOLS,
        server_default=text(str(MAX_PARALLEL_TOOLS)),
    )
    max_tool_result_chars: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=MAX_TOOL_RESULT_CHARS,
        server_default=text(str(MAX_TOOL_RESULT_CHARS)),
    )
    max_page_context_chars: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=MAX_PAGE_CONTEXT_CHARS,
        server_default=text(str(MAX_PAGE_CONTEXT_CHARS)),
    )
    # Characters of the mechanical compaction parts and the percent of them
    # kept verbatim for the latest user request (``split_compaction_budget``);
    # the rest sizes the request log and the deterministic fallback summary.
    compaction_budget_chars: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=COMPACTION_BUDGET_CHARS,
        server_default=text(str(COMPACTION_BUDGET_CHARS)),
    )
    compaction_last_user_percent: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=COMPACTION_LAST_USER_PERCENT,
        server_default=text(str(COMPACTION_LAST_USER_PERCENT)),
    )
    # Soft target of the display summary a model-written compaction shows in
    # context; a longer summary is kept whole as the full summary in history.
    compaction_display_summary_chars: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=COMPACTION_DISPLAY_SUMMARY_CHARS,
        server_default=text(str(COMPACTION_DISPLAY_SUMMARY_CHARS)),
    )
    # Share of the compaction threshold at which the agent is asked to write
    # its own handoff note, leaving room for the compaction turn itself.
    compaction_trigger_percent: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=COMPACTION_TRIGGER_PERCENT,
        server_default=text(str(COMPACTION_TRIGGER_PERCENT)),
    )
    model_escalation_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    # Root-editable instruction text rendered into the deterministic compaction
    # entry. The migration and the ORM share the domain default so a fresh row
    # and a rendered template never drift.
    compaction_prompt: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=DEFAULT_COMPACTION_PROMPT,
        server_default=DEFAULT_COMPACTION_PROMPT,
    )
    compaction_max_output_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=COMPACTION_MAX_OUTPUT_TOKENS,
        server_default=text(str(COMPACTION_MAX_OUTPUT_TOKENS)),
    )
    agent_max_output_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=64_000,
        server_default=text("64000"),
    )
    auto_compaction_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=AUTO_COMPACTION_ENABLED,
        server_default=text("true" if AUTO_COMPACTION_ENABLED else "false"),
    )
    parallel_tools_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=PARALLEL_TOOLS_ENABLED,
        server_default=text("true" if PARALLEL_TOOLS_ENABLED else "false"),
    )
    save_memory_requires_approval: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=SAVE_MEMORY_REQUIRES_APPROVAL,
        server_default=text("true" if SAVE_MEMORY_REQUIRES_APPROVAL else "false"),
    )
    chat_attachment_staged_ttl_hours: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=CHAT_ATTACHMENT_STAGED_TTL_HOURS,
        server_default=text(str(CHAT_ATTACHMENT_STAGED_TTL_HOURS)),
    )
    chat_attachment_cleanup_interval_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=CHAT_ATTACHMENT_CLEANUP_INTERVAL_SECONDS,
        server_default=text(str(CHAT_ATTACHMENT_CLEANUP_INTERVAL_SECONDS)),
    )
    max_plot_points: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=MAX_PLOT_POINTS,
        server_default=text(str(MAX_PLOT_POINTS)),
    )
    max_plot_bytes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=MAX_PLOT_BYTES,
        server_default=text(str(MAX_PLOT_BYTES)),
    )
    max_plot_nodes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=MAX_PLOT_NODES,
        server_default=text(str(MAX_PLOT_NODES)),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("now()"),
    )


__all__ = ["AgentConfigModel"]
