"""Exact cosine recall with a float32 shortlist.

Vector recall must return the same candidates, order, and scores as scoring
every stored JSONB vector in Python. Doing that for every row is slow: the
database has to print each number as text and Python has to parse and multiply
each one. Recall therefore runs in two passes:

1. ``approximate_scores`` scores every row from ``chunk.embedding_packed``, a
   float32 copy, with vectorised arithmetic.
2. ``shortlist`` keeps every row whose exact score could still reach the final
   top ``limit`` or the similarity floor. ``exact_cosine`` then re-scores only
   those rows from JSONB, with the original arithmetic, and the caller ranks
   them as before.

Rounding a component to float32 changes it by at most 2**-24 relative (values
below 1e-30 become 0, an absolute change of at most 1e-30). For vectors whose
norm is at least ``MIN_SAFE_NORM`` the approximate cosine is therefore within
about 2e-7 of the exact one. ``PREFILTER_MARGIN`` is five times that. A row
whose approximate score is non-finite, or whose approximate norm is below
``MIN_SAFE_NORM``, is always re-scored exactly.

Proof that the shortlist loses nothing: let ``c`` be the ``limit``-th largest
approximate score above ``floor - m``. At least ``limit`` rows then have exact
scores of at least ``c - m``, so the exact ``limit``-th score is at least
``c - m``. A row left out has an approximate score below ``c - 2m``, so its
exact score is below ``c - m``. That is strictly below every row in the final
top ``limit``, so it can neither enter the top ``limit`` nor tie with a row
there. A row with an approximate score of ``floor - m`` or less has an exact
score of ``floor`` or less, which the original rule also rejects.
"""

import math
from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

PREFILTER_MARGIN = 1e-6
MIN_SAFE_NORM = 1e-20
PACKED_DTYPE = np.dtype(">f4")

FloatArray = npt.NDArray[np.float64]
BoolArray = npt.NDArray[np.bool_]


def query_vector(embedding: Sequence[float]) -> tuple[list[float], float]:
    """Return the query as floats and its norm, exactly as recall always has."""
    query = [float(value) for value in embedding]
    return query, math.sqrt(sum(value * value for value in query))


def exact_cosine(query: Sequence[float], query_norm: float, raw: object) -> float | None:
    """Score one stored JSONB vector; ``None`` means the row is skipped.

    This is the original per-row arithmetic, unchanged, so every returned score
    is bit-for-bit what a full scan would produce.
    """
    if not isinstance(raw, list) or len(raw) != len(query):
        return None
    vector = [float(value) for value in raw]
    vector_norm = math.sqrt(sum(value * value for value in vector))
    if vector_norm == 0:
        return None
    dot = sum(left * right for left, right in zip(query, vector, strict=True))
    return dot / (query_norm * vector_norm)


def approximate_scores(
    query: Sequence[float],
    query_norm: float,
    packed: Sequence[bytes],
) -> tuple[FloatArray, BoolArray]:
    """Return approximate cosine scores and a must-rescore mask for one block.

    Every item in ``packed`` must be exactly ``4 * len(query)`` bytes.
    """
    dimension = len(query)
    if not packed:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.bool_)
    matrix = (
        np.frombuffer(b"".join(packed), dtype=PACKED_DTYPE)
        .reshape(len(packed), dimension)
        .astype(np.float64)
    )
    query_array = np.asarray(query, dtype=np.float64)
    with np.errstate(all="ignore"):
        norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))
        scores = (matrix @ query_array) / (norms * query_norm)
    unsafe = ~np.isfinite(scores) | ~(norms >= MIN_SAFE_NORM)
    return scores, unsafe


def shortlist(
    scores: FloatArray,
    unsafe: BoolArray,
    *,
    limit: int,
    floor: float,
    margin: float = PREFILTER_MARGIN,
) -> BoolArray:
    """Return a mask of rows that must be re-scored exactly (see module doc)."""
    candidate = ~unsafe & (scores > floor - margin)
    candidate_scores = scores[candidate]
    if limit > 0 and candidate_scores.size > limit:
        kth = float(np.partition(candidate_scores, -limit)[-limit])
        candidate &= scores >= kth - 2 * margin
    return candidate | unsafe


__all__ = [
    "MIN_SAFE_NORM",
    "PACKED_DTYPE",
    "PREFILTER_MARGIN",
    "BoolArray",
    "FloatArray",
    "approximate_scores",
    "exact_cosine",
    "query_vector",
    "shortlist",
]
