"""store every embedding as an fp16 unit vector (halfvec)

Revision ID: a4c9e2f7b1d8
Revises: f3a8c1e6b2d9
Create Date: 2026-12-06 14:00:00.000000

``chunk.embedding`` becomes the only vector: a pgvector ``halfvec`` holding the
L2-normalized embedding rounded to fp16. The float32 ``vector`` column, its
trigger-maintained ``embedding_half`` copy, and the two functions behind the
copy are dropped. Recall scores the fp16 vectors directly.

Existing rows are converted in SQL with ``l2_normalize(embedding)::halfvec``
(a zero vector stays zero). New writes are normalized and rounded in Python
(``vector_recall_domain.to_unit_half``); the two can differ in the last fp16
bit of a component, which is far below the precision the scores need.

The downgrade restores the float32 ``vector`` column from the fp16 values (so
it holds the unit vectors, not the providers' originals), re-adds
``embedding_half`` with its function and trigger, and refills the copy.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a4c9e2f7b1d8"
down_revision: str | Sequence[str] | None = "f3a8c1e6b2d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The d2a6f4c8b1e3 objects, restored verbatim on downgrade.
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


def upgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_chunk_embedding_halfvec ON chunk")
    op.execute("DROP FUNCTION IF EXISTS chunk_embedding_halfvec()")
    op.execute("ALTER TABLE chunk DROP COLUMN IF EXISTS embedding_half")
    op.execute("DROP FUNCTION IF EXISTS apsor_embedding_halfvec(vector)")
    op.execute(
        "ALTER TABLE chunk ALTER COLUMN embedding TYPE halfvec "
        "USING l2_normalize(embedding)::halfvec"
    )
    # Keep the vector in the heap row the scan reads instead of a TOAST lookup.
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding SET STORAGE MAIN")


def downgrade() -> None:
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding TYPE vector USING embedding::vector")
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding SET STORAGE EXTERNAL")
    op.execute("ALTER TABLE chunk ADD COLUMN embedding_half halfvec")
    op.execute("ALTER TABLE chunk ALTER COLUMN embedding_half SET STORAGE MAIN")
    op.execute(_HALFVEC_FUNCTION)
    op.execute(
        "UPDATE chunk SET embedding_half = apsor_embedding_halfvec(embedding) "
        "WHERE embedding IS NOT NULL"
    )
    op.execute(_HALFVEC_TRIGGER_FUNCTION)
    op.execute(
        """
        CREATE TRIGGER trg_chunk_embedding_halfvec
        BEFORE INSERT OR UPDATE OF embedding, embedding_half ON chunk
        FOR EACH ROW EXECUTE FUNCTION chunk_embedding_halfvec();
        """
    )
