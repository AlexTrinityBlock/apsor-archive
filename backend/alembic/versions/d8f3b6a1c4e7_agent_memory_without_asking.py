"""seeded prompt: the agent saves its own memory without asking

Revision ID: d8f3b6a1c4e7
Revises: c5e9a3f7d1b4
Create Date: 2026-12-02 16:00:00.000000

``archive-agent-v34``: the seeded ``Instructions`` system prompt section said
to call ``save_memory`` only when the user explicitly asks and confirms the
wording. Since ``archive-tools-v29`` that rule holds only for the person's
archive (``subject="user"``); the agent's own memory (``subject="agent"``) is
written whenever the agent wants to remember something, with no approval. The
line now says both.

The seeded line is replaced in place only when the row still holds it exactly,
so a row root edited is left alone and logged by id and title, never by
content. The downgrade restores the exact previous text the same way. Existing
conversations keep their frozen system entry; librarian conversations receive
the new persona rules through the one-time guidance refresh.

This revision touches only ``system_prompt_section`` and has no schema
dependency.
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f3b6a1c4e7"
down_revision: str | Sequence[str] | None = "c5e9a3f7d1b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_TITLE = "Instructions"
_OLD = (
    "- Call save_memory only when the user explicitly asks you to save or "
    "remember something and confirms the wording. Never auto-save "
    "inferred, speculative, or unconfirmed content."
)
_NEW = (
    "- Your own memory is yours: whenever you learn, notice, or decide "
    "something you want to remember, save it at once with save_memory and "
    'subject "agent". It needs no permission or approval, so never ask '
    "first; keep it current by superseding or retiring your own memories. "
    'The person\'s archive (subject "user") is different: write there only '
    "when the user explicitly asks you to save or remember something and "
    "confirms the wording, and never put inferred, speculative, or "
    "unconfirmed content there."
)

# A row is rewritten only while it holds the exact known text and not yet the
# replacement, so running the upgrade twice changes nothing.
_SECTION_REPLACE_ONCE = sa.text(
    "UPDATE system_prompt_section SET body = replace(body, :from_text, :to_text) "
    "WHERE title = :title AND strpos(body, :from_text) > 0 "
    "AND strpos(body, :to_text) = 0"
)
_UNMATCHED = sa.text(
    "SELECT id FROM system_prompt_section WHERE title = :title "
    "AND strpos(body, :from_text) = 0 AND strpos(body, :to_text) = 0 ORDER BY id"
)


def _apply(*, forward: bool) -> None:
    bind = op.get_bind()
    from_text, to_text = (_OLD, _NEW) if forward else (_NEW, _OLD)
    params = {"title": _TITLE, "from_text": from_text, "to_text": to_text}
    bind.execute(_SECTION_REPLACE_ONCE, params)
    for (section_id,) in bind.execute(_UNMATCHED, params):
        logger.info(
            "system_prompt_section id=%s title=%s does not hold the known "
            "seeded text; left unchanged",
            section_id,
            _TITLE,
        )


def upgrade() -> None:
    _apply(forward=True)


def downgrade() -> None:
    _apply(forward=False)
