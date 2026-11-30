"""Store contextual-retrieval context beside file chunks.

Revision ID: c5e9a2d7f3b8
Revises: b8e4d2a6c9f1
Create Date: 2026-11-30 18:00:00

``chunk.context`` holds a short model-written context that situates a file
chunk in its document. The chunk ``content`` is never changed; the embedding
and the BM25 n-grams of a contextualized chunk are built from
``context + "\\n\\n" + content``. Only file chunks may carry a context
(``ck_chunk_context_file_only``); memories, summaries, and conversation
history keep their plain representation.

Existing rows get NULL and are not rewritten here. ``apsor-archive
recontextualize`` fills current file chunks explicitly; the partial index
``ix_chunk_file_missing_context`` keeps that scan cheap.

The ``chunk`` table is already owner-only under forced row-level security
with table-level grants for ``apsor_app``; a new column, check, and index
need no policy or grant changes.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5e9a2d7f3b8"
down_revision: str | None = "b8e4d2a6c9f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MISSING = "source_kind = 'file' AND is_current AND context IS NULL"


def upgrade() -> None:
    op.add_column("chunk", sa.Column("context", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_chunk_context_file_only"),
        "chunk",
        "context IS NULL OR source_kind = 'file'",
    )
    op.create_index(
        "ix_chunk_file_missing_context",
        "chunk",
        ["user_id", "source_id"],
        unique=False,
        postgresql_where=sa.text(_MISSING),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chunk_file_missing_context",
        table_name="chunk",
        postgresql_where=sa.text(_MISSING),
    )
    op.drop_constraint(op.f("ck_chunk_context_file_only"), "chunk", type_="check")
    op.drop_column("chunk", "context")
