"""image-aware read_file: endpoint image input and the present_resource prompt lines

Revision ID: b8e4d2a6c9f1
Revises: d7c3a9e5f1b6
Create Date: 2026-11-30 18:00:00.000000

``archive-tools-v26`` / ``archive-agent-v29``: read_file can show the owner's
image files (a thumbnail by default, the picture itself with read_image) and
grep inside one file, and the ``show_user_file`` / ``show_user_memory`` flags
on read_file / read_memory replace the retired present_resource tool.

An image is only sent to a chat model that accepts image input. The model
catalog already knows this for the models it lists, but a model name is free
text, so ``chat_provider_config.supports_vision`` gives the operator one
nullable switch per endpoint row on the existing global config table:

- ``NULL`` (the default and every existing row): automatic. A catalog model
  uses its catalog flag; an unknown model counts as able to see images only on
  an Anthropic endpoint.
- ``true`` / ``false``: the root operator's explicit answer for every model
  served by this endpoint row.

No new table, policy, or grant is needed: the column inherits the table's
read-all/root-write policies and the ``apsor_app`` grants.

The seeded ``Instructions`` and ``Examples`` system prompt sections named
present_resource, and Instructions gains the rule to read the text around a
found answer before answering. The exact seeded line and example are replaced
in place, so a row root edited (and no longer holding the seeded text) is left
alone.
Existing conversations keep their frozen system entry.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8e4d2a6c9f1"
down_revision: str | Sequence[str] | None = "d7c3a9e5f1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (section title, previous seeded text, new seeded text), replaced in place.
_REPLACEMENTS: tuple[tuple[str, str, str], ...] = (
    (
        "Instructions",
        "- Call present_resource when the user should open a file (including an "
        "image) or a memory. It returns a viewer card; it does not open anything "
        "by itself.\n",
        "- When the user should open a file (including an image) or a memory, pass "
        "show_user_file=true to read_file or show_user_memory=true to read_memory. "
        "That shows a viewer card; it does not open anything by itself.\n"
        "- To look at an image file, call read_file on it: the default adds a small "
        "thumbnail to its description, and read_image=true attaches the picture "
        "itself. To find a word inside one file, pass grep to read_file and then "
        "read the matching chunk.\n"
        "- When you think you have found the answer in a passage, do not answer "
        "yet: check the text before and after it. Use read_file on that chunk "
        "number with chunk_range (for example 2) to read the neighbouring chunks; "
        "for conversation history, use history_message with message_range to read "
        "the neighbouring messages. Conditions, exceptions, provisos, continuing "
        "paragraphs, lists, tables, and footnotes often sit just before or after "
        "the first hit, so do not stop at the first hit. Answer only after "
        "confirming that the surrounding text does not modify, narrow, or add to "
        "the answer.\n",
    ),
    (
        "Examples",
        '<tool_call name="present_resource">{"resource_type": "file", '
        '"resource_id": 10, "chunk": 2}</tool_call>\n',
        '<tool_call name="read_file">{"file_id": 10, "chunk": 2, "chunk_range": 0, '
        '"show_user_file": true}</tool_call>\n',
    ),
)

_SECTION_REPLACE = sa.text(
    "UPDATE system_prompt_section SET body = replace(body, :from_text, :to_text) "
    "WHERE title = :title AND strpos(body, :from_text) > 0"
)


def _prompts(*, forward: bool) -> None:
    bind = op.get_bind()
    for title, old, new in _REPLACEMENTS:
        from_text, to_text = (old, new) if forward else (new, old)
        bind.execute(
            _SECTION_REPLACE,
            {"title": title, "from_text": from_text, "to_text": to_text},
        )


def upgrade() -> None:
    op.add_column(
        "chat_provider_config",
        sa.Column("supports_vision", sa.Boolean(), nullable=True),
    )
    _prompts(forward=True)


def downgrade() -> None:
    _prompts(forward=False)
    op.drop_column("chat_provider_config", "supports_vision")
