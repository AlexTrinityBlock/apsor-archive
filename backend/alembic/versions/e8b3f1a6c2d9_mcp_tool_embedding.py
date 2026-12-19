"""mcp tool embeddings: vectors for the agent's experimental tool search

Revision ID: e8b3f1a6c2d9
Revises: d4f8b2a6e9c1
Create Date: 2026-12-19 18:00:00.000000

Adds three nullable columns to the private ``mcp_server_tool`` table:
``embedding`` (pgvector ``halfvec``, the fp16 unit vector of the tool's index
text), ``embedding_model`` (the embedding model that wrote it), and
``embedding_hash`` (the ``definition_hash`` it was computed from). They are
filled lazily by the agent's tool search (``APSOR_AGENT_TOOL_SEARCH_ENABLED``)
in the owner's session. The table's forced owner-only RLS policy, its
``apsor_app`` grants, and the ``app_user`` cascade already cover new columns.
No index: an account's tools are ranked in memory.

Downgrade drops the three columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC

from alembic import op

revision: str = "e8b3f1a6c2d9"
down_revision: str | None = "d4f8b2a6e9c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mcp_server_tool", sa.Column("embedding", HALFVEC(), nullable=True))
    op.add_column(
        "mcp_server_tool", sa.Column("embedding_model", sa.String(length=128), nullable=True)
    )
    op.add_column(
        "mcp_server_tool", sa.Column("embedding_hash", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("mcp_server_tool", "embedding_hash")
    op.drop_column("mcp_server_tool", "embedding_model")
    op.drop_column("mcp_server_tool", "embedding")
