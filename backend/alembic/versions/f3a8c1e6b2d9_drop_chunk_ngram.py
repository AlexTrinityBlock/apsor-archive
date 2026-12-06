"""drop the stored BM25 inverted index chunk_ngram

Revision ID: f3a8c1e6b2d9
Revises: e7c2a9d4f1b6
Create Date: 2026-12-06 12:00:00.000000

Retrieval becomes vector-first: cosine similarity recalls the candidates and
BM25 is computed in memory over those candidates only, with statistics taken
from the candidate set. Nothing reads ``chunk_ngram`` any more, so the table,
its indexes, its RLS policies, and its foreign keys are dropped. On a typical
archive this table and its indexes were the largest objects in the database.

``ix_chunk_user_current_kind_cover`` on ``chunk`` stays: ``count_current`` still
uses it for an index-only count.

The downgrade recreates an empty ``chunk_ngram`` with the same columns,
constraints, indexes, grants, and policies. It does not rebuild the grams; an
older release that reads the table needs a re-index of every source after a
downgrade.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f3a8c1e6b2d9"
down_revision: str | Sequence[str] | None = "e7c2a9d4f1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS chunk_ngram")


def downgrade() -> None:
    op.execute(
        """
        CREATE TABLE chunk_ngram (
            chunk_id BIGINT NOT NULL,
            gram TEXT NOT NULL,
            term_frequency INTEGER NOT NULL,
            user_id BIGINT,
            CONSTRAINT pk_chunk_ngram PRIMARY KEY (chunk_id, gram),
            CONSTRAINT fk_chunk_ngram_user_id_app_user
                FOREIGN KEY (user_id) REFERENCES app_user (id) ON DELETE RESTRICT,
            CONSTRAINT fk_chunk_ngram_chunk_user
                FOREIGN KEY (chunk_id, user_id) REFERENCES chunk (id, user_id)
                ON DELETE CASCADE,
            CONSTRAINT fk_chunk_ngram_chunk_id
                FOREIGN KEY (chunk_id) REFERENCES chunk (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_chunk_ngram_chunk_id ON chunk_ngram (chunk_id)")
    op.execute("CREATE INDEX ix_chunk_ngram_gram ON chunk_ngram (gram)")
    op.execute(
        "CREATE INDEX ix_chunk_ngram_user_gram_cover ON chunk_ngram (user_id, gram) "
        "INCLUDE (chunk_id, term_frequency)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE chunk_ngram TO {APP_ROLE}")
    op.execute("ALTER TABLE chunk_ngram ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chunk_ngram FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY chunk_ngram_owner ON chunk_ngram FOR ALL TO {APP_ROLE}
        USING (user_id = nullif(current_setting('app.user_id', true), '')::bigint)
        WITH CHECK (user_id = nullif(current_setting('app.user_id', true), '')::bigint)
        """
    )
    op.execute(
        f"""
        CREATE POLICY chunk_ngram_story_read ON chunk_ngram FOR SELECT TO {APP_ROLE}
        USING (user_id IS NULL AND nullif(current_setting('app.user_id', true), '') IS NOT NULL)
        """
    )
    op.execute(
        f"""
        CREATE POLICY chunk_ngram_story_root_write ON chunk_ngram FOR ALL TO {APP_ROLE}
        USING (user_id IS NULL AND current_setting('app.user_role', true) = 'root')
        WITH CHECK (user_id IS NULL AND current_setting('app.user_role', true) = 'root')
        """
    )
