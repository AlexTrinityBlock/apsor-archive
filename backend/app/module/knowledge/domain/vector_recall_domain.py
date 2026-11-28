"""Exact float32 cosine recall with a provably lossless halfvec shortlist.

Embeddings are stored as pgvector ``vector`` (float32) in ``chunk.embedding``.
The score of record is pgvector's exact float32 cosine,
``1 - (embedding <=> query)``, over the scanned rows: the owner's rows that
match the lane's predicates, in ``id`` order, up to the scan limit. Ties keep
``id`` order. Rows of another dimension and rows whose score is NaN (a zero
vector) never score; a row must score strictly above the similarity floor.

Scoring every row on the 4 KB float32 vector is the slow part, so recall runs
in one SQL statement with two passes and no approximate index:

1. The scan scores every row on ``chunk.embedding_half``, a trigger-maintained
   fp16 copy, against an fp16 copy of the query (``halfvec_probe``).
2. A shortlist keeps every row whose exact score could still reach the final
   top ``limit`` or the floor, plus every row without a copy. Only those rows
   are re-scored exactly on ``embedding`` and ranked.

Both fp16 copies are scaled by a power of two so the L2 norm lies in
``[2**14, 2**15)`` (up to the float64 rounding of the computed norm, which the
slack below absorbs). Scaling by a power of two is exact and does not change a
cosine; every component stays below the norm and so far below the fp16 maximum
(65504), and the absolute rounding of tiny components is negligible next to
the norm. A vector gets a copy only when its norm lies in
``[2**-30, 2**14]``, so the scale factor is never below one: pgvector's
element-wise product then cannot underflow, and the exact float32 arithmetic
cannot overflow. A stored row without a copy (NULL) is always re-scored
exactly. A query outside that range gets no probe and every row is scored
exactly (the oracle itself).

Error bound. ``n`` is the dimension, ``u = 2**-24`` (float32 unit roundoff),
``g(k) = k u / (1 - k u)``. Let ``X`` be the exact score, ``C`` the real
cosine of the stored float32 vectors, ``C'`` the real cosine of the two fp16
copies, and ``A`` the approximate score.

* Quantisation. Each scaled float32 component ``v`` is exact (a float32
  times a power of two of at least one) and becomes ``fp16(v)``: an error of
  at most ``2**-11 |v|`` in the fp16 normal range and at most ``2**-24``
  absolute below it. With the scaled norm at least ``2**14`` (less a relative
  ``2**-40`` for the computed norm), a copy ``x'`` of ``x`` has
  ``|x' - x| <= rho |x|`` with ``rho = 2**-11 + 2**-22 + sqrt(n) 2**-38``, so
  the angle between them is at most ``asin(rho)``. Angles obey the triangle
  inequality and cosine is 1-Lipschitz in the angle:
  ``|C' - C| <= 2 asin(rho)``.
* Approximate pass. pgvector widens fp16 to float32 exactly. A product of two
  fp16 values has at most 22 significant bits and lies in the float32 normal
  range, so it is exact (fused or not). Each of the three sums is a float32
  sum of ``n`` terms in an order the compiler may change
  (``-fassociative-math``); any order is a tree of depth at most ``n - 1``, so
  the dot product is off by at most ``g(n - 1) |q'| |x'|`` and each squared
  norm by a relative ``g(n - 1)``. The widening to double and the product of
  the two norms are exact; the square root and the division round once each,
  the clamp to ``[-1, 1]`` only moves towards ``C'``, and ``1 - (1 - s)``
  rounds twice more: ``|A - C'| <= 2 g(n-1) / (1 - g(n-1)) + 2**-49``.
* Exact pass. The same analysis on float32 inputs, where each product also
  rounds once: ``|X - C| <= 2 g(n) / (1 - g(n)) + 2**-49``. Float32 underflow
  of tiny products adds at most ``n 2**-150`` against ``|q| |x| >= 2**-60``.

``recall_margin(n)`` adds the terms, inflates the sum, and adds ``2**-40``,
which covers the float64 rounding of the thresholds below. For ``n = 1024`` it
is about ``1.22e-3``.

Proof that the shortlist loses nothing. Let ``M`` be the true bound and
``m >= M + 2**-40`` the margin used. Let ``c`` be the ``limit``-th largest
approximate score above ``floor - m``. At least ``limit`` rows have
``A >= c`` and therefore ``X >= c - M``, so the exact ``limit``-th score is at
least ``c - M``. A row left out has ``A < c - 2M``, so ``X < c - M``: strictly
below every row of the final top ``limit``, so it can neither enter it nor
tie with a row there. A row with ``A <= floor - m`` has ``X <= floor``, which
the scoring rule rejects. A row with a copy of another dimension cannot score.
The kept rows are scored with the oracle's own expression and ranked by the
oracle's own order, so the result equals the full exact scan.

The analysis is of pgvector 0.8.7's C code (``HalfvecCosineSimilarity``,
``VectorCosineSimilarity``, ``cosine_distance``, and the ``vector``-to-
``halfvec`` cast), pinned in ``docker/postgres/Dockerfile``. Re-check it
before upgrading pgvector.
"""

