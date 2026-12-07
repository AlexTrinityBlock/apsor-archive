"""Vector search mode and pgvector HNSW parameters (one global, root-managed row).

Recall is either an **exact** scan (every matching row is scored) or an
**hnsw** search through pgvector's own HNSW index
(https://github.com/pgvector/pgvector#hnsw). Root chooses in the
``vector_search_config`` row; exact search is always available as the switch
back.

The HNSW index is a partial expression index for the active embedding space
(model and dimension), because ``chunk.embedding`` has no fixed dimension and
HNSW needs one::

    CREATE INDEX CONCURRENTLY <name> ON chunk
    USING hnsw ((embedding::halfvec(N)) halfvec_ip_ops) WITH (m = .., ef_construction = ..)
    WHERE embedding_model = '<model>' AND vector_dims(embedding) = N

A query uses that index only when it repeats the expression and the predicate
(``ChunkRepository``). Its name is derived from everything that shapes it, so a
change of model, dimension, ``m``, or ``ef_construction`` means a different
index; the worker builds the new one before dropping the old.

``m`` and ``ef_construction`` are build parameters (a change rebuilds the
index). ``ef_search``, ``iterative_scan``, ``max_scan_tuples``, and
``scan_mem_multiplier`` are query-time settings applied with ``SET LOCAL`` to
each recall statement.

There is no score threshold here either: HNSW returns the approximate top N,
and a filtered HNSW scan that returns fewer rows than asked is repeated
exactly, so a search never returns fewer candidates than the exact scan would.
"""

import hashlib
from dataclasses import dataclass
from typing import Final, Literal

VectorSearchMode = Literal["exact", "hnsw"]
IterativeScan = Literal["off", "relaxed_order", "strict_order"]

MODE_EXACT: Final = "exact"
MODE_HNSW: Final = "hnsw"
VECTOR_SEARCH_MODES: Final = (MODE_EXACT, MODE_HNSW)
ITERATIVE_SCANS: Final = ("off", "relaxed_order", "strict_order")

# pgvector 0.8 bounds (src/hnsw.c): m 2..100, ef_construction 4..1000 and at
# least 2 * m, hnsw.ef_search 1..1000, hnsw.max_scan_tuples 1..INT_MAX,
# hnsw.scan_mem_multiplier 1..1000.
M_MIN: Final = 2
M_MAX: Final = 100
EF_CONSTRUCTION_MIN: Final = 4
EF_CONSTRUCTION_MAX: Final = 1000
EF_SEARCH_MIN: Final = 1
EF_SEARCH_MAX: Final = 1000
MAX_SCAN_TUPLES_MIN: Final = 1
MAX_SCAN_TUPLES_MAX: Final = 2_147_483_647
SCAN_MEM_MULTIPLIER_MIN: Final = 1.0
SCAN_MEM_MULTIPLIER_MAX: Final = 1000.0

# pgvector 0.8's documented defaults, except two the measurement in
# docs/chunks-and-retrieval.md ("HNSW accuracy, measured on a real archive")
# overrules: exact search is the default mode, because at personal scale it was
# as fast as HNSW and never differs; and iterative scans are on, because with
# them off a filtered HNSW scan returned fewer than the asked-for candidates for
# half of the searches.
DEFAULT_MODE: Final[VectorSearchMode] = "exact"
DEFAULT_M: Final = 16
DEFAULT_EF_CONSTRUCTION: Final = 64
DEFAULT_EF_SEARCH: Final = 40
DEFAULT_ITERATIVE_SCAN: Final[IterativeScan] = "relaxed_order"
DEFAULT_MAX_SCAN_TUPLES: Final = 20_000
DEFAULT_SCAN_MEM_MULTIPLIER: Final = 1.0

# Every HNSW index this archive manages starts with this prefix; the worker
# drops any other index with the prefix once the wanted one is valid.
HNSW_INDEX_PREFIX: Final = "ix_chunk_embedding_hnsw_"
# Index build session settings. ``maintenance_work_mem`` lets the graph of a
# family archive (hundreds of thousands of 256-1536 dimension rows) fit in
# memory; a parallel build would put that graph in Docker's 64 MB /dev/shm, so
# the build stays serial.
HNSW_BUILD_MAINTENANCE_WORK_MEM: Final = "512MB"
HNSW_BUILD_PARALLEL_WORKERS: Final = 0


class InvalidVectorSearchSettingsError(ValueError):
    """A vector search setting outside pgvector's supported range."""


