"""Automatic re-embed after a model change, the HNSW index, and its settings.

Offline: embeddings come from a fake embedder. The HNSW index is pgvector's
own, built in the per-worker test database and dropped again by each test that
builds one, so later tests keep the exact plan.
"""

import asyncio
import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import Engine, text

from app.infrastructure.database.session import Database
from app.module.knowledge.dependencies import build_embedding_reindexer
from app.module.knowledge.domain.vector_recall_domain import (
    half_literal,
    prepare_query,
    to_unit_half,
)
from app.module.knowledge.domain.vector_search_domain import (
    DEFAULT_VECTOR_SEARCH,
    EXACT_SEARCH,
    HNSW_INDEX_PREFIX,
    HnswIndexSpec,
    InvalidVectorSearchSettingsError,
    VectorSearchSettings,
)
from app.module.knowledge.exception.domain_error import EmbeddingProviderError
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from app.module.knowledge.repository.vector_index_repository import VectorIndexRepository
from app.module.knowledge.service.vector_maintenance_worker import (
    STATE_PAUSED,
    VectorMaintenanceWorker,
)
from tests.conftest import UserClient
from tests.helpers import create_memory

DIMENSION = 8
HNSW_SEARCH = VectorSearchSettings(mode="hnsw")
NEW_MODEL = "fake-new"
OLD_MODEL = "fake-old"
_SOURCE_IDS = iter(range(700_000, 799_000))

pytestmark = pytest.mark.xdist_group("hnsw")


class _FakeEmbedder:
    """Deterministic embedder; ``error`` makes every call fail with that status."""

    def __init__(self, model_name: str = NEW_MODEL, dimension: int = DIMENSION) -> None:
        self.model_name = model_name
        self.dimension = dimension
        self.error: int | None = None
        self.poison: str | None = None
        self.malformed: str | None = None  # Texts answered with an empty vector.
        self.returned_dimension: int | None = None  # Misconfigured provider.
        self.before_return: Callable[[], None] | None = None  # A concurrent write.
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.error is not None:
            raise EmbeddingProviderError("simulated", status_code=self.error)
        if self.poison is not None and any(self.poison in value for value in texts):
            raise EmbeddingProviderError("bad input", status_code=400)
        if self.before_return is not None:
            self.before_return()
        size = self.returned_dimension or self.dimension
        return [
            []
            if self.malformed is not None and self.malformed in value
            else [float((len(value) + index) % 5 + 1) for index in range(size)]
            for value in texts
        ]


class _Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += timedelta(seconds=seconds)


def _insert(
    engine: Engine,
    user_id: int | None,
    vectors: list[list[float]],
    *,
    model: str,
    kind: str = "memory",
) -> list[int]:
    ids: list[int] = []
    with engine.begin() as connection:
        for index, vector in enumerate(vectors):
            content = f"passage {index}"
            ids.append(
                int(
                    connection.execute(
                        text(
                            "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, "
                            "content, char_count, token_count, embedding, embedding_model, "
                            "is_current, created_at, updated_at) VALUES (:user_id, :kind, "
                            ":source_id, 1, :content, :chars, 1, CAST(:embedding AS halfvec), "
                            ":model, true, now(), now()) RETURNING id"
                        ),
                        {
                            "user_id": user_id,
                            "kind": kind,
                            "source_id": next(_SOURCE_IDS),
                            "content": content,
                            "chars": len(content),
                            "embedding": half_literal(to_unit_half(vector)),
                            "model": model,
                        },
                    ).scalar_one()
                )
            )
    return ids


def _models(engine: Engine) -> dict[str | None, int]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT embedding_model, count(*) FROM chunk GROUP BY embedding_model")
        ).all()
    return {row[0]: int(row[1]) for row in rows}


def _managed_indexes(engine: Engine) -> dict[str, bool]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.relname, i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE i.indrelid = 'chunk'::regclass AND c.relname LIKE :prefix"
            ),
            {"prefix": f"{HNSW_INDEX_PREFIX}%"},
        ).all()
    return {str(row[0]): bool(row[1]) for row in rows}


@pytest.fixture
def drop_hnsw(owner_engine: Engine) -> Iterator[None]:
    """Drop every managed HNSW index the test built, so later tests stay exact."""
    yield
    with owner_engine.begin() as connection:
        for name in _managed_indexes(owner_engine):
            connection.execute(text(f"DROP INDEX IF EXISTS {name}"))


