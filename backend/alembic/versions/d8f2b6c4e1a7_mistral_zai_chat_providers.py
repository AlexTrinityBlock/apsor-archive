"""chat endpoints accept the native mistral and zai provider kinds

Revision ID: d8f2b6c4e1a7
Revises: c5e1a9d3f7b2
Create Date: 2026-12-26 18:00:00.000000

Chat endpoints gain two provider kinds, each served by its vendor's official
SDK: ``mistral`` (the Mistral API through the ``mistralai`` SDK) and ``zai``
(Z.ai's GLM API through the ``zai-sdk`` SDK).

Upgrade widens ``ck_chat_provider_config_provider_valid`` to include both.

Downgrade restores the previous list. It refuses to run while a chat endpoint
row still names ``mistral`` or ``zai``, because rewriting those rows to another
kind would silently send their key and model through a different API;
reassign or delete them first (the same rule the earlier widenings used).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f2b6c4e1a7"
down_revision: str | None = "c5e1a9d3f7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_chat_provider_config_provider_valid"
_CHAT_PROVIDERS_WITH_VENDORS = (
    "provider IN ('anthropic', 'deepseek', 'gemini', 'mistral', 'openai', "
    "'openai-compatible', 'openai-responses', 'zai', 'none')"
)
_CHAT_PROVIDERS_BEFORE = (
    "provider IN ('anthropic', 'deepseek', 'gemini', 'openai', "
    "'openai-compatible', 'openai-responses', 'none')"
)


def _replace_check(condition: str) -> None:
    # ``op.f`` marks the name as final; without it the metadata naming
    # convention prefixes the constraint a second time.
    op.drop_constraint(op.f(_CONSTRAINT), "chat_provider_config", type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), "chat_provider_config", condition)


def _require_no_vendor_rows() -> None:
    """Refuse to restore a provider CHECK that would reject existing rows."""
    exists = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM chat_provider_config WHERE provider IN ('mistral', 'zai') LIMIT 1"
            )
        )
        .first()
    )
    if exists is not None:
        raise RuntimeError(
            "cannot downgrade d8f2b6c4e1a7 while a chat_provider_config row has "
            "provider='mistral' or provider='zai'; reassign or delete those rows first"
        )


def upgrade() -> None:
    _replace_check(_CHAT_PROVIDERS_WITH_VENDORS)


def downgrade() -> None:
    _require_no_vendor_rows()
    _replace_check(_CHAT_PROVIDERS_BEFORE)
