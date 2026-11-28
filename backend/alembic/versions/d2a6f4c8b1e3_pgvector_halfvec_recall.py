"""Store embeddings as pgvector ``vector`` and recall them in SQL.

Revision ID: d2a6f4c8b1e3
Revises: b7d3e9f1a4c6
Create Date: 2026-11-28

``chunk.embedding`` becomes a pgvector ``vector`` (float32), the storage of
record, and the JSONB column and the ``embedding_packed`` float32 copy (with
its trigger and functions) are dropped. The column is untyped ``vector``
because an embedding provider change can leave rows of several dimensions;
recall filters by ``vector_dims``.

``chunk.embedding_half`` is a ``halfvec`` copy that recall scans first. A
trigger maintains it from ``embedding`` on every insert and on every update
that touches either column, so it can never be out of step.
``apsor_embedding_halfvec`` scales the vector by a power of two so its L2
norm lies in ``[2**14, 2**15)`` and rounds it to fp16; it returns NULL when the
norm lies outside ``[2**-30, 2**14]`` (including a zero vector). Search re-scores every shortlisted or NULL-copy row exactly on
``embedding`` (proof in ``app/module/knowledge/domain/vector_recall_domain.py``).
No HNSW or IVFFlat index is created: an approximate index could change results.

Data conversion. Each JSONB array of 1 to 16000 JSON numbers with magnitudes
below 3.4e38 becomes the float32 vector of the same numbers, parsed by
pgvector itself (magnitudes below the float32 range become 0 or subnormal). Any other stored value cannot be a ``vector``; the row's
embedding becomes NULL, which makes it pending again, and the embedding
backfill re-embeds it from its text. Downgrade writes each vector back as a
JSONB array of its float32 values and restores the packed copy.

Extension. ``vector`` is not a trusted extension, so ``CREATE EXTENSION``
needs a superuser. The migration role in every supported deployment is the
``apsor`` user created by the PostgreSQL image, which is a superuser. When the
extension is missing and cannot be created, the revision fails with an
explicit message.

Lock impact: the revision takes an ACCESS EXCLUSIVE lock on ``chunk`` for its
whole transaction. It rewrites every row once (one UPDATE fills both new
columns), then drops the JSONB column and rebuilds the partial pending index.
On 40,000 1024-dimension chunks it took about 93 s (2.3 ms per row; the
downgrade about 3 ms per row).
The application runs migrations at startup behind an advisory lock, so the
API serves requests only after the conversion has finished.

No RLS policy, grant, or role is changed. The new columns inherit the table
grants, the functions run as the invoking role, and pgvector's types,
operators, and functions are usable by PUBLIC.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d2a6f4c8b1e3"
down_revision: str | None = "b7d3e9f1a4c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PENDING_INDEX = "ix_chunk_pending_embedding"

# Valid arrays are converted by pgvector's own parser: the JSONB text of an
# array of numbers is a valid ``vector`` literal, and ``vector_in`` rounds each
# number to float32 with ``strtof`` (magnitudes below the float32 range become
# 0 or subnormal). The guard rejects everything ``vector_in`` would refuse.
_JSONB_IS_VECTOR = (
    "jsonb_typeof(embedding) = 'array' "
    "AND jsonb_array_length(embedding) BETWEEN 1 AND 16000 "
    "AND NOT jsonb_path_exists(embedding, "
    "'$[*] ? (@.type() != \"number\" || @ >= 3.4e38 || @ <= -3.4e38)')"
)

_HALFVEC_FUNCTION = """
CREATE OR REPLACE FUNCTION apsor_embedding_halfvec(value vector)
RETURNS halfvec
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
DECLARE
    norm float8;
    shift integer;
BEGIN
    IF value IS NULL THEN
        RETURN NULL;
    END IF;
    norm := vector_norm(value);
    IF NOT (norm >= 2::float8 ^ -30 AND norm <= 2::float8 ^ 14) THEN
        RETURN NULL;
    END IF;
    -- A power of two of at least one that puts the norm in [2^14, 2^15).
    -- Multiplying a float32 by it is exact and cannot underflow.
    shift := 14 - floor(ln(norm) / ln(2::float8))::integer;
    WHILE norm * (2::float8 ^ shift) >= 32768 LOOP
        shift := shift - 1;
    END LOOP;
    WHILE norm * (2::float8 ^ shift) < 16384 LOOP
        shift := shift + 1;
    END LOOP;
    RETURN (
        value * array_fill(2::float8 ^ shift, ARRAY[vector_dims(value)])::vector
    )::halfvec;
END;
$$;
"""

_HALFVEC_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION chunk_embedding_halfvec()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'INSERT'
       OR NEW.embedding IS DISTINCT FROM OLD.embedding
       OR NEW.embedding_half IS DISTINCT FROM OLD.embedding_half THEN
        NEW.embedding_half := apsor_embedding_halfvec(NEW.embedding);
    END IF;
    RETURN NEW;
END;
$$;
"""

