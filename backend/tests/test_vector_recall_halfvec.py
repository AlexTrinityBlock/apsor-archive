"""The halfvec shortlist: its error bound, trigger, edge vectors, and RLS.

``vector_recall_domain`` proves that the approximate halfvec score is within
``recall_margin(n)`` of the exact float32 score and that the shortlist then
loses nothing. These tests check each piece: the bound against a bit-level
model of pgvector's arithmetic (any summation order) and against PostgreSQL
itself, the trigger against a Python model of the copy, and full recall
against the exact full-scan oracle on ties, scaled, tiny, huge, zero, and
wrong-dimension vectors and on queries without a probe. The RLS test proves
that the scan only ever sees the session owner's rows.
"""

import math
import random
import struct
from collections.abc import Callable, Sequence
from typing import Any, cast

import pytest
from sqlalchemy import Engine, text

from app.infrastructure.database.session import Database
from app.module.knowledge.domain.vector_recall_domain import (
    SAFE_NORM_MAX,
    SAFE_NORM_MIN,
    VECTOR_MAX_DIMENSION,
    halfvec_probe,
    prepare_query,
    recall_margin,
)
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from tests.conftest import UserClient
from tests.reference_retrieval import ReferenceChunkRepository

_F32 = struct.Struct("<f")
_F16 = struct.Struct("<e")


def _fl32(value: float) -> float:
    return cast(float, _F32.unpack(_F32.pack(value))[0])


def _fp16(value: float) -> float:
    return cast(float, _F16.unpack(_F16.pack(value))[0])


def _literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def _model_halfvec(vector: Sequence[float]) -> list[float] | None:
    """Python model of ``apsor_embedding_halfvec`` (see the migration)."""
    norm = math.sqrt(math.fsum(value * value for value in vector))
    if not SAFE_NORM_MIN <= norm <= SAFE_NORM_MAX:
        return None
    shift = 15 - math.frexp(norm)[1]
    assert shift >= 0
    return [_fp16(math.ldexp(value, shift)) for value in vector]


def _parse(literal: str) -> list[float]:
    return [float(value) for value in literal.strip("[]").split(",")]


