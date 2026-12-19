"""fp16 unit vectors: the one storage and query format of every embedding.

Every embedding is stored as pgvector ``halfvec`` in ``chunk.embedding``, and
every query is prepared the same way. Whatever precision or scale a provider
returns (float32 or float64 JSON, normalized or not), ``to_unit_half``:

1. divides by the largest magnitude, then by the L2 norm (computed with
   ``math.fsum``), giving a unit vector without overflow or underflow;
2. rounds each component to IEEE fp16 once, in Python (round half to even).

Cosine similarity ignores length, so normalizing changes no score. After it
every component lies in ``[-1, 1]``, far below the fp16 maximum (65504), and
the rounding error of a component is at most ``2**-12`` of its value in the
normal range, or ``2**-25`` absolute below it. The cosine of two such vectors
differs from the cosine of the originals by at most about ``1e-3``; only
near-ties can swap order.

The literal written to PostgreSQL spells the fp16 values exactly, so the
``halfvec`` input parses them without a second rounding, and the stored row is
the same on every path (ORM write, query literal, test oracle).

The score of record is the dot product ``-(embedding <#> query)`` over the
scanned rows. Both sides are unit vectors, so it equals their cosine up to the
fp16 rounding of the norms (about ``1e-3``) and skips computing the norms. Rows
of another model or dimension never score; a zero vector scores 0. There is no
similarity threshold; ties keep ``id`` order.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.shared.unit_vector import VECTOR_MAX_DIMENSION, to_unit_half


@dataclass(frozen=True, slots=True)
class VectorQuery:
    """A recall query: its embedding space and its fp16 unit vector literal.

    ``model`` and ``dimension`` name the embedding space the vector belongs
    to; recall scores only rows written by that model with that dimension, so
    two models (even of the same dimension) never meet in one computation.
    """

    model: str
    dimension: int
    vector: str


def half_literal(values: Sequence[float]) -> str:
    """Spell fp16 values as a pgvector literal; ``repr`` is exact for them."""
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


def prepare_query(embedding: Sequence[float], model: str) -> VectorQuery | None:
    """Prepare a query exactly like a stored vector, for ``model``'s rows.

    ``None`` means the query cannot score anything: it is empty, longer than
    pgvector allows, not finite, or zero.
    """
    try:
        unit = to_unit_half(embedding)
    except ValueError:
        return None
    if not any(unit):
        return None
    return VectorQuery(model=model, dimension=len(unit), vector=half_literal(unit))


__all__ = [
    "VECTOR_MAX_DIMENSION",
    "VectorQuery",
    "half_literal",
    "prepare_query",
    "to_unit_half",
]
