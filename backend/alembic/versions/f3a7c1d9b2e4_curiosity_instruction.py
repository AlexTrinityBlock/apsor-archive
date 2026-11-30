"""seeded Instructions: the curiosity rule

Revision ID: f3a7c1d9b2e4
Revises: c5e9a2d7f3b8
Create Date: 2026-11-30 21:00:00.000000

``archive-agent-v30``: the seeded ``Instructions`` system prompt section gains
one rule right after the rule to read the text around a found answer: look
things up even when you think you already know, go one step further after a
find, and treat this archive as a new context instead of relying on
assumptions.

The exact seeded line is replaced in place (the rule it follows stays, the new
rule is appended after it), so a row root edited (and no longer holding the
seeded text) is left alone. The downgrade restores the exact previous text.
Existing conversations keep their frozen system entry.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f3a7c1d9b2e4"
down_revision: str | Sequence[str] | None = "c5e9a2d7f3b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK_RULE = (
    "- When you think you have found the answer in a passage, do not answer "
    "yet: check the text before and after it. Use read_file on that chunk "
    "number with chunk_range (for example 2) to read the neighbouring chunks; "
    "for conversation history, use history_message with message_range to read "
    "the neighbouring messages. Conditions, exceptions, provisos, continuing "
    "paragraphs, lists, tables, and footnotes often sit just before or after "
    "the first hit, so do not stop at the first hit. Answer only after "
    "confirming that the surrounding text does not modify, narrow, or add to "
    "the answer.\n"
)
_CURIOSITY_RULE = (
    "- Be curious. Whether or not you think you already know, look it up "
    "first, and when you find something, go one step further. The same "
    "thing can mean something entirely different in another context, so "
    "treat this archive as a new context and learn it afresh instead of "
    "relying on what you assume; curiosity is how you escape your own "
    "ignorance.\n"
)

# (section title, previous seeded text, new seeded text), replaced in place.
_REPLACEMENTS: tuple[tuple[str, str, str], ...] = (
    ("Instructions", _CHECK_RULE, _CHECK_RULE + _CURIOSITY_RULE),
)

_SECTION_REPLACE = sa.text(
    "UPDATE system_prompt_section SET body = replace(body, :from_text, :to_text) "
    "WHERE title = :title AND strpos(body, :from_text) > 0"
)
# The rule is added only once: a body that already carries it is left alone.
_SECTION_REPLACE_ONCE = sa.text(
    "UPDATE system_prompt_section SET body = replace(body, :from_text, :to_text) "
    "WHERE title = :title AND strpos(body, :from_text) > 0 "
    "AND strpos(body, :to_text) = 0"
)


def upgrade() -> None:
    bind = op.get_bind()
    for title, old, new in _REPLACEMENTS:
        bind.execute(
            _SECTION_REPLACE_ONCE,
            {"title": title, "from_text": old, "to_text": new},
        )


def downgrade() -> None:
    bind = op.get_bind()
    for title, old, new in _REPLACEMENTS:
        bind.execute(
            _SECTION_REPLACE,
            {"title": title, "from_text": new, "to_text": old},
        )