def _require_range(name: str, value: int, low: int, high: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidVectorSearchSettingsError(f"{name} must be an integer.")
    if not low <= value <= high:
        raise InvalidVectorSearchSettingsError(f"{name} must be between {low} and {high}.")


@dataclass(frozen=True)
class VectorSearchSettings:
    """The global vector search mode and its HNSW parameters."""

    mode: VectorSearchMode = DEFAULT_MODE
    m: int = DEFAULT_M
    ef_construction: int = DEFAULT_EF_CONSTRUCTION
    ef_search: int = DEFAULT_EF_SEARCH
    iterative_scan: IterativeScan = DEFAULT_ITERATIVE_SCAN
    max_scan_tuples: int = DEFAULT_MAX_SCAN_TUPLES
    scan_mem_multiplier: float = DEFAULT_SCAN_MEM_MULTIPLIER

    def __post_init__(self) -> None:
        if self.mode not in VECTOR_SEARCH_MODES:
            raise InvalidVectorSearchSettingsError(f"mode must be one of {VECTOR_SEARCH_MODES}.")
        if self.iterative_scan not in ITERATIVE_SCANS:
            raise InvalidVectorSearchSettingsError(
                f"iterative_scan must be one of {ITERATIVE_SCANS}."
            )
        _require_range("m", self.m, M_MIN, M_MAX)
        _require_range(
            "ef_construction", self.ef_construction, EF_CONSTRUCTION_MIN, EF_CONSTRUCTION_MAX
        )
        if self.ef_construction < 2 * self.m:
            raise InvalidVectorSearchSettingsError("ef_construction must be at least 2 * m.")
        _require_range("ef_search", self.ef_search, EF_SEARCH_MIN, EF_SEARCH_MAX)
        _require_range(
            "max_scan_tuples", self.max_scan_tuples, MAX_SCAN_TUPLES_MIN, MAX_SCAN_TUPLES_MAX
        )
        if not (
            SCAN_MEM_MULTIPLIER_MIN <= float(self.scan_mem_multiplier) <= SCAN_MEM_MULTIPLIER_MAX
        ):
            raise InvalidVectorSearchSettingsError(
                f"scan_mem_multiplier must be between {SCAN_MEM_MULTIPLIER_MIN:g} "
                f"and {SCAN_MEM_MULTIPLIER_MAX:g}."
            )

    @property
    def uses_hnsw(self) -> bool:
        return self.mode == MODE_HNSW

    def query_settings(self) -> dict[str, str]:
        """The ``SET LOCAL`` values of one HNSW recall statement."""
        return {
            "hnsw.ef_search": str(self.ef_search),
            "hnsw.iterative_scan": self.iterative_scan,
            "hnsw.max_scan_tuples": str(self.max_scan_tuples),
            "hnsw.scan_mem_multiplier": f"{float(self.scan_mem_multiplier):g}",
        }

    def cache_token(self) -> str:
        """A short token that changes whenever the recall could change."""
        if not self.uses_hnsw:
            return MODE_EXACT
        return (
            f"hnsw:{self.m}:{self.ef_construction}:{self.ef_search}:{self.iterative_scan}:"
            f"{self.max_scan_tuples}:{float(self.scan_mem_multiplier):g}"
        )

    def check_pool(self, candidate_limit: int) -> None:
        """Refuse HNSW settings that could never fill one candidate pool.

        With iterative scans off pgvector returns at most ``ef_search`` rows
        before the per-account filter, so a smaller ``ef_search`` than the pool
        would make every large pool fall back to the exact scan.
        """
        if self.uses_hnsw and self.iterative_scan == "off" and self.ef_search < candidate_limit:
            raise InvalidVectorSearchSettingsError(
                f"With iterative_scan off, ef_search must be at least the candidate pool "
                f"({candidate_limit})."
            )


EXACT_SEARCH: Final = VectorSearchSettings(mode="exact")
DEFAULT_VECTOR_SEARCH: Final = VectorSearchSettings()


@dataclass(frozen=True)
class EmbeddingSpace:
    """The active embedding model and the dimension its vectors have."""

    model: str
    dimension: int


@dataclass(frozen=True)
class HnswIndexSpec:
    """The one HNSW index the current settings and embedding space call for."""

    model: str
    dimension: int
    m: int
    ef_construction: int

    @property
    def name(self) -> str:
        """``ix_chunk_embedding_hnsw_<dimension>_<digest>``: one name per shape."""
        digest = hashlib.sha256(
            f"{self.model}\x00{self.dimension}\x00{self.m}\x00{self.ef_construction}".encode()
        ).hexdigest()[:12]
        return f"{HNSW_INDEX_PREFIX}{self.dimension}_{digest}"


def wanted_hnsw_index(
    settings: VectorSearchSettings,
    space: EmbeddingSpace,
    current_chunks: int,
) -> HnswIndexSpec | None:
    """The index ``settings`` call for in ``space``; none in exact mode or with no rows."""
    if not settings.uses_hnsw or current_chunks <= 0:
        return None
    return HnswIndexSpec(
        model=space.model,
        dimension=space.dimension,
        m=settings.m,
        ef_construction=settings.ef_construction,
    )


__all__ = [
    "DEFAULT_EF_CONSTRUCTION",
    "DEFAULT_EF_SEARCH",
    "DEFAULT_ITERATIVE_SCAN",
    "DEFAULT_M",
    "DEFAULT_MAX_SCAN_TUPLES",
    "DEFAULT_MODE",
    "DEFAULT_SCAN_MEM_MULTIPLIER",
    "DEFAULT_VECTOR_SEARCH",
    "EF_CONSTRUCTION_MAX",
    "EF_CONSTRUCTION_MIN",
    "EF_SEARCH_MAX",
    "EF_SEARCH_MIN",
    "EXACT_SEARCH",
    "HNSW_BUILD_MAINTENANCE_WORK_MEM",
    "HNSW_BUILD_PARALLEL_WORKERS",
    "HNSW_INDEX_PREFIX",
    "ITERATIVE_SCANS",
    "MAX_SCAN_TUPLES_MAX",
    "MAX_SCAN_TUPLES_MIN",
    "MODE_EXACT",
    "MODE_HNSW",
    "M_MAX",
    "M_MIN",
    "SCAN_MEM_MULTIPLIER_MAX",
    "SCAN_MEM_MULTIPLIER_MIN",
    "VECTOR_SEARCH_MODES",
    "EmbeddingSpace",
    "HnswIndexSpec",
    "InvalidVectorSearchSettingsError",
    "IterativeScan",
    "VectorSearchMode",
    "VectorSearchSettings",
    "wanted_hnsw_index",
]
