"""The optimised hybrid search returns exactly what the original path returned.

The oracle is ``ReferenceChunkRepository``, the pre-optimisation BM25 and
cosine queries kept verbatim, driven serially. The optimised path uses the
float32 shortlist, the merged BM25 round trips, and concurrent lanes on extra
``user_session`` scopes. Results must match bit for bit: same ids, order,
scores, and content. Cross-account tests prove that concurrent lanes stay
inside their own owner's RLS context.
"""

import asyncio
import json
import random
import struct
from collections.abc import Callable
from typing import Any, cast

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database
from app.infrastructure.embedding.hashing_embedder import HashingEmbedder
from app.module.knowledge.domain.vector_recall_domain import (
    approximate_scores,
    exact_cosine,
    query_vector,
    shortlist,
)
from app.module.knowledge.protocol.chunk_lane_protocol import ChunkLanesProtocol
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.repository.chunk_lane_repository import ChunkRepositoryLanes
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from app.module.knowledge.repository.file_repository import FileRepository
from app.module.knowledge.repository.memory_repository import MemoryRepository
from app.module.knowledge.repository.summary_repository import SummaryRepository
from app.module.knowledge.service.search_service import SearchService
from app.shared.text.ngram import term_frequencies
from tests.conftest import UserClient
from tests.helpers import create_memory, create_text
from tests.reference_retrieval import ReferenceChunkRepository

QUERIES: tuple[tuple[str, int, bool], ...] = (
    ("wrench chassis repair", 3, False),
    ("garden harvest tomatoes", 2, True),
    ("grandmother letter harbor", 5, False),
    ("外婆的信", 3, False),
    ("婆", 2, True),
    ("unmatched zzqx", 2, False),
)
KNOWLEDGE_KINDS = ("file", "memory", "summary")
HISTORY_KINDS = ("history",)


class _NoCache:
    async def get_json(self, key: str) -> None:
        return None

    async def set_json(self, key: str, value: object, ttl_seconds: int) -> None:
        return None

    async def get_version(self, scope: str = "index") -> int:
        return 1


def _texts(prefix: str) -> list[str]:
    return [
        f"{prefix} The wrench slipped on the chassis during the repair. A wrench is a hand tool.",
        f"{prefix} Grandmother wrote a letter from the harbor about the garden and the tomatoes.",
        f"{prefix} The garden harvest this year: tomatoes, beans, and a basket of herbs.",
        f"{prefix} 外婆寫的信放在機座下面，提到港口和外婆的花園。",
        f"{prefix} Notes on chassis welding, harbor cranes, and a long letter about repair.",
    ]


def _seed_archive(user: UserClient, prefix: str) -> None:
    for index, content in enumerate(_texts(prefix)):
        create_text(user.client, f"/notes/{prefix.lower()}-{index}.md", content)
    # Two byte-identical files have identical vectors: a tie that must keep
    # the original scan order.
    duplicate = _texts(prefix)[1]
    create_text(user.client, f"/notes/{prefix.lower()}-copy-a.md", duplicate)
    create_text(user.client, f"/notes/{prefix.lower()}-copy-b.md", duplicate)
    memory_ids: list[int] = []
    for index, content in enumerate(_texts(prefix)[:4]):
        created = create_memory(user.client, content, f"2026-09-0{index + 1}T09:00:00Z")
        memory = cast(dict[str, Any], created["memory"])
        memory_ids.append(int(memory["memory_id"]))
    summary = user.client.post(
        "/api/v1/summaries",
        json={"memory_ids": memory_ids, "force": True},
    )
    assert summary.status_code == 201, summary.text


