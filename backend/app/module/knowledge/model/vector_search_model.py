"""The global vector search settings (one read-all/root-write row).

``mode`` chooses exact or HNSW recall; ``m`` and ``ef_construction`` shape the
HNSW index the worker builds; the other columns are pgvector's query-time
``hnsw.*`` settings. Bounds mirror ``domain/vector_search_domain.py``.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Float, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow


class VectorSearchConfigModel(Base):
    """The singleton (id=1) vector search mode and HNSW parameters."""

    __tablename__ = "vector_search_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("mode IN ('exact', 'hnsw')", name="mode_valid"),
        CheckConstraint(
            "iterative_scan IN ('off', 'relaxed_order', 'strict_order')",
            name="iterative_scan_valid",
        ),
        CheckConstraint("m BETWEEN 2 AND 100", name="m_range"),
        CheckConstraint(
            "ef_construction BETWEEN 4 AND 1000 AND ef_construction >= 2 * m",
            name="ef_construction_range",
        ),
        CheckConstraint("ef_search BETWEEN 1 AND 1000", name="ef_search_range"),
        CheckConstraint("max_scan_tuples >= 1", name="max_scan_tuples_range"),
        CheckConstraint("scan_mem_multiplier BETWEEN 1 AND 1000", name="scan_mem_multiplier_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1, autoincrement=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    m: Mapped[int] = mapped_column(Integer, nullable=False)
    ef_construction: Mapped[int] = mapped_column(Integer, nullable=False)
    ef_search: Mapped[int] = mapped_column(Integer, nullable=False)
    iterative_scan: Mapped[str] = mapped_column(String(16), nullable=False)
    max_scan_tuples: Mapped[int] = mapped_column(Integer, nullable=False)
    scan_mem_multiplier: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )


__all__ = ["VectorSearchConfigModel"]
