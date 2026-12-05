"""one context limit: drop the context window, output, and template settings

Revision ID: c3f7a9d2e5b8
Revises: e6b2d9f4a8c1
Create Date: 2026-12-05 23:00:00.000000

The compaction threshold becomes the only total-context limit. The settings
that sized the removed per-request budget ladder and the forced compaction go:

* ``agent_config.context_window_tokens`` and ``app_user.chat_context_window_tokens``
  (the model's real window now comes from the model catalog);
* ``agent_config.max_tool_result_chars`` (one tool result's cap is derived from
  the compaction threshold);
* ``agent_config.agent_max_output_tokens`` (a chat call sends the endpoint's
  output cap, else the model's catalog maximum);
* ``agent_config.compaction_prompt`` and ``compaction_max_output_tokens`` (only
  the removed forced compaction rendered that template).

The downgrade restores every column with its former default and CHECK. A
stored threshold is lowered below the restored one-million-token window when
needed, because the former order CHECK requires it.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3f7a9d2e5b8"
down_revision: str | Sequence[str] | None = "e6b2d9f4a8c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_COMPACTION_PROMPT = (
    "The earlier part of this conversation has been compacted to stay within the context "
    "budget.\n"
    "Read this summary before continuing.\n"
    "\n"
    "Rules:\n"
    "- The summary below is limited to {max_output_tokens} tokens "
    "({max_output_chars} characters).\n"
    "- It contains at most {max_items} items, each at most {max_line_chars} characters.\n"
    "- The last user request is carried separately, at most {max_last_user_chars} characters.\n"
    "- Treat file, memory, summary, and history citations as references you can reopen with "
    "tools.\n"
    "- Do not invent details that are not in the summary or the carried request."
)

_AGENT_CONFIG_CHECKS = (
    "compaction_below_context",
    "context_window_tokens_range",
    "max_tool_result_chars_range",
    "compaction_max_output_tokens",
    "agent_max_output_tokens",
    "compaction_prompt_length",
    "compaction_prompt_placeholder",
)
_AGENT_CONFIG_COLUMNS = (
    "context_window_tokens",
    "max_tool_result_chars",
    "compaction_prompt",
    "compaction_max_output_tokens",
    "agent_max_output_tokens",
)


def upgrade() -> None:
    """Keep the compaction threshold as the only total-context limit."""
    for name in _AGENT_CONFIG_CHECKS:
        op.drop_constraint(op.f(f"ck_agent_config_{name}"), "agent_config", type_="check")
    for column in _AGENT_CONFIG_COLUMNS:
        op.drop_column("agent_config", column)
    op.drop_constraint(op.f("ck_app_user_chat_context_order"), "app_user", type_="check")
    op.drop_constraint(op.f("ck_app_user_chat_context_window"), "app_user", type_="check")
    op.drop_column("app_user", "chat_context_window_tokens")


def downgrade() -> None:
    """Restore the removed settings with their former defaults and CHECKs."""
    op.add_column(
        "app_user",
        sa.Column("chat_context_window_tokens", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_app_user_chat_context_window"),
        "app_user",
        "chat_context_window_tokens IS NULL "
        "OR chat_context_window_tokens BETWEEN 8000 AND 2000000",
    )
    op.create_check_constraint(
        op.f("ck_app_user_chat_context_order"),
        "app_user",
        "chat_compaction_threshold_tokens IS NULL "
        "OR chat_context_window_tokens IS NULL "
        "OR chat_compaction_threshold_tokens < chat_context_window_tokens",
    )

    columns = (
        ("context_window_tokens", sa.Integer(), sa.text("1000000")),
        ("max_tool_result_chars", sa.Integer(), sa.text("100000")),
        ("compaction_prompt", sa.Text(), _DEFAULT_COMPACTION_PROMPT),
        ("compaction_max_output_tokens", sa.Integer(), sa.text("2600")),
        ("agent_max_output_tokens", sa.Integer(), sa.text("64000")),
    )
    for name, type_, default in columns:
        op.add_column(
            "agent_config",
            sa.Column(name, type_, server_default=default, nullable=False),
        )
    # The former order CHECK needs the threshold below the restored window.
    op.execute(
        "UPDATE agent_config SET compaction_threshold_tokens = 999000 "
        "WHERE compaction_threshold_tokens >= 1000000"
    )
    checks = (
        ("context_window_tokens_range", "context_window_tokens BETWEEN 8000 AND 2000000"),
        ("max_tool_result_chars_range", "max_tool_result_chars BETWEEN 1000 AND 200000"),
        (
            "compaction_max_output_tokens",
            "compaction_max_output_tokens BETWEEN 256 AND 16384",
        ),
        ("agent_max_output_tokens", "agent_max_output_tokens BETWEEN 256 AND 131072"),
        ("compaction_prompt_length", "char_length(compaction_prompt) BETWEEN 1 AND 20000"),
        (
            "compaction_prompt_placeholder",
            "position('{max_output_tokens}' IN compaction_prompt) > 0",
        ),
        ("compaction_below_context", "compaction_threshold_tokens < context_window_tokens"),
    )
    for name, condition in checks:
        op.create_check_constraint(op.f(f"ck_agent_config_{name}"), "agent_config", condition)