def _float32_sum(terms: list[float], order: str, rng: random.Random) -> float:
    """Sum float32 terms in one of the orders pgvector's compiler may choose."""
    if order == "sequential":
        total = 0.0
        for term in terms:
            total = _fl32(total + term)
        return total
    if order == "lanes":
        lanes = [0.0] * 8
        count = (len(terms) // 8) * 8
        for index in range(count):
            lanes[index % 8] = _fl32(lanes[index % 8] + terms[index])
        total = 0.0
        for lane in lanes:
            total = _fl32(total + lane)
        for term in terms[count:]:
            total = _fl32(total + term)
        return total
    pending = list(terms)
    rng.shuffle(pending)
    while len(pending) > 1:
        index = rng.randrange(len(pending) - 1)
        pending[index : index + 2] = [_fl32(pending[index] + pending[index + 1])]
    return pending[0] if pending else 0.0


def _model_score(
    left: Sequence[float],
    right: Sequence[float],
    order: str,
    rng: random.Random,
    *,
    round_products: bool,
) -> float:
    """``1 - (a <=> b)`` rounded like pgvector's C code.

    fp16 products are exact in float32; float32 products round once
    (``round_products``).
    """

    def product(a: float, b: float) -> float:
        return _fl32(a * b) if round_products else a * b

    similarity = _float32_sum([product(a, b) for a, b in zip(left, right, strict=True)], order, rng)
    norm_left = _float32_sum([product(a, a) for a in left], order, rng)
    norm_right = _float32_sum([product(b, b) for b in right], order, rng)
    score = similarity / math.sqrt(norm_left * norm_right)
    score = min(1.0, max(-1.0, score))
    return 1.0 - (1.0 - score)


def _near_midpoint(value: float, direction: float) -> float:
    """Move a scaled value to just inside half an fp16 ulp from its grid point."""
    grid = _fp16(value)
    ulp = 2.0**-24 if abs(grid) < 2.0**-14 else 2.0 ** (math.frexp(grid)[1] - 11)
    return grid + direction * 0.4999 * ulp


def _aligned(vector: list[float], directions: Sequence[float]) -> list[float]:
    """A float32 vector whose fp16 rounding errors all point one way."""
    shift = 15 - math.frexp(math.sqrt(math.fsum(value * value for value in vector)))[1]
    return [
        _fl32(math.ldexp(_near_midpoint(math.ldexp(value, shift), direction), -shift))
        for value, direction in zip(vector, directions, strict=True)
    ]


def _adversarial(dimension: int, rng: random.Random, mode: str) -> tuple[list[float], list[float]]:
    query = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
    if mode == "parallel":
        vector = [value + rng.gauss(0.0, 1e-3) for value in query]
    elif mode == "anti":
        vector = [-value + rng.gauss(0.0, 1e-3) for value in query]
    elif mode == "orthogonal":
        vector = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
    else:  # mixed magnitudes, including components far below the fp16 range
        vector = [rng.gauss(0.0, 1.0) * 10.0 ** rng.uniform(-12, 0) for _ in range(dimension)]
        vector[0] = rng.choice((-1.0, 1.0)) * rng.uniform(0.5, 2.0)
    scale = 2.0 ** rng.randrange(-20, 6)
    directions = [math.copysign(1.0, q * v) for q, v in zip(query, vector, strict=True)]
    stored = _aligned([value * scale for value in vector], directions)
    return _aligned(query, [-direction for direction in directions]), stored


def test_recall_margin_bounds_the_modelled_pgvector_error() -> None:
    """|approximate - exact| <= recall_margin(n) under every summation order."""
    rng = random.Random(20261128)
    worst = 0.0
    for dimension, trials in ((3, 300), (8, 300), (48, 200), (1024, 20)):
        margin = recall_margin(dimension)
        for trial in range(trials):
            mode = ("parallel", "anti", "orthogonal", "mixed")[trial % 4]
            query_raw, stored = _adversarial(dimension, rng, mode)
            prepared = prepare_query(query_raw)
            assert prepared is not None and prepared.probe is not None
            query = _parse(prepared.vector)
            assert query == query_raw
            probe = _parse(prepared.probe)
            copy = _model_halfvec(stored)
            assert copy is not None
            for exact_order in ("sequential", "lanes", "random"):
                exact = _model_score(query, stored, exact_order, rng, round_products=True)
                for order in ("sequential", "lanes", "random"):
                    approximate = _model_score(probe, copy, order, rng, round_products=False)
                    error = abs(approximate - exact)
                    assert error <= margin, (dimension, mode, order, error, margin)
                    worst = max(worst, error / margin)
    # The bound is not vacuous: the aligned cases use a visible part of it.
    assert worst > 0.05


def test_recall_margin_has_the_documented_size() -> None:
    assert 1.21e-3 < recall_margin(1024) < 1.23e-3
    margins = [recall_margin(n) for n in (1, 16, 384, 1024, 4096, VECTOR_MAX_DIMENSION)]
    assert margins == sorted(margins)
    assert recall_margin(VECTOR_MAX_DIMENSION) < 6e-3


def test_query_is_rounded_to_float32_and_probed_in_fp16() -> None:
    rng = random.Random(7)
    for _ in range(200):
        exponent = rng.uniform(-7, 3)
        raw = [rng.gauss(0.0, 1.0) * 10.0**exponent for _ in range(rng.randrange(1, 64))]
        prepared = prepare_query(raw)
        assert prepared is not None and prepared.probe is not None
        query = _parse(prepared.vector)
        assert query == [_fl32(value) for value in raw]
        halves = _parse(prepared.probe)
        norm = math.sqrt(math.fsum(value * value for value in query))
        shift = 15 - math.frexp(norm)[1]
        assert halves == [_fp16(math.ldexp(value, shift)) for value in query]
        assert 2.0**14 <= norm * 2.0**shift < 2.0**15
        assert max(abs(value) for value in halves) <= 2.0**15
        # Every literal value is exact, so PostgreSQL parses it as is.
        assert all(_fp16(value) == value for value in halves)
    for empty in ([], [0.0, 0.0], [1e-50], [1.0, math.inf], [math.nan], [1e39]):
        assert prepare_query(empty) is None
    assert prepare_query([1.0] * (VECTOR_MAX_DIMENSION + 1)) is None
    # Valid float32 queries outside the safe range are scored exactly.
    for unsafe in ([1e5, 1.0], [1e-10, 0.0]):
        prepared = prepare_query(unsafe)
        assert prepared is not None and prepared.probe is None
    assert halfvec_probe([0.5]) == "[16384.0]"


def _insert_vectors(
    owner_engine: Engine,
    user_id: int,
    vectors: Sequence[Sequence[float] | None],
    *,
    source_base: int,
) -> list[int]:
    ids: list[int] = []
    with owner_engine.begin() as connection:
        for index, vector in enumerate(vectors):
            ids.append(
                int(
                    connection.execute(
                        text(
                            "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, "
                            "content, char_count, token_count, embedding, embedding_model, "
                            "is_current, created_at, updated_at) VALUES (:user_id, 'history', "
                            ":source_id, 1, 'vector', 6, 1, CAST(:embedding AS vector), 'test', "
                            "true, now(), now()) RETURNING id"
                        ),
                        {
                            "user_id": user_id,
                            "source_id": source_base + index,
                            "embedding": None if vector is None else _literal(vector),
                        },
                    ).scalar_one()
                )
            )
    return ids


def _stored(owner_engine: Engine, ids: Sequence[int]) -> dict[int, Any]:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT id, embedding::real[]::float8[], "
                "embedding_half::real[]::float8[] FROM chunk WHERE id = ANY(:ids)"
            ),
            {"ids": list(ids)},
        ).all()
    return {
        int(row[0]): (
            None if row[1] is None else [float(v) for v in row[1]],
            None if row[2] is None else [float(v) for v in row[2]],
        )
        for row in rows
    }


