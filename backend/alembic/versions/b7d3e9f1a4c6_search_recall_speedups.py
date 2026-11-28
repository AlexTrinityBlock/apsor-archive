"""Speed up hybrid search: a packed vector prefilter and covering BM25 indexes.

Revision ID: b7d3e9f1a4c6
Revises: a3e7c1f9d2b4
Create Date: 2026-11-28

Vector recall used to read every candidate's JSONB embedding, have PostgreSQL
print each number as text, parse it in Python, and score it in Python. That
serialization and parsing was most of a search's latency. ``embedding_packed``
holds the same vector as big-endian float32 bytes. A trigger maintains it from
``embedding``, so no writer has to know about it. Search uses it only to
shortlist candidates; every returned score is still computed from the JSONB
``embedding``, so results stay exactly the same (see
``app/module/knowledge/domain/vector_recall_domain.py``).

``apsor_pack_embedding`` returns NULL for anything other than a non-empty
array of numbers with magnitudes below 1e38. Search scores those rows from
JSONB the old way. Magnitudes below 1e-30 are stored as 0 so the float4 cast
can never underflow.

The two covering indexes let the BM25 statistics and candidate queries run as
index-only scans instead of visiting tens of thousands of heap pages.
``ix_chunk_ngram_user_gram_cover`` replaces ``ix_chunk_ngram_user_id_gram``,
which has the same key columns.

Lock impact: ``ADD COLUMN`` and ``CREATE TRIGGER`` take an ACCESS EXCLUSIVE
lock on ``chunk``. The backfill rewrites every chunk row that has an embedding,
which takes about 0.7 ms per 1024-dimension row. The indexes are built inside
the migration transaction, which blocks writes to the table being indexed but
not reads. The application runs migrations at startup behind an advisory lock,
so the cost is paid once, before the new version serves requests.
``CREATE INDEX CONCURRENTLY`` is not used because every revision runs in one
transaction, and a concurrent build would wait on the second process that is
blocked on the migration advisory lock.

No RLS policy, grant, or role is changed. The new column inherits the table
grants, and the trigger function runs as the invoking role.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7d3e9f1a4c6"
down_revision: str | None = "a3e7c1f9d2b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PACK_FUNCTION = """
CREATE OR REPLACE FUNCTION apsor_pack_embedding(value jsonb)
RETURNS bytea
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT CASE
        WHEN jsonb_typeof(value) = 'array'
             AND jsonb_array_length(value) > 0
             AND NOT jsonb_path_exists(
                 value,
                 '$[*] ? (@.type() != "number" || @ >= 1e38 || @ <= -1e38)'
             )
        THEN (
            SELECT string_agg(
                float4send(
                    CASE
                        WHEN abs(element.number) < 1e-30 THEN 0::float4
                        ELSE element.number::float4
                    END
                ),
                ''::bytea
                ORDER BY element.ordinal
            )
            FROM (
                SELECT item.text_value::float8 AS number, item.ordinal
                FROM jsonb_array_elements_text(value)
                    WITH ORDINALITY AS item(text_value, ordinal)
            ) AS element
        )
    END
$$;
"""

_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION chunk_pack_embedding()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.embedding IS DISTINCT FROM OLD.embedding THEN
        NEW.embedding_packed := apsor_pack_embedding(NEW.embedding);
    END IF;
    RETURN NEW;
END;
$$;
"""


def upgrade() -> None:
    """Add the packed prefilter column and the covering retrieval indexes."""
    op.add_column("chunk", sa.Column("embedding_packed", sa.LargeBinary(), nullable=True))
    # Random float bytes do not compress; skip the pglz attempt on every write.
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding_packed SET STORAGE EXTERNAL")
    op.execute(_PACK_FUNCTION)
    op.execute(_TRIGGER_FUNCTION)
    op.execute(
        "UPDATE chunk SET embedding_packed = apsor_pack_embedding(embedding) "
        "WHERE embedding IS NOT NULL"
    )
    op.execute(
        """
        CREATE TRIGGER trg_chunk_pack_embedding
        BEFORE INSERT OR UPDATE OF embedding ON chunk
        FOR EACH ROW EXECUTE FUNCTION chunk_pack_embedding();
        """
    )
    op.create_index(
        "ix_chunk_ngram_user_gram_cover",
        "chunk_ngram",
        ["user_id", "gram"],
        postgresql_include=["chunk_id", "term_frequency"],
    )
    op.drop_index("ix_chunk_ngram_user_id_gram", table_name="chunk_ngram")
    op.create_index(
        "ix_chunk_user_current_kind_cover",
        "chunk",
        ["user_id", "is_current", "source_kind"],
        postgresql_include=["id", "token_count"],
    )


def downgrade() -> None:
    """Drop the prefilter column, its trigger, and the covering indexes."""
    op.drop_index("ix_chunk_user_current_kind_cover", table_name="chunk")
    op.create_index("ix_chunk_ngram_user_id_gram", "chunk_ngram", ["user_id", "gram"])
    op.drop_index("ix_chunk_ngram_user_gram_cover", table_name="chunk_ngram")
    op.execute("DROP TRIGGER IF EXISTS trg_chunk_pack_embedding ON chunk")
    op.execute("DROP FUNCTION IF EXISTS chunk_pack_embedding()")
    op.execute("DROP FUNCTION IF EXISTS apsor_pack_embedding(jsonb)")
    op.drop_column("chunk", "embedding_packed")