def _worker(
    client: Any,
    embedder: _FakeEmbedder,
    settings: list[VectorSearchSettings],
    *,
    clock: _Clock | None = None,
    index_repository: Any = None,
) -> VectorMaintenanceWorker:
    database = cast(Database, client.app.state.db)

    async def refresh() -> _FakeEmbedder:
        return embedder

    async def load() -> VectorSearchSettings:
        return settings[0]

    return VectorMaintenanceWorker(
        database=database,
        embedder_refresh=refresh,
        settings_loader=load,
        reindexer=build_embedding_reindexer(database, None),
        index_repository=index_repository or VectorIndexRepository(database.engine),
        interval_seconds=0,
        **({"now": clock} if clock is not None else {}),
    )


# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------


def test_settings_follow_pgvector_bounds() -> None:
    assert not DEFAULT_VECTOR_SEARCH.uses_hnsw
    assert not EXACT_SEARCH.uses_hnsw
    assert HNSW_SEARCH.uses_hnsw
    with pytest.raises(InvalidVectorSearchSettingsError):
        VectorSearchSettings(m=16, ef_construction=31)
    with pytest.raises(InvalidVectorSearchSettingsError):
        VectorSearchSettings(ef_search=1001)
    with pytest.raises(InvalidVectorSearchSettingsError):
        VectorSearchSettings(m=1, ef_construction=64)
    with pytest.raises(InvalidVectorSearchSettingsError):
        VectorSearchSettings(scan_mem_multiplier=0.5)
    settings = VectorSearchSettings(mode="hnsw", ef_search=100)
    assert settings.query_settings()["hnsw.ef_search"] == "100"
    assert settings.cache_token() != HNSW_SEARCH.cache_token()
    assert EXACT_SEARCH.cache_token() == DEFAULT_VECTOR_SEARCH.cache_token() == "exact"


def test_index_name_changes_with_every_build_input() -> None:
    base = HnswIndexSpec(model="a", dimension=256, m=16, ef_construction=64)
    names = {
        base.name,
        HnswIndexSpec(model="b", dimension=256, m=16, ef_construction=64).name,
        HnswIndexSpec(model="a", dimension=384, m=16, ef_construction=64).name,
        HnswIndexSpec(model="a", dimension=256, m=24, ef_construction=64).name,
        HnswIndexSpec(model="a", dimension=256, m=16, ef_construction=128).name,
    }
    assert len(names) == 5
    assert base.name.startswith(f"{HNSW_INDEX_PREFIX}256_")


# ---------------------------------------------------------------------------
# Recall: model filter, HNSW plan, and the short-result fallback
# ---------------------------------------------------------------------------


