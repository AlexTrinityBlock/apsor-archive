"""Every embedding is stored and queried as an fp16 unit vector.

``to_unit_half`` converts any provider output (float64 JSON, any scale) once;
``UnitHalfVector`` applies it on every ORM write; recall scores the stored
fp16 vectors directly. These tests pin the conversion, the automatic write
path, the score accuracy against float64 cosine, the plain-SQL oracle, and the
owner boundary of the scan.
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
    VECTOR_MAX_DIMENSION,
    half_literal,
    prepare_query,
    to_unit_half,
)
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from tests.conftest import UserClient
from tests.reference_retrieval import ReferenceChunkRepository

_HALF = struct.Struct("<e")


def _is_fp16(value: float) -> bool:
    return _HALF.unpack(_HALF.pack(value))[0] == value


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(math.fsum(x * x for x in a))
    norm_b = math.sqrt(math.fsum(y * y for y in b))
    return dot / (norm_a * norm_b)


def test_conversion_gives_fp16_unit_vectors_of_any_input_scale() -> None:
    rng = random.Random(1)
    for dimension in (1, 3, 256, 384, 1536):
        raw = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
        for scale in (1.0, 1e-300, 1e-30, 3.7, 1e30, 1e300):
            unit = to_unit_half([value * scale for value in raw])
            assert len(unit) == dimension
            assert all(_is_fp16(value) and abs(value) <= 1.0 for value in unit)
            norm = math.sqrt(math.fsum(value * value for value in unit))
            assert abs(norm - 1.0) < 2e-3
            assert _cosine(unit, raw) > 1.0 - 1e-5
    # A power-of-two scale is exact, so the result is identical.
    raw = [rng.gauss(0.0, 1.0) for _ in range(64)]
    assert to_unit_half(raw) == to_unit_half([value * 1024.0 for value in raw])


def test_conversion_edge_cases() -> None:
    assert to_unit_half([0.0, 0.0, 0.0]) == [0.0, 0.0, 0.0]
    assert to_unit_half([3.0, 4.0]) == [_HALF.unpack(_HALF.pack(v))[0] for v in (0.6, 0.8)]
    for bad in ([], [1.0] * (VECTOR_MAX_DIMENSION + 1), [1.0, math.nan], [math.inf, 1.0]):
        with pytest.raises(ValueError):
            to_unit_half(bad)
        assert prepare_query(bad) is None
    assert prepare_query([0.0, 0.0]) is None
    prepared = prepare_query([3.0, 4.0])
    assert prepared is not None
    assert prepared.dimension == 2
    assert prepared.vector == half_literal(to_unit_half([3.0, 4.0]))


@pytest.mark.parametrize("dimension", [256, 384, 1536])
def test_fp16_scores_stay_close_to_float64_cosine(dimension: int) -> None:
    rng = random.Random(dimension)
    worst = 0.0
    for _ in range(200):
        a = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
        b = [x + rng.gauss(0.0, 0.8) for x in a]
        worst = max(worst, abs(_cosine(to_unit_half(a), to_unit_half(b)) - _cosine(a, b)))
    assert worst < 1e-3


def _insert_vectors(
    owner_engine: Engine,
    user_id: int,
    vectors: Sequence[Sequence[float]],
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
                            ":source_id, 1, 'vector', 6, 1, CAST(:embedding AS halfvec), "
                            "'test', true, now(), now()) RETURNING id"
                        ),
                        {
                            "user_id": user_id,
                            "source_id": source_base + index,
                            "embedding": half_literal(to_unit_half(vector)),
                        },
                    ).scalar_one()
                )
            )
    return ids


def test_orm_writes_convert_provider_output_automatically(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    rng = random.Random(7)
    (chunk_id,) = _insert_vectors(owner_engine, alice.user_id, [[1.0, 0.0]], source_base=1)
    provider_output = [rng.gauss(0.0, 1.0) * 123.456 for _ in range(1536)]
    database = cast(Database, alice.client.app.state.db)

    async def write() -> None:
        async with database.user_session(alice.user_id, "user") as session:
            await ChunkRepository(session, alice.user_id).update_embedding(
                chunk_id, provider_output, "float64-api"
            )

    alice.client.portal.call(write)
    with owner_engine.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT embedding::real[]::float8[], pg_typeof(embedding)::text FROM chunk "
                "WHERE id = :id"
            ),
            {"id": chunk_id},
        ).one()
    assert stored[1] == "halfvec"
    assert [float(value) for value in stored[0]] == to_unit_half(provider_output)


def _edge_vectors(dimension: int, rng: random.Random) -> tuple[list[float], list[list[float]]]:
    base = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
    other = [rng.gauss(0.0, 1.0) for _ in range(dimension)]
    vectors: list[list[float]] = []
    vectors += [list(base) for _ in range(230)]  # exact ties across limit 200
    vectors += [[1e-30 * value for value in base] for _ in range(5)]  # tiny input
    vectors += [[1e30 * value for value in base] for _ in range(5)]  # huge input
    vectors += [[value + rng.gauss(0.0, 1e-6) for value in base] for _ in range(20)]  # near-ties
    vectors += [[a + 0.05 * k * b for a, b in zip(base, other, strict=True)] for k in range(1, 60)]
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
        [value * 1e30 for value in base],
        [value * 1e-30 for value in base],
        [rng.gauss(0.0, 1.0) for _ in range(dimension + 1)],  # no row has this length
        [0.0] * dimension,  # cannot score
    ]
    database = cast(Database, alice.client.app.state.db)

    async def compare() -> int:
        checked = 0
        async with database.user_session(alice.user_id, "user") as session:
            production = ChunkRepository(session, alice.user_id)
            reference = ReferenceChunkRepository(session, alice.user_id)
            for query in queries:
                for limit, scan_limit in ((1, 20_000), (200, 20_000), (231, 20_000), (50, 97)):
                    options: dict[str, Any] = {
                        "limit": limit,
                        "scan_limit": scan_limit,
                        "source_kinds": None,
                    }
                    expected = await reference.vector_candidates(query, **options)
                    actual = await production.vector_candidates(query, **options)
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
            own = await ChunkRepository(session, alice.user_id).vector_candidates(shared, **options)
            # A repository bound to Bob inside Alice's RLS context sees nothing.
            foreign = await ChunkRepository(session, bob.user_id).vector_candidates(
                shared, **options
            )
        async with database.user_session(bob.user_id, "user") as session:
            bobs = await ChunkRepository(session, bob.user_id).vector_candidates(shared, **options)
        return (
            {hit.chunk_id for hit in own},
            {hit.chunk_id for hit in foreign},
            {hit.chunk_id for hit in bobs},
        )

    own, foreign, bobs = alice.client.portal.call(scan)
    assert own == alice_ids
    assert foreign == set()
    assert bobs == bob_ids