def _seed_history(owner_engine: Engine, user_id: int, prefix: str, dimension: int) -> None:
    """Insert conversation-history windows the way the history indexer stores them."""
    embedder = HashingEmbedder(dimension=dimension)
    windows = [
        f"{prefix} user: did grandmother send another letter from the harbor?",
        f"{prefix} assistant: yes, the letter mentions the garden harvest and tomatoes",
        f"{prefix} user: the wrench broke again during the chassis repair",
        f"{prefix} 外婆問花園的番茄熟了沒",
        "ok",
    ]
    with owner_engine.begin() as connection:
        for index, content in enumerate(windows):
            frequencies = term_frequencies(content)
            chunk_id = connection.execute(
                text(
                    "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                    "char_count, token_count, embedding, embedding_model, is_current, "
                    "created_at, updated_at) VALUES (:user_id, 'history', :source_id, 1, "
                    ":content, :chars, :tokens, CAST(:embedding AS jsonb), 'hash', true, "
                    "now(), now()) RETURNING id"
                ),
                {
                    "user_id": user_id,
                    "source_id": 900_000 + user_id * 100 + index,
                    "content": content,
                    "chars": len(content),
                    "tokens": sum(frequencies.values()),
                    "embedding": json.dumps(embedder._embed_one(content)),
                },
            ).scalar_one()
            for gram, frequency in frequencies.items():
                connection.execute(
                    text(
                        "INSERT INTO chunk_ngram (chunk_id, user_id, gram, term_frequency) "
                        "VALUES (:chunk_id, :user_id, :gram, :frequency)"
                    ),
                    {
                        "chunk_id": chunk_id,
                        "user_id": user_id,
                        "gram": gram,
                        "frequency": frequency,
                    },
                )


def _add_awkward_vectors(owner_engine: Engine, user_id: int) -> None:
    """Rows the float32 prefilter cannot score and must leave to the exact path."""
    with owner_engine.begin() as connection:
        ids = [
            int(row)
            for row in connection.execute(
                text(
                    "SELECT id FROM chunk WHERE user_id = :user_id AND source_kind = 'file' "
                    "AND is_current ORDER BY id LIMIT 4"
                ),
                {"user_id": user_id},
            ).scalars()
        ]
        # Numeric strings: no packed copy; the exact path parses them as before.
        connection.execute(
            text(
                "UPDATE chunk SET embedding = (SELECT jsonb_agg(to_jsonb(value::text) "
                "ORDER BY ordinal) FROM jsonb_array_elements(embedding) WITH ORDINALITY "
                "AS element(value, ordinal)) WHERE id = :id"
            ),
            {"id": ids[0]},
        )
        # A vector so small that float32 rounds it to zero.
        connection.execute(
            text(
                "UPDATE chunk SET embedding = (SELECT jsonb_agg(to_jsonb(value::text::float8 "
                "* 1e-35) ORDER BY ordinal) FROM jsonb_array_elements(embedding) WITH "
                "ORDINALITY AS element(value, ordinal)) WHERE id = :id"
            ),
            {"id": ids[1]},
        )
        # Another dimension and an all-zero vector are skipped by both paths.
        connection.execute(
            text("UPDATE chunk SET embedding = '[0.5, 0.5]'::jsonb WHERE id = :id"),
            {"id": ids[2]},
        )
        connection.execute(
            text(
                "UPDATE chunk SET embedding = (SELECT jsonb_agg(0) FROM "
                "jsonb_array_elements(embedding)) WHERE id = :id"
            ),
            {"id": ids[3]},
        )
        packed = connection.execute(
            text(
                "SELECT id, embedding_packed IS NULL FROM chunk WHERE id = ANY(:ids) ORDER BY id"
            ),
            {"ids": ids},
        ).all()
    assert dict(packed) == {ids[0]: True, ids[1]: False, ids[2]: False, ids[3]: False}


def _service(
    state: Any,
    session: AsyncSession,
    user_id: int,
    repository: ChunkRepositoryProtocol,
    lanes: ChunkLanesProtocol | None,
) -> SearchService:
    settings = state.settings
    return SearchService(
        user_id=user_id,
        chunk_repository=repository,
        file_repository=FileRepository(session, user_id),
        memory_repository=MemoryRepository(session, user_id),
        summary_repository=SummaryRepository(session, user_id),
        embedder=state.ai_runtime.embedder,
        cache=_NoCache(),
        cache_ttl_seconds=settings.cache_ttl_seconds,
        candidate_limit=settings.search_candidate_limit,
        vector_scan_limit=settings.search_vector_scan_limit,
        lanes=lanes,
    )