def test_recall_never_mixes_models_of_the_same_dimension(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    rng = random.Random(3)
    vectors = [[rng.gauss(0.0, 1.0) for _ in range(DIMENSION)] for _ in range(6)]
    new_ids = set(_insert(owner_engine, alice.user_id, vectors, model=NEW_MODEL))
    _insert(owner_engine, alice.user_id, vectors, model=OLD_MODEL)
    database = cast(Database, alice.client.app.state.db)

    async def recall() -> set[int]:
        async with database.user_session(alice.user_id, "user") as session:
            hits = await ChunkRepository(session, alice.user_id).vector_candidates(
                vectors[0], model=NEW_MODEL, limit=50
            )
        return {hit.chunk_id for hit in hits}

    assert alice.client.portal.call(recall) == new_ids


def test_hnsw_index_serves_the_filtered_query_and_matches_exact(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
    drop_hnsw: None,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    rng = random.Random(11)
    alice_vectors = [[rng.gauss(0.0, 1.0) for _ in range(DIMENSION)] for _ in range(300)]
    _insert(owner_engine, alice.user_id, alice_vectors, model=NEW_MODEL)
    _insert(
        owner_engine,
        bob.user_id,
        [[rng.gauss(0.0, 1.0) for _ in range(DIMENSION)] for _ in range(300)],
        model=NEW_MODEL,
    )
    database = cast(Database, alice.client.app.state.db)
    spec = HnswIndexSpec(model=NEW_MODEL, dimension=DIMENSION, m=16, ef_construction=64)
    alice.client.portal.call(VectorIndexRepository(database.engine).build, spec)
    assert _managed_indexes(owner_engine) == {spec.name: True}
    with owner_engine.begin() as connection:
        connection.execute(text("ANALYZE chunk"))

    search = VectorSearchSettings(mode="hnsw", ef_search=1000, iterative_scan="relaxed_order")
    query = alice_vectors[7]

    async def compare() -> tuple[str, list[int], list[int], list[int]]:
        async with database.user_session(alice.user_id, "user") as session:
            repository = ChunkRepository(session, alice.user_id)
            # Prove the planner can use the index for exactly this statement.
            await session.execute(text("SET LOCAL enable_seqscan = off"))
            await session.execute(text("SET LOCAL enable_bitmapscan = off"))
            await repository._apply_hnsw_settings(search)
            prepared = prepare_query(query, NEW_MODEL)
            assert prepared is not None
            statement = repository._hnsw_vector_scores(
                repository._vector_scan_filters(False, ("memory",), prepared),
                prepared,
                20,
            )
            compiled = statement.compile(
                dialect=session.bind.dialect,  # type: ignore[union-attr]
                compile_kwargs={"literal_binds": True},
            )
            plan = "\n".join(
                str(row[0]) for row in (await session.execute(text(f"EXPLAIN {compiled}"))).all()
            )
            hnsw = await repository.vector_candidates(
                query, model=NEW_MODEL, limit=20, source_kinds=("memory",), search=search
            )
            exact = await repository.vector_candidates(
                query, model=NEW_MODEL, limit=20, source_kinds=("memory",)
            )
            # More than the account holds: the short HNSW result is repeated exactly.
            everything = await repository.vector_candidates(
                query, model=NEW_MODEL, limit=1000, search=search
            )
        return (
            plan,
            [hit.chunk_id for hit in hnsw],
            [hit.chunk_id for hit in exact],
            [hit.chunk_id for hit in everything],
        )

    plan, hnsw, exact, everything = alice.client.portal.call(compare)
    assert spec.name in plan, plan
    assert hnsw == exact
    assert len(everything) == 300


# ---------------------------------------------------------------------------
# The worker: re-embed, index build, switch to exact
# ---------------------------------------------------------------------------


def test_worker_reembeds_stale_vectors_then_builds_and_drops_the_index(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
    drop_hnsw: None,
) -> None:
    alice = user_client_factory("alice")
    rng = random.Random(5)
    _insert(
        owner_engine,
        alice.user_id,
        [[rng.gauss(0.0, 1.0) for _ in range(4)] for _ in range(70)],
        model=OLD_MODEL,
    )
    _insert(owner_engine, None, [[1.0, 0.0, 0.0, 0.0]], model=OLD_MODEL, kind="story_memory")
    embedder = _FakeEmbedder()
    settings = [HNSW_SEARCH]
    worker = _worker(alice.client, embedder, settings)

    first = alice.client.portal.call(worker.run_once)
    assert first.reembedded == 71
    assert first.stale_remaining == 0
    assert _models(owner_engine) == {NEW_MODEL: 71}
    assert _managed_indexes(owner_engine) == {}

    second = alice.client.portal.call(worker.run_once)
    assert second.index_built is not None
    assert _managed_indexes(owner_engine) == {second.index_built: True}

    # A new m rebuilds under a new name and drops the old index.
    settings[0] = VectorSearchSettings(mode="hnsw", m=24, ef_construction=128)
    third = alice.client.portal.call(worker.run_once)
    assert third.index_built not in (None, second.index_built)
    assert _managed_indexes(owner_engine) == {cast(str, third.index_built): True}

    settings[0] = EXACT_SEARCH
    fourth = alice.client.portal.call(worker.run_once)
    assert fourth.indexes_dropped == 1
    assert _managed_indexes(owner_engine) == {}


def test_worker_pauses_on_provider_failure_and_parks_rejected_text(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    _insert(owner_engine, alice.user_id, [[1.0, 2.0]] * 3, model=OLD_MODEL)
    embedder = _FakeEmbedder()
    embedder.error = 503
    clock = _Clock()
    worker = _worker(alice.client, embedder, [EXACT_SEARCH], clock=clock)

    paused = alice.client.portal.call(worker.run_once)
    assert paused.reembedded == 0
    assert worker.provider_breaker.is_open(clock())
    calls = embedder.calls
    assert alice.client.portal.call(worker.run_once).state == STATE_PAUSED
    assert embedder.calls == calls  # no provider call while paused
    assert _models(owner_engine) == {OLD_MODEL: 3}

    # The provider recovers; one text is rejected as input and becomes pending.
    embedder.error = None
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chunk SET content = 'poison' WHERE id = (SELECT min(id) FROM chunk)")
        )
    embedder.poison = "poison"
    clock.advance(3600)
    alice.client.portal.call(worker.run_once)
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT embedding IS NULL, embedding_model, embedding_failures "
                "FROM chunk ORDER BY id"
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        (True, None, 1),
        (False, NEW_MODEL, 0),
        (False, NEW_MODEL, 0),
    ]


def _chunk_rows(engine: Engine) -> list[tuple[str, bool, str | None, int]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT content, embedding IS NULL, embedding_model, embedding_failures "
                "FROM chunk ORDER BY id"
            )
        ).all()
    return [(row[0], row[1], row[2], row[3]) for row in rows]