def test_halfvec_copy_follows_the_embedding(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    rng = random.Random(3)
    vectors: list[list[float] | None] = [
        [1, 2.5, -3],
        [rng.gauss(0.0, 0.05) for _ in range(1024)],
        [12000.0, -9000.0, 3.0],  # a large norm, still inside the safe range
        [1e-8, -2e-8, 3e-40],  # below fp16 before scaling
        [2.0**14, 0.0],  # the largest safe norm
        [2.0**-30, 0.0],  # the smallest safe norm
        [1e5, 1.0],  # above the safe range
        [1e-10, 0.0],  # below the safe range
        [0.0, 0.0, 0.0],
        None,
    ]
    ids = _insert_vectors(owner_engine, alice.user_id, vectors, source_base=10_000)
    stored = _stored(owner_engine, ids)
    for chunk_id, vector in zip(ids, vectors, strict=True):
        embedding, half = stored[chunk_id]
        if vector is None:
            assert embedding is None and half is None
            continue
        assert embedding == [_fl32(value) for value in vector]
        assert half == _model_halfvec(embedding), str(vector)[:80]
    assert [stored[chunk_id][1] is None for chunk_id in ids] == [
        *([False] * 6),
        *([True] * 4),
    ]

    first = ids[0]
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chunk SET embedding = '[0.25, -8, 1e-3]'::vector WHERE id = :id"),
            {"id": first},
        )
    expected = _model_halfvec([_fl32(value) for value in (0.25, -8, 1e-3)])
    assert _stored(owner_engine, [first])[first][1] == expected
    # The copy cannot be written out of step with the float32 vector.
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chunk SET embedding_half = '[1,1,1]'::halfvec WHERE id = :id"),
            {"id": first},
        )
        connection.execute(
            text("UPDATE chunk SET content = 'edited' WHERE id = :id"), {"id": first}
        )
    assert _stored(owner_engine, [first])[first][1] == expected
    with owner_engine.begin() as connection:
        connection.execute(text("UPDATE chunk SET embedding = NULL WHERE id = :id"), {"id": first})
    assert _stored(owner_engine, [first])[first] == (None, None)