def _payload(response: Any) -> dict[str, Any]:
    body = cast(dict[str, Any], response.model_dump(mode="json"))
    body.pop("elapsed_ms")
    return body


async def _reference_search(
    database: Database, state: Any, user_id: int, query: tuple[str, int, bool]
) -> dict[str, Any]:
    async with database.user_session(user_id, "user") as session:
        service = _service(
            state, session, user_id, ReferenceChunkRepository(session, user_id), None
        )
        response = await service.search(
            query[0], result_number=query[1], include_history=query[2]
        )
        return _payload(response)


async def _optimised_search(
    database: Database,
    state: Any,
    user_id: int,
    query: tuple[str, int, bool],
    limiter: asyncio.Semaphore,
) -> dict[str, Any]:
    lanes = ChunkRepositoryLanes(database, user_id=user_id, role="user", limiter=limiter)
    async with database.user_session(user_id, "user") as session:
        service = _service(state, session, user_id, ChunkRepository(session, user_id), lanes)
        response = await service.search(
            query[0], result_number=query[1], include_history=query[2]
        )
        return _payload(response)


def _owned_ids(owner_engine: Engine, user_id: int) -> dict[str, set[int]]:
    with owner_engine.connect() as connection:
        return {
            "chunk": set(
                connection.execute(
                    text("SELECT id FROM chunk WHERE user_id = :u"), {"u": user_id}
                ).scalars()
            ),
            "file": set(
                connection.execute(
                    text("SELECT id FROM file WHERE user_id = :u"), {"u": user_id}
                ).scalars()
            ),
            "memory": set(
                connection.execute(
                    text("SELECT id FROM memory WHERE user_id = :u"), {"u": user_id}
                ).scalars()
            ),
            "summary": set(
                connection.execute(
                    text("SELECT id FROM memory_summary WHERE user_id = :u"), {"u": user_id}
                ).scalars()
            ),
        }


def _assert_owned(payload: dict[str, Any], owned: dict[str, set[int]]) -> None:
    for item in payload["file_results"]:
        assert item["file_id"] in owned["file"]
        assert item["chunk_id"] in owned["chunk"]
    for item in payload["memory_results"]:
        assert item["memory_id"] in owned["memory"]
    for item in payload["summary_results"]:
        assert item["memory_summary_id"] in owned["summary"]
    for item in payload["history_results"]:
        assert item["chunk_id"] in owned["chunk"]


def _two_seeded_accounts(
    user_client_factory: Callable[..., UserClient], owner_engine: Engine
) -> tuple[UserClient, UserClient]:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    _seed_archive(alice, "Alice")
    _seed_archive(bob, "Bob")
    dimension = alice.client.app.state.ai_runtime.embedder.dimension
    _seed_history(owner_engine, alice.user_id, "Alice", dimension)
    _seed_history(owner_engine, bob.user_id, "Bob", dimension)
    _add_awkward_vectors(owner_engine, alice.user_id)
    # Fresh statistics now, so a background auto-analyze cannot change a plan
    # (and the scan order of tied vectors) between the oracle and the
    # optimised run.
    with owner_engine.begin() as connection:
        connection.execute(text("ANALYZE chunk, chunk_ngram, file, memory, memory_summary"))
    return alice, bob