def test_vectors_of_another_dimension_are_stale_too(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    # Same model name, but written at 4 dimensions: the active space is 8.
    _insert(owner_engine, alice.user_id, [[1.0, 2.0, 3.0, 4.0]] * 2, model=NEW_MODEL)
    worker = _worker(alice.client, _FakeEmbedder(), [EXACT_SEARCH])

    assert alice.client.portal.call(worker.run_once).reembedded == 2
    with owner_engine.connect() as connection:
        dims = connection.execute(text("SELECT DISTINCT vector_dims(embedding) FROM chunk")).all()
    assert [row[0] for row in dims] == [DIMENSION]


def test_one_malformed_text_never_stalls_the_reembed(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    _insert(owner_engine, alice.user_id, [[1.0, 2.0]] * 3, model=OLD_MODEL)
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chunk SET content = 'broken' WHERE id = (SELECT min(id) FROM chunk)")
        )
    embedder = _FakeEmbedder()
    embedder.malformed = "broken"
    worker = _worker(alice.client, embedder, [EXACT_SEARCH])

    cycle = alice.client.portal.call(worker.run_once)
    assert cycle.reembedded == 2
    assert cycle.stale_remaining == 0
    assert not worker.provider_breaker.is_open(datetime.now(UTC))
    assert [row[1:] for row in _chunk_rows(owner_engine)] == [
        (True, None, 1),
        (False, NEW_MODEL, 0),
        (False, NEW_MODEL, 0),
    ]


def test_vectors_of_the_wrong_dimension_pause_instead_of_looping(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    _insert(owner_engine, alice.user_id, [[1.0, 2.0]] * 2, model=OLD_MODEL)
    embedder = _FakeEmbedder()
    embedder.returned_dimension = DIMENSION - 3
    clock = _Clock()
    worker = _worker(alice.client, embedder, [EXACT_SEARCH], clock=clock)

    cycle = alice.client.portal.call(worker.run_once)
    assert cycle.reembedded == 0
    assert worker.provider_breaker.is_open(clock())
    assert _models(owner_engine) == {OLD_MODEL: 2}


def test_a_concurrent_write_wins_over_the_reembed(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    edited, rejected, plain = _insert(
        owner_engine, alice.user_id, [[1.0, 2.0]] * 3, model=OLD_MODEL
    )
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chunk SET content = 'poison' WHERE id = :id"), {"id": rejected}
        )
    embedder = _FakeEmbedder()
    embedder.malformed = "poison"

    def concurrent_edit() -> None:
        # Another writer changes two rows after the batch was read.
        embedder.before_return = None
        with owner_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE chunk SET content = content || ' (edited)', "
                    "updated_at = updated_at + interval '1 second' WHERE id IN (:a, :b)"
                ),
                {"a": edited, "b": rejected},
            )

    embedder.before_return = concurrent_edit
    worker = _worker(alice.client, embedder, [EXACT_SEARCH])
    first = alice.client.portal.call(worker.run_once)
    assert first.reembedded == 1
    rows = {row[0]: row[1:] for row in _chunk_rows(owner_engine)}
    # Neither the stale vector write nor the pending mark touched an edited row.
    assert rows["passage 0 (edited)"] == (False, OLD_MODEL, 0)
    assert rows["poison (edited)"] == (False, OLD_MODEL, 0)
    assert rows["passage 2"] == (False, NEW_MODEL, 0)
    assert plain
    # The edited rows are still stale, so the next cycle picks them up.
    second = alice.client.portal.call(worker.run_once)
    assert second.reembedded == 1
    rows = {row[0]: row[1:] for row in _chunk_rows(owner_engine)}
    assert rows["passage 0 (edited)"] == (False, NEW_MODEL, 0)
    assert rows["poison (edited)"] == (True, None, 1)


