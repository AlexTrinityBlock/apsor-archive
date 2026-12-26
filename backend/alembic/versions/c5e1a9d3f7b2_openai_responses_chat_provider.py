"""chat endpoints accept the openai-responses provider kind

Revision ID: c5e1a9d3f7b2
Revises: b6d2e8f4a1c9
Create Date: 2026-12-26 12:00:00.000000

Chat endpoints gain the ``openai-responses`` provider kind: an
OpenAI-compatible server's Responses API (``/v1/responses``) through the
official ``openai`` SDK. The ``openai-compatible`` kind stays on Chat
Completions.

Upgrade widens ``ck_chat_provider_config_provider_valid`` to include it.

Downgrade restores the previous list. It refuses to run while a chat endpoint
row still names ``openai-responses``, because rewriting those rows to another
kind would silently send their key and model through a different API;
reassign or delete them first (the same rule the earlier widenings used).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5e1a9d3f7b2"
down_revision: str | None = "b6d2e8f4a1c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_chat_provider_config_provider_valid"
_CHAT_PROVIDERS_WITH_RESPONSES = (
    "provider IN ('anthropic', 'deepseek', 'gemini', 'openai', "
    "'openai-compatible', 'openai-responses', 'none')"
)
_CHAT_PROVIDERS_BEFORE = (
    "provider IN ('anthropic', 'deepseek', 'gemini', 'openai', 'openai-compatible', 'none')"
)


def _replace_check(condition: str) -> None:
    # ``op.f`` marks the name as final; without it the metadata naming
    # convention prefixes the constraint a second time.
    op.drop_constraint(op.f(_CONSTRAINT), "chat_provider_config", type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), "chat_provider_config", condition)


def _require_no_responses_rows() -> None:
    """Refuse to restore a provider CHECK that would reject existing rows."""
    exists = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM chat_provider_config WHERE provider = 'openai-responses' LIMIT 1"
            )
        )
        .first()
    )
    if exists is not None:
        raise RuntimeError(
            "cannot downgrade c5e1a9d3f7b2 while a chat_provider_config row has "
            "provider='openai-responses'; reassign or delete those rows first"
        )


def upgrade() -> None:
    _replace_check(_CHAT_PROVIDERS_WITH_RESPONSES)


def downgrade() -> None:
    _require_no_responses_rows()
    _replace_check(_CHAT_PROVIDERS_BEFORE)