import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass

# pgvector's limit for ``vector`` and ``halfvec``.
VECTOR_MAX_DIMENSION = 16000
# The scaled L2 norm lies in [2**SCALE_EXPONENT, 2**(SCALE_EXPONENT + 1)).
SCALE_EXPONENT = 14
# Norm range in which a vector gets an fp16 copy (stored) or a probe (query).
SAFE_NORM_MIN = 2.0**-30
SAFE_NORM_MAX = 2.0**14
_FLOAT32 = struct.Struct("<f")
_HALF = struct.Struct("<e")


@dataclass(frozen=True, slots=True)
class VectorQuery:
    """A recall query as PostgreSQL literals.

    ``vector`` spells the float32 query exactly; ``probe`` is its scaled fp16
    copy, or ``None`` when no approximation is safe and every row must be
    scored exactly.
    """

    dimension: int
    vector: str
    probe: str | None


def _float32(value: float) -> float:
    return float(_FLOAT32.unpack(_FLOAT32.pack(value))[0])


def prepare_query(embedding: Sequence[float]) -> VectorQuery | None:
    """Round a query to float32 and build its probe.

    ``None`` means the query cannot score anything: it is empty, longer than
    pgvector allows, not finite, outside float32, or zero after rounding.
    """
    if not embedding or len(embedding) > VECTOR_MAX_DIMENSION:
        return None
    query: list[float] = []
    for raw in embedding:
        value = float(raw)
        if not math.isfinite(value):
            return None
        try:
            query.append(_float32(value))
        except OverflowError:
            return None
    if not any(query):
        return None
    vector = "[" + ",".join(repr(value) for value in query) + "]"
    return VectorQuery(dimension=len(query), vector=vector, probe=halfvec_probe(query))


def halfvec_probe(query: Sequence[float]) -> str | None:
    """Return the scaled fp16 copy of a float32 query as a ``halfvec`` literal.

    Each component is rounded to fp16 once, here; the literal spells those
    values exactly, so PostgreSQL parses them without further rounding.
    """
    norm = math.sqrt(math.fsum(value * value for value in query))
    if not SAFE_NORM_MIN <= norm <= SAFE_NORM_MAX:
        return None
    # norm = mantissa * 2**exponent with mantissa in [0.5, 1).
    shift = SCALE_EXPONENT + 1 - math.frexp(norm)[1]
    halves = [_HALF.unpack(_HALF.pack(math.ldexp(value, shift)))[0] for value in query]
    return "[" + ",".join(repr(value) for value in halves) + "]"


def recall_margin(dimension: int) -> float:
    """Return a proven bound on ``|approximate - exact|`` (see module doc)."""
    n = max(1, dimension)
    rho = 2.0**-11 + 2.0**-22 + math.sqrt(n) * 2.0**-38
    quantisation = 2.0 * math.asin(rho)

    def g(k: int) -> float:
        return k * 2.0**-24 / (1.0 - k * 2.0**-24)

    approximate = 2.0 * g(n - 1) / (1.0 - g(n - 1)) + 2.0**-49
    exact = 2.0 * g(n) / (1.0 - g(n)) + 2.0**-49 + n * 2.0**-90
    return (quantisation + approximate + exact) * (1.0 + 2.0**-20) + 2.0**-40


__all__ = [
    "SAFE_NORM_MAX",
    "SAFE_NORM_MIN",
    "SCALE_EXPONENT",
    "VECTOR_MAX_DIMENSION",
    "VectorQuery",
    "halfvec_probe",
    "prepare_query",
    "recall_margin",
]
