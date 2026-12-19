"""The ``halfvec`` column type every stored embedding uses."""

from typing import Any

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

from app.shared.unit_vector import to_unit_half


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


__all__ = ["UnitHalfVector"]
