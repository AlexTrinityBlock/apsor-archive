"""Unified chunk table shared by files, memories, and summaries."""

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.infrastructure.database.base import Base
from app.module.knowledge.domain.vector_recall_domain import to_unit_half
from app.shared.time import utcnow


class UnitHalfVector(TypeDecorator[list[float]]):
    """pgvector ``halfvec`` that stores every vector as an fp16 unit vector.

    Every write is converted by ``to_unit_half`` (normalize, round to fp16),
    so a provider's float32 or float64 output is converted automatically and
    the stored row equals a prepared query of the same input. Reads return a
    plain ``list[float]``.
    """

    impl = HALFVEC
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> list[float] | None:
        # HALFVEC then spells the fp16 values exactly (``repr`` of a float).
        if value is None:
            return None
        return to_unit_half(list(value))

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        if value is None:
            return None
        items = value.to_list() if hasattr(value, "to_list") else value
        return [float(item) for item in items]


SOURCE_FILE = "file"
SOURCE_MEMORY = "memory"
SOURCE_SUMMARY = "summary"
# A past conversation message. ``source_id`` is the immutable ``agent_entry``
# id, and the content is one 256-character raw window. Conversation history
# shares this flat table deliberately: it gets the same owner-scoped index,
# vector recall, and embedding reindex as every other knowledge source.
SOURCE_HISTORY = "history"
# The agent's own memories (``memory.subject = 'agent'``, owner rows) and the
# global story memories (``memory.subject = 'story'``, ``user_id IS NULL``).
# Separate kinds keep every archive search, which lists its kinds and filters
# its owner, from ever seeing either pool.
SOURCE_AGENT_MEMORY = "agent_memory"
SOURCE_STORY_MEMORY = "story_memory"
# A life story (``memory.subject = 'life_story'``, owner rows), read only while
# the librarian who wrote it speaks.
SOURCE_LIFE_STORY = "life_story"
# The agent's own pool; every archive count and search leaves these out.
AGENT_POOL_SOURCE_KINDS = (SOURCE_AGENT_MEMORY, SOURCE_STORY_MEMORY, SOURCE_LIFE_STORY)
SOURCE_KINDS = (
    SOURCE_FILE,
    SOURCE_MEMORY,
    SOURCE_SUMMARY,
    SOURCE_HISTORY,
    SOURCE_AGENT_MEMORY,
    SOURCE_STORY_MEMORY,
    SOURCE_LIFE_STORY,
)


