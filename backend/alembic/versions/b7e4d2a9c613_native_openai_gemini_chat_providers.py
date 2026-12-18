"""chat endpoints accept the native openai and gemini provider kinds

Revision ID: b7e4d2a9c613
Revises: d31bd67b9ee5
Create Date: 2026-12-18 12:00:00.000000

Chat endpoints gain two provider kinds, each served by its vendor's official
SDK: ``openai`` (OpenAI's own API through the ``openai`` SDK, sending
``max_completion_tokens`` and no ``temperature``) and ``gemini`` (the Gemini
API through the ``google-genai`` SDK).

Upgrade widens ``ck_chat_provider_config_provider_valid`` to include both.

Downgrade restores the previous list. It refuses to run while a chat endpoint
row still names ``openai`` or ``gemini``, because rewriting those rows to
another kind would silently send their key and model to a different API;
reassign or delete them first (the same rule the Anthropic widening used).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7e4d2a9c613"
down_revision: str | None = "d31bd67b9ee5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_chat_provider_config_provider_valid"
_CHAT_PROVIDERS_WITH_NATIVE = (
    "provider IN ('anthropic', 'deepseek', 'gemini', 'openai', 'openai-compatible', 'none')"
)
_CHAT_PROVIDERS_BEFORE = "provider IN ('anthropic', 'deepseek', 'openai-compatible', 'none')"


def _replace_check(condition: str) -> None:
    # ``op.f`` marks the name as final; without it the metadata naming
    # convention prefixes the constraint a second time.
    op.drop_constraint(op.f(_CONSTRAINT), "chat_provider_config", type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), "chat_provider_config", condition)


def _require_no_native_rows() -> None:
    """Refuse to restore a provider CHECK that would reject existing rows."""
    exists = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM chat_provider_config WHERE provider IN ('openai', 'gemini') LIMIT 1"
            )
        )
        .first()
    )
    if exists is not None:
        raise RuntimeError(
            "cannot downgrade b7e4d2a9c613 while a chat_provider_config row has "
            "provider='openai' or provider='gemini'; reassign or delete those rows first"
        )


def upgrade() -> None:
    _replace_check(_CHAT_PROVIDERS_WITH_NATIVE)


def downgrade() -> None:
    _require_no_native_rows()
    _replace_check(_CHAT_PROVIDERS_BEFORE)