def test_postgres_scores_stay_within_the_margin(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    """pgvector's own arithmetic, on aligned-rounding vectors, obeys the bound."""
    alice = user_client_factory("alice")
    rng = random.Random(42)
    worst = 0.0
    for dimension, trials in ((48, 40), (1024, 16)):
        margin = recall_margin(dimension)
        for trial in range(trials):
            mode = ("parallel", "anti", "orthogonal", "mixed")[trial % 4]
            query_raw, stored = _adversarial(dimension, rng, mode)
            (chunk_id,) = _insert_vectors(
                owner_engine, alice.user_id, [stored], source_base=20_000 + trial + dimension
            )
            prepared = prepare_query(query_raw)
            assert prepared is not None and prepared.probe is not None
            with owner_engine.connect() as connection:
                approximate, exact = connection.execute(
                    text(
                        "SELECT 1 - (embedding_half <=> CAST(:probe AS halfvec)), "
                        "1 - (embedding <=> CAST(:query AS vector)) FROM chunk WHERE id = :id"
                    ),
                    {"probe": prepared.probe, "query": prepared.vector, "id": chunk_id},
                ).one()
            error = abs(float(approximate) - float(exact))
            assert error <= margin, (dimension, mode, error, margin)
            worst = max(worst, error / margin)
    assert worst > 0.01


def _edge_vectors(dimension: int, rng: random.Random) -> tuple[list[float], list[list[float]]]:
    base = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
    other = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
    vectors: list[list[float]] = []
    vectors += [list(base) for _ in range(230)]  # exact ties across limit 200
    vectors += [[2.0 * value for value in base] for _ in range(10)]  # scaled copies
    vectors += [[value * 1e-12 for value in base] for _ in range(5)]  # no copy: tiny
    vectors += [[value * 3e2 for value in base] for _ in range(5)]  # large, still has a copy
    vectors += [[value * 1e5 for value in base] for _ in range(3)]  # no copy: huge
    vectors += [[value + rng.gauss(0.0, 1e-6) for value in base] for _ in range(20)]  # near-ties
    vectors += [
        [a + 0.05 * k * b for a, b in zip(base, other, strict=True)] for k in range(1, 60)
    ]
    vectors += [[rng.gauss(0.0, 1.0) for _ in range(dimension)] for _ in range(200)]
    vectors += [[0.0] * dimension, [0.5, 0.5]]
    vectors += [[-value for value in base] for _ in range(3)]
    rng.shuffle(vectors)
    return base, vectors


@pytest.mark.parametrize("dimension", [48, 1024])
def test_edge_vectors_and_ties_match_the_oracle(
    dimension: int,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    rng = random.Random(dimension)
    base, vectors = _edge_vectors(dimension, rng)
    _insert_vectors(owner_engine, alice.user_id, vectors, source_base=30_000)
    queries: list[list[float]] = [
        base,
        [value * 3.0 for value in base],
        [-value for value in base],
        [rng.gauss(0.0, 1.0) for _ in range(dimension)],
        [value * 1e5 for value in base],  # no probe: the exact full scan
        [value * 1e-12 for value in base],  # no probe: the exact full scan
        [rng.gauss(0.0, 1.0) for _ in range(dimension + 1)],  # no row has this length
        [0.0] * dimension,  # cannot score
    ]
    database = cast(Database, alice.client.app.state.db)

    async def compare() -> int:
        checked = 0
        async with database.user_session(alice.user_id, "user") as session:
            optimised = ChunkRepository(session, alice.user_id)
            reference = ReferenceChunkRepository(session, alice.user_id)
            for query in queries:
                for limit, scan_limit in (
                    (1, 20_000),
                    (3, 20_000),
                    (200, 20_000),
                    (229, 20_000),
                    (230, 20_000),
                    (231, 20_000),
                    (600, 20_000),
                    (50, 97),  # a scan limit inside the tie block
                ):
                    options: dict[str, Any] = {
                        "limit": limit,
                        "scan_limit": scan_limit,
                        "source_kinds": None,
                    }
                    expected = await reference.vector_candidates(query, **options)
                    actual = await optimised.vector_candidates(query, **options)
                    assert actual == expected, (limit, scan_limit, query[:2])
                    checked += len(expected)
        return checked

    assert alice.client.portal.call(compare) > 0


def test_vector_scan_only_sees_the_session_owner(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    rng = random.Random(9)
    shared = [rng.gauss(0.0, 1.0) for _ in range(64)]
    alice_ids = set(_insert_vectors(owner_engine, alice.user_id, [shared] * 3, source_base=1))
    bob_ids = set(_insert_vectors(owner_engine, bob.user_id, [shared] * 3, source_base=1))
    database = cast(Database, alice.client.app.state.db)
    options: dict[str, Any] = {"limit": 10, "scan_limit": 1000, "source_kinds": None}

    async def scan() -> tuple[set[int], set[int], set[int]]:
        async with database.user_session(alice.user_id, "user") as session:
            own = await ChunkRepository(session, alice.user_id).vector_candidates(
                shared, **options
            )
            # A repository bound to Bob inside Alice's RLS context sees nothing.
            foreign = await ChunkRepository(session, bob.user_id).vector_candidates(
                shared, **options
            )
        async with database.user_session(bob.user_id, "user") as session:
            bobs = await ChunkRepository(session, bob.user_id).vector_candidates(
                shared, **options
            )
        return (
            {hit.chunk_id for hit in own},
            {hit.chunk_id for hit in foreign},
            {hit.chunk_id for hit in bobs},
        )

    own, foreign, bobs = alice.client.portal.call(scan)
    assert own == alice_ids
    assert foreign == set()
    assert bobs == bob_ids