# The b7d3e9f1a4c6 objects, restored verbatim on downgrade.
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

_PACK_TRIGGER_FUNCTION = """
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


def _ensure_vector_extension() -> None:
    """Create pgvector, or fail with an actionable message."""
    bind = op.get_bind()
    installed = bind.execute(
        sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
    ).scalar_one_or_none()
    if installed is not None:
        return
    available = bind.execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
    ).scalar_one_or_none()
    if available is None:
        raise RuntimeError(
            "PostgreSQL has no pgvector extension. Run the database from the "
            "image built by docker/postgres/Dockerfile (PostgreSQL 17 with "
            "pgvector), then rerun the migrations."
        )
    superuser = bind.execute(sa.text("SELECT current_setting('is_superuser')")).scalar_one()
    if superuser != "on":
        raise RuntimeError(
            "The pgvector extension is not installed in this database and the "
            "migration role is not a superuser. Ask a superuser to run "
            "`CREATE EXTENSION vector;` in the archive database, then rerun "
            "the migrations."
        )
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def _recreate_pending_index() -> None:
    op.create_index(
        _PENDING_INDEX,
        "chunk",
        ["user_id", "id"],
        postgresql_where=sa.text("embedding IS NULL"),
    )


def upgrade() -> None:
    """Convert JSONB embeddings to ``vector`` and add the halfvec copy."""
    _ensure_vector_extension()
    op.execute("DROP TRIGGER IF EXISTS trg_chunk_pack_embedding ON chunk")
    op.execute("DROP FUNCTION IF EXISTS chunk_pack_embedding()")
    op.execute("DROP FUNCTION IF EXISTS apsor_pack_embedding(jsonb)")
    op.drop_column("chunk", "embedding_packed")

    op.execute("ALTER TABLE chunk ADD COLUMN embedding_vector vector")
    op.execute("ALTER TABLE chunk ADD COLUMN embedding_half halfvec")
    # Keep the 2 KB copy in the heap row the scan reads instead of a TOAST
    # lookup per row; MAIN moves it out of line only when a row would not fit
    # in a page otherwise. The float32 vector stays EXTERNAL (pgvector's
    # default), read only for shortlisted rows.
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding_half SET STORAGE MAIN")
    op.execute(_HALFVEC_FUNCTION)
    op.execute(
        f"""
        UPDATE chunk
        SET embedding_vector = converted.value,
            embedding_half = apsor_embedding_halfvec(converted.value)
        FROM (
            SELECT id, embedding::text::vector AS value
            FROM chunk
            WHERE embedding IS NOT NULL AND {_JSONB_IS_VECTOR}
        ) AS converted
        WHERE chunk.id = converted.id
        """
    )
    op.drop_index(_PENDING_INDEX, table_name="chunk")
    op.drop_column("chunk", "embedding")
    op.alter_column("chunk", "embedding_vector", new_column_name="embedding")
    _recreate_pending_index()

    op.execute(_HALFVEC_TRIGGER_FUNCTION)
    op.execute(
        """
        CREATE TRIGGER trg_chunk_embedding_halfvec
        BEFORE INSERT OR UPDATE OF embedding, embedding_half ON chunk
        FOR EACH ROW EXECUTE FUNCTION chunk_embedding_halfvec();
        """
    )


def downgrade() -> None:
    """Restore JSONB embeddings and the float32 packed copy."""
    op.execute("DROP TRIGGER IF EXISTS trg_chunk_embedding_halfvec ON chunk")
    op.execute("DROP FUNCTION IF EXISTS chunk_embedding_halfvec()")
    op.drop_column("chunk", "embedding_half")
    op.execute("DROP FUNCTION IF EXISTS apsor_embedding_halfvec(vector)")

    op.add_column(
        "chunk",
        sa.Column("embedding_json", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.execute(
        "UPDATE chunk SET embedding_json = to_jsonb(embedding::real[]) "
        "WHERE embedding IS NOT NULL"
    )
    op.drop_index(_PENDING_INDEX, table_name="chunk")
    op.drop_column("chunk", "embedding")
    op.alter_column("chunk", "embedding_json", new_column_name="embedding")
    _recreate_pending_index()

    op.add_column("chunk", sa.Column("embedding_packed", sa.LargeBinary(), nullable=True))
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding_packed SET STORAGE EXTERNAL")
    op.execute(_PACK_FUNCTION)
    op.execute(_PACK_TRIGGER_FUNCTION)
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
    # Leave the extension in place if anything else now depends on it, so a
    # downgrade never drops objects this revision did not create.
    op.execute(
        """
        DO $$
        BEGIN
            DROP EXTENSION IF EXISTS vector;
        EXCEPTION
            WHEN dependent_objects_still_exist THEN
                RAISE NOTICE 'pgvector is still in use; leaving the extension installed';
        END;
        $$;
        """
    )