class ChunkModel(Base):
    """One searchable slice of a file, memory, or summary.

    The source is polymorphic on purpose: one inverted index, one vector table,
    and one result contract for every knowledge source. Source metadata stays in
    its owning table and is joined by ``(source_kind, source_id)``.
    """

    __tablename__ = "chunk"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_chunk_id_user_id"),
        Index(
            "uq_chunk_current_source_ordinal",
            "user_id",
            "source_kind",
            "source_id",
            "chunk_index",
            unique=True,
            postgresql_where=text("is_current"),
        ),
        Index("ix_chunk_source", "source_kind", "source_id"),
        Index("ix_chunk_current", "is_current"),
        Index("ix_chunk_user_id_source", "user_id", "source_kind", "source_id"),
        Index("ix_chunk_user_id_current", "user_id", "is_current"),
        # Covers the index-only count of an owner's current chunks.
        Index(
            "ix_chunk_user_current_kind_cover",
            "user_id",
            "is_current",
            "source_kind",
            postgresql_include=["id", "token_count"],
        ),
        # The embedding backfill scans only rows still waiting for a vector.
        Index(
            "ix_chunk_pending_embedding",
            "user_id",
            "id",
            postgresql_where=text("embedding IS NULL"),
        ),
        # Re-contextualize scans current file chunks still without context.
        Index(
            "ix_chunk_file_missing_context",
            "user_id",
            "source_id",
            postgresql_where=text("source_kind = 'file' AND is_current AND context IS NULL"),
        ),
        CheckConstraint(
            "context IS NULL OR source_kind = 'file'",
            name="context_file_only",
        ),
        # A file-index rebuild stages its new chunks with ``is_current=false``
        # and the job id; every search path ignores staged rows.
        Index(
            "ix_chunk_rebuild_staged",
            "user_id",
            "rebuild_job_id",
            postgresql_where=text("rebuild_job_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["rebuild_job_id", "user_id"],
            ["file_index_rebuild_job.id", "file_index_rebuild_job.user_id"],
            name="fk_chunk_rebuild_job_owner",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "rebuild_job_id IS NULL OR (source_kind = 'file' AND NOT is_current)",
            name="rebuild_staged_file_only",
        ),
        CheckConstraint(
            "source_kind IN ('file', 'memory', 'summary', 'history', 'agent_memory', "
            "'story_memory', 'life_story')",
            name="source_kind_valid",
        ),
        CheckConstraint("(source_kind = 'story_memory') = (user_id IS NULL)", name="story_global"),
        Index(
            "ix_chunk_story_current",
            "id",
            postgresql_where=text("source_kind = 'story_memory' AND is_current"),
        ),
        CheckConstraint("chunk_index >= 1", name="chunk_index_positive"),
        # Pages are a pair: both NULL (no pages) or a 1-based inclusive range.
        CheckConstraint(
            "(page_start IS NULL AND page_end IS NULL) OR "
            "(page_start IS NOT NULL AND page_end IS NOT NULL "
            "AND page_start >= 1 AND page_start <= page_end)",
            name="page_range_valid",
        ),
        # Characters are a pair too: both NULL (unknown, e.g. chunks stored
        # before ranges were recorded) or a half-open range of the text.
        CheckConstraint(
            "(char_start IS NULL AND char_end IS NULL) OR "
            "(char_start IS NOT NULL AND char_end IS NOT NULL "
            "AND char_start >= 0 AND char_start < char_end)",
            name="char_range_valid",
        ),
        CheckConstraint("char_count >= 0", name="char_count_non_negative"),
        CheckConstraint("token_count >= 0", name="token_count_non_negative"),
        CheckConstraint(
            "embedding_failures >= 0",
            name="embedding_failures_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # NULL only for a global story-memory chunk.
    user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_chunk_user_id_app_user",
        ),
        nullable=True,
    )
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Contextual retrieval, file chunks only: a short model-written context
    # that situates ``content`` in its document. ``content`` is never changed;
    # the embedding and the lexical rerank use ``context + "\n\n" + content``.
    # NULL means "no context" (not a file chunk, feature off, or generation
    # failed); ``apsor-archive recontextualize`` fills current file chunks.
    context: Mapped[str | None] = mapped_column(Text, nullable=True)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # The 1-based pages (PDF page, PPTX slide, DOCX page as last rendered by
    # Word) this chunk's text came from, inclusive. NULL for formats without
    # pages and for chunks whose position could not be located.
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The half-open ``[char_start, char_end)`` range of the file's normalized
    # text this chunk covers (``chunking_domain.chunk_char_spans``). NULL for
    # chunks written before ranges were recorded; read_file then derives the
    # range from the file's stored chunks.
    char_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Number of index terms of the lexical representation
    # (context plus content when a context exists).
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # The embedding of record: an fp16 unit vector (pgvector ``halfvec``),
    # converted on every write by ``UnitHalfVector``. Untyped: a provider
    # change can leave rows of several dimensions, so recall filters by
    # ``vector_dims``. NULL means "pending".
    embedding: Mapped[list[float] | None] = mapped_column(UnitHalfVector(), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Per-chunk embedding failures (HTTP 400/413/422 on this text). Systemic
    # failures (billing, quota, auth, outages) never count here, so every
    # pending row is retried once the provider recovers. A NULL ``embedding``
    # with ``embedding_failures`` below the backfill limit is still pending.
    embedding_failures: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    is_current: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("true")
    )
    # Set only while a file-index rebuild stages this row (never current).
    rebuild_job_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def embedding_as_list(self) -> list[float] | None:
        """Return the embedding as a list of floats (its fp16 values)."""
        raw: Any = self.embedding
        if raw is None:
            return None
        return [float(value) for value in raw]