def test_failed_index_build_is_dropped_and_retried_later(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    _insert(owner_engine, alice.user_id, [[1.0, 2.0, 3.0]] * 2, model=NEW_MODEL)
    embedder = _FakeEmbedder(dimension=3)

    class _FailingIndex:
        def __init__(self) -> None:
            self.builds = 0
            self.dropped: list[str] = []

        def lock(self) -> Any:
            class _Held:
                async def __aenter__(self) -> bool:
                    return True

                async def __aexit__(self, *args: object) -> None:
                    return None

            return _Held()

        async def list_indexes(self) -> list[Any]:
            return []

        async def build(self, spec: HnswIndexSpec) -> None:
            self.builds += 1
            raise RuntimeError("out of memory")

        async def drop(self, name: str) -> None:
            self.dropped.append(name)

    index = _FailingIndex()
    clock = _Clock()
    worker = _worker(alice.client, embedder, [HNSW_SEARCH], clock=clock, index_repository=index)
    alice.client.portal.call(worker.run_once)
    assert index.builds == 1
    assert len(index.dropped) == 1
    alice.client.portal.call(worker.run_once)
    assert index.builds == 1  # backing off
    clock.advance(3600)
    alice.client.portal.call(worker.run_once)
    assert index.builds == 2


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def test_root_reads_and_writes_vector_search_settings(
    client: Any,
    user_client_factory: Callable[..., UserClient],
) -> None:
    response = client.get("/api/v1/settings/vector-search")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["config"] == body["defaults"]
    assert body["status"]["stale_chunks"] == 0

    update = {**body["defaults"], "mode": "hnsw", "ef_search": 200}
    saved = client.put("/api/v1/settings/vector-search", json=update)
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["mode"] == "hnsw"
    assert client.get("/api/v1/settings/vector-search").json()["config"]["ef_search"] == 200

    bad = client.put(
        "/api/v1/settings/vector-search", json={**update, "m": 40, "ef_construction": 64}
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_request"
    out_of_range = client.put("/api/v1/settings/vector-search", json={**update, "ef_search": 0})
    assert out_of_range.status_code == 400
    # Without iterative scans, ef_search below the 256-candidate pool is refused.
    short = client.put(
        "/api/v1/settings/vector-search",
        json={**update, "iterative_scan": "off", "ef_search": 255},
    )
    assert short.status_code == 400
    assert short.json()["error"] == "invalid_request"
    enough = client.put(
        "/api/v1/settings/vector-search",
        json={**update, "iterative_scan": "off", "ef_search": 256},
    )
    assert enough.status_code == 200, enough.text

    reset = client.post("/api/v1/settings/vector-search/reset")
    assert reset.json()["config"] == body["defaults"]

    bob = user_client_factory("bob")
    assert bob.client.get("/api/v1/settings/vector-search").status_code == 403
    assert bob.client.put("/api/v1/settings/vector-search", json=update).status_code == 403


def test_search_api_works_in_both_modes(client: Any) -> None:
    create_memory(client, "Grandmother wrote a letter from the harbor.", "2026-12-01T10:00:00Z")
    for mode in ("exact", "hnsw"):
        defaults = client.get("/api/v1/settings/vector-search").json()["defaults"]
        assert (
            client.put(
                "/api/v1/settings/vector-search", json={**defaults, "mode": mode}
            ).status_code
            == 200
        )
        found = client.get("/api/v1/search", params={"query": "harbor letter"})
        assert found.status_code == 200, found.text
        assert found.json()["memory_results"], mode


def test_run_forever_stops(user_client_factory: Callable[..., UserClient]) -> None:
    alice = user_client_factory("alice")
    worker = _worker(alice.client, _FakeEmbedder(), [EXACT_SEARCH])

    async def run() -> None:
        stop = asyncio.Event()
        stop.set()
        await worker.run_forever(stop)

    alice.client.portal.call(run)