def test_optimised_search_matches_the_reference_exactly(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice, _bob = _two_seeded_accounts(user_client_factory, owner_engine)
    test_client: TestClient = alice.client
    state = test_client.app.state
    database = cast(Database, state.db)

    async def compare() -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
        results = []
        for query in QUERIES:
            reference = await _reference_search(database, state, alice.user_id, query)
            concurrent = await _optimised_search(
                database, state, alice.user_id, query, asyncio.Semaphore(4)
            )
            # A spent lane budget falls back to the serial path on one session.
            serial = await _optimised_search(
                database, state, alice.user_id, query, asyncio.Semaphore(1)
            )
            results.append((reference, concurrent, serial))
        return results

    compared = test_client.portal.call(compare)
    non_empty = 0
    for (reference, concurrent, serial), query in zip(compared, QUERIES, strict=True):
        assert concurrent == reference, query
        assert serial == reference, query
        if reference["file_results"] or reference["history_results"]:
            non_empty += 1
    assert non_empty >= 4


def test_repository_lanes_match_the_reference(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice, _bob = _two_seeded_accounts(user_client_factory, owner_engine)
    state = alice.client.app.state
    database = cast(Database, state.db)
    embedder = state.ai_runtime.embedder

    async def compare() -> int:
        checked = 0
        async with database.user_session(alice.user_id, "user") as session:
            optimised = ChunkRepository(session, alice.user_id)
            reference = ReferenceChunkRepository(session, alice.user_id)
            for query, _number, include_history in QUERIES:
                vector = (await embedder.embed([query]))[0]
                for kinds, limit in ((KNOWLEDGE_KINDS, 200), (HISTORY_KINDS, 128), (None, 3)):
                    for history in (include_history, True):
                        expected = await reference.vector_candidates(
                            vector,
                            limit=limit,
                            scan_limit=20_000,
                            include_history=history,
                            source_kinds=kinds,
                        )
                        actual = await optimised.vector_candidates(
                            vector,
                            limit=limit,
                            scan_limit=20_000,
                            include_history=history,
                            source_kinds=kinds,
                        )
                        assert actual == expected, (query, kinds, history)
                        terms = query.lower().split()
                        text_options: dict[str, Any] = {
                            "candidate_limit": limit,
                            "include_history": history,
                            "source_kinds": kinds,
                        }
                        assert await optimised.text_candidates(
                            terms, **text_options
                        ) == await reference.text_candidates(terms, **text_options)
                        ids = [candidate.chunk_id for candidate in expected]
                        assert await optimised.bm25_for_chunk_ids(
                            ids, terms, include_history=history, source_kinds=kinds
                        ) == await reference.bm25_for_chunk_ids(
                            ids, terms, include_history=history, source_kinds=kinds
                        )
                        checked += len(expected)
        return checked

    assert alice.client.portal.call(compare) > 0


def test_concurrent_lanes_never_cross_accounts(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice, bob = _two_seeded_accounts(user_client_factory, owner_engine)
    state = alice.client.app.state
    database = cast(Database, state.db)
    owned = {
        alice.user_id: _owned_ids(owner_engine, alice.user_id),
        bob.user_id: _owned_ids(owner_engine, bob.user_id),
    }

    async def interleaved() -> list[tuple[int, int, dict[str, Any], dict[str, Any]]]:
        expected = {
            (user_id, index): await _reference_search(database, state, user_id, query)
            for user_id in owned
            for index, query in enumerate(QUERIES)
        }
        limiter = asyncio.Semaphore(4)
        jobs = [
            (user_id, index)
            for _round in range(2)
            for index in range(len(QUERIES))
            for user_id in owned
        ]
        actual = await asyncio.gather(
            *(
                _optimised_search(database, state, user_id, QUERIES[index], limiter)
                for user_id, index in jobs
            )
        )
        return [
            (user_id, index, result, expected[(user_id, index)])
            for (user_id, index), result in zip(jobs, actual, strict=True)
        ]

    results = alice.client.portal.call(interleaved)
    for user_id, index, actual, expected in results:
        assert actual == expected, (user_id, QUERIES[index])
        _assert_owned(actual, owned[user_id])
        other = next(other_id for other_id in owned if other_id != user_id)
        assert not {item["chunk_id"] for item in actual["file_results"]} & owned[other]["chunk"]
    assert any(result[2]["file_results"] for result in results)


def test_search_lanes_carry_the_owner_rls_context(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice, bob = _two_seeded_accounts(user_client_factory, owner_engine)
    database = cast(Database, alice.client.app.state.db)
    bob_chunks = _owned_ids(owner_engine, bob.user_id)["chunk"]

    async def inspect() -> tuple[list[tuple[str, str, str]], set[int], bool, int]:
        limiter = asyncio.Semaphore(2)
        lanes = ChunkRepositoryLanes(database, user_id=alice.user_id, role="user", limiter=limiter)
        contexts: list[tuple[str, str, str]] = []
        visible: set[int] = set()
        async with lanes.lanes(2) as repositories:
            assert repositories is not None
            # The budget is spent: a second search must not wait, it gets None.
            async with lanes.lanes(2) as exhausted:
                spent = exhausted is None
            for repository in repositories:
                session = cast(ChunkRepository, repository).session
                row = (
                    await session.execute(
                        text(
                            "SELECT current_user, current_setting('app.user_id'), "
                            "current_setting('app.user_role')"
                        )
                    )
                ).one()
                contexts.append((str(row[0]), str(row[1]), str(row[2])))
                visible |= set((await session.execute(text("SELECT id FROM chunk"))).scalars())
        released = 0
        async with lanes.lanes(2) as again:
            released = len(again or [])
        return contexts, visible, spent, released

    contexts, visible, spent, released = alice.client.portal.call(inspect)
    assert contexts == [("apsor_app", str(alice.user_id), "user")] * 2
    assert visible
    assert not visible & bob_chunks
    assert spent
    assert released == 2


def test_packed_vector_follows_the_embedding(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    create_text(alice.client, "/notes/packed.md", "The wrench slipped on the chassis.")
    with owner_engine.begin() as connection:
        chunk_id, width, dimension = connection.execute(
            text(
                "SELECT id, length(embedding_packed), jsonb_array_length(embedding) "
                "FROM chunk WHERE user_id = :u"
            ),
            {"u": alice.user_id},
        ).one()
        assert width == 4 * dimension
        connection.execute(
            text("UPDATE chunk SET embedding = '[1, 2.5, -3]'::jsonb WHERE id = :id"),
            {"id": chunk_id},
        )
        assert connection.execute(
            text("SELECT embedding_packed FROM chunk WHERE id = :id"), {"id": chunk_id}
        ).scalar_one() == bytes.fromhex("3f800000" "40200000" "c0400000")
        connection.execute(
            text("UPDATE chunk SET embedding = NULL WHERE id = :id"), {"id": chunk_id}
        )
        assert (
            connection.execute(
                text("SELECT embedding_packed FROM chunk WHERE id = :id"), {"id": chunk_id}
            ).scalar_one()
            is None
        )


def test_float32_shortlist_never_drops_an_exact_top_candidate() -> None:
    """Pure check of the shortlist proof over random and near-tied vectors."""
    generator = random.Random(20261128)
    dimension = 48
    for trial in range(40):
        base = [generator.gauss(0.0, 1.0) for _ in range(dimension)]
        rows: list[list[float]] = []
        for _ in range(300):
            if generator.random() < 0.3:
                # Near-duplicates of one vector: scores closer than float32 noise.
                rows.append([value + generator.gauss(0.0, 1e-9) for value in base])
            else:
                rows.append([generator.gauss(0.0, 1.0) for _ in range(dimension)])
        query, norm = query_vector([generator.gauss(0.0, 1.0) for _ in range(dimension)])
        limit = generator.choice((1, 5, 50, 128, 400))
        floor = generator.choice((-1.0, 0.0, 0.12))
        exact = [cast(float, exact_cosine(query, norm, raw)) for raw in rows]

        expected = sorted(
            (index for index in range(len(rows)) if exact[index] > floor),
            key=lambda index: exact[index],
            reverse=True,
        )[:limit]

        packed = [struct.pack(f">{dimension}f", *raw) for raw in rows]
        scores, unsafe = approximate_scores(query, norm, packed)
        keep = shortlist(scores, unsafe, limit=limit, floor=floor)
        actual = sorted(
            (index for index in range(len(rows)) if keep[index] and exact[index] > floor),
            key=lambda index: exact[index],
            reverse=True,
        )[:limit]
        assert actual == expected, trial
