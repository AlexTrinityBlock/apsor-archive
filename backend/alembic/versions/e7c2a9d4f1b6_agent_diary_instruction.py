"""seeded Instructions: the agent may keep a diary

Revision ID: e7c2a9d4f1b6
Revises: d4b8e2f6a9c3
Create Date: 2026-12-06 02:00:00.000000

The seeded ``Instructions`` system prompt section gains one optional rule right
after the rule about the agent's own memory: the agent may keep a dated diary
in its own notes folder, written the same day and unresolved, and read the
latest entry when it needs to pick up a thread. Memories hold conclusions; the
diary holds what the agent did not know yet.

The line is inserted only into a row that still holds the seeded memory rule
exactly and does not carry the diary line yet, so a row root edited is left
alone (logged by id and title, never by content) and running the upgrade twice
changes nothing. The downgrade removes the exact inserted line.

``PROMPT_VERSION`` is not bumped: the frozen guide and the companion persona
rules are unchanged, and a bump would only send every librarian conversation a
guidance refresh with nothing new in it. New conversations freeze the new
section text; existing conversations keep their frozen system entry.

This revision touches only ``system_prompt_section`` and has no schema
dependency.
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e7c2a9d4f1b6"
down_revision: str | Sequence[str] | None = "d4b8e2f6a9c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_TITLE = "Instructions"
# The seeded memory rule (migration d8f3b6a1c4e7); the diary rule follows it.
_ANCHOR = (
    "- Your own memory is yours: whenever you learn, notice, or decide "
    "something you want to remember, save it at once with save_memory and "
    'subject "agent". It needs no permission or approval, so never ask '
    "first; keep it current by superseding or retiring your own memories. "
    'The person\'s archive (subject "user") is different: write there only '
    "when the user explicitly asks you to save or remember something and "
    "confirms the wording, and never put inferred, speculative, or "
    "unconfirmed content there.\n"
)
_DIARY = (
    "- You may keep a diary in your own notes folder "
    "(diary/YYYY-MM-DD.md): write it the same day, raw and unresolved. "
    "Memories hold conclusions; the diary holds what you didn't know "
    "yet. When you need to pick up a thread, read the latest entry.\n"
)

_INSERT_ONCE = sa.text(
    "UPDATE system_prompt_section SET body = replace(body, :anchor, :anchor || :diary) "
    "WHERE title = :title AND strpos(body, :anchor) > 0 AND strpos(body, :diary) = 0"
)
_REMOVE = sa.text(
    "UPDATE system_prompt_section SET body = replace(body, :anchor || :diary, :anchor) "
    "WHERE title = :title AND strpos(body, :anchor || :diary) > 0"
)
_UNMATCHED = sa.text(
    "SELECT id FROM system_prompt_section WHERE title = :title "
    "AND strpos(body, :anchor) = 0 AND strpos(body, :diary) = 0 ORDER BY id"
)


def _params() -> dict[str, str]:
    return {"title": _TITLE, "anchor": _ANCHOR, "diary": _DIARY}


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(_INSERT_ONCE, _params())
    for (section_id,) in bind.execute(_UNMATCHED, _params()):
        logger.info(
            "system_prompt_section id=%s title=%s does not hold the seeded "
            "memory rule; diary rule not added",
            section_id,
            _TITLE,
        )


def downgrade() -> None:
    op.get_bind().execute(_REMOVE, _params())
