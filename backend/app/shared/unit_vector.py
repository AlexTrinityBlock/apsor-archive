"""The fp16 unit vector: the one storage and comparison format of every embedding.

``to_unit_half`` divides by the largest magnitude, then by the L2 norm
(computed with ``math.fsum``), and rounds each component to IEEE fp16 once
(round half to even). ``knowledge/domain/vector_recall_domain.py`` explains
the error bounds and the recall scoring built on it; the MCP slice stores tool
vectors in the same format and the agent's tool search compares them with the
same dot product.
"""

import math
import struct
from collections.abc import Sequence

# pgvector's limit for ``halfvec``.
VECTOR_MAX_DIMENSION = 16000
_HALF = struct.Struct("<e")


def to_unit_half(values: Sequence[float]) -> list[float]:
    """Return ``values`` as an fp16-rounded unit vector.

    A zero vector stays zero (it never scores). Raises ``ValueError`` for an
    empty or over-long vector or a non-finite component, which PostgreSQL
    would reject too.
    """
    if not values or len(values) > VECTOR_MAX_DIMENSION:
        raise ValueError("embedding dimension out of range")
    floats = [float(value) for value in values]
    if not all(math.isfinite(value) for value in floats):
        raise ValueError("embedding has a non-finite component")
    largest = max(abs(value) for value in floats)
    if largest == 0.0:
        return [0.0] * len(floats)
    scaled = [value / largest for value in floats]
    norm = math.sqrt(math.fsum(value * value for value in scaled))
    return [_HALF.unpack(_HALF.pack(value / norm))[0] for value in scaled]


__all__ = ["VECTOR_MAX_DIMENSION", "to_unit_half"]
