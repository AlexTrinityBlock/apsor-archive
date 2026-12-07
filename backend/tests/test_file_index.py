"""File windows, search result counts, and per-account index rebuilds.

A file cut before the windows existed is simulated by replacing a new file's
window chunks with large overlapping chunks and stamping the old shape key,
exactly as such a file looks after the migration.
"""

from dataclasses import dataclass
from itertools import pairwise
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.agent.domain.tool_args import SearchKnowledgeArgs
from app.module.agent.domain.tool_catalog import DEFAULT_SEARCH_RESULT_NUMBER
from app.module.agent.service.tool_registry import _search_limits
from app.module.knowledge.dependencies import build_file_index_rebuild_worker
from app.module.knowledge.domain.chunking_domain import chunk_text, reassemble_chunks
from app.module.knowledge.domain.file_index_domain import (
    DEFAULT_SEARCH_LIMITS,
    InvalidSearchLimitsError,
    RebuildEstimateInputs,
    SearchLimits,
    estimate_rebuild,
)
from app.module.knowledge.exception.domain_error import ChatUsageLimitExceededError
from app.module.knowledge.model.file_index_model import FileIndexRebuildJobModel
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from app.module.knowledge.repository.file_index_repository import FileIndexRepository
from app.shared.text.windows import (
    WINDOW_CHARS,
    WINDOW_OVERLAP_CHARS,
    WINDOW_SHAPE,
    WINDOW_STRIDE_CHARS,
    join_windows,
    text_windows,
)
from tests.conftest import UserClient
from tests.helpers import create_text

# The key the former character profile stamped on a file version.
LEGACY_KEY = "chars:4000:500:c1"
LEGACY_SIZE = 4_000
LEGACY_OVERLAP = 500


def _document(words: int = 1_400) -> str:
    sentences = [
        f"Sentence {index} remembers the harbour lighthouse and the blue kettle."
        for index in range(words // 10)
    ]
    return " ".join(sentences) + " Finally the zephyrquill marker closes the story."


def _legacy_pieces(document: str) -> list[str]:
    """Large overlapping chunks, the shape of a file indexed before the windows.

    Like the former character chunker, every piece starts and ends at a word
    boundary and repeats about ``LEGACY_OVERLAP`` characters of the previous one.
    """
    pieces: list[str] = []
    start = 0
    while True:
        end = min(start + LEGACY_SIZE, len(document))
        if end < len(document):
            end = document.rindex(" ", start, end)
        pieces.append(document[start:end])
        if end >= len(document):
            return pieces
        start = document.index(" ", end - LEGACY_OVERLAP) + 1


def _age_to_legacy(
    engine: Engine,
    user_id: int,
    file_id: int,
    document: str,
    *,
    context: str | None = None,
) -> list[str]:
    """Replace a file's windows with old-shape chunks and stamp the old key."""
    pieces = _legacy_pieces(document)
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM chunk WHERE source_kind = 'file' AND source_id = :id"),
            {"id": file_id},
        )
        for index, piece in enumerate(pieces, start=1):
            connection.execute(
                text(
                    "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                    "context, char_count, token_count, is_current, created_at, updated_at) "
                    "VALUES (:user_id, 'file', :file_id, :index, :content, :context, "
                    ":chars, 1, true, now(), now())"
                ),
                {
                    "user_id": user_id,
                    "file_id": file_id,
                    "index": index,
                    "content": piece,
                    "context": None if context is None else f"{context} {index}",
                    "chars": len(piece),
                },
            )
        connection.execute(
            text("UPDATE file SET chunk_profile = :key, total_chunks = :count WHERE id = :id"),
            {"key": LEGACY_KEY, "count": len(pieces), "id": file_id},
        )
    return pieces


def _legacy_file(
    client: TestClient,
    engine: Engine,
    user_id: int,
    path: str,
    document: str,
    *,
    context: str | None = None,
) -> int:
    file_id = int(cast(int, create_text(client, path, document)["id"]))
    _age_to_legacy(engine, user_id, file_id, document, context=context)
    return file_id


# --- pure rules ---------------------------------------------------------------


def test_windows_are_256_chars_with_a_32_char_overlap() -> None:
    source = "".join(str(index % 10) for index in range(600))

    windows = text_windows(source)

    assert [(window.start, window.end) for window in windows] == [(0, 256), (224, 480), (448, 600)]
    assert [window.content for window in windows] == [
        source[0:256],
        source[224:480],
        source[448:600],
    ]
    assert [window.index for window in windows] == [1, 2, 3]
    assert (WINDOW_CHARS, WINDOW_OVERLAP_CHARS, WINDOW_STRIDE_CHARS) == (256, 32, 224)
    assert WINDOW_SHAPE == "windows:256:32:w1"
    for previous, current in pairwise(windows):
        assert previous.content[-WINDOW_OVERLAP_CHARS:] == current.content[:WINDOW_OVERLAP_CHARS]


def test_short_and_exact_texts_are_one_window() -> None:
    assert [window.content for window in text_windows("  a short memory \r\n")] == [
        "a short memory"
    ]
    exact = "x" * WINDOW_CHARS
    assert [window.content for window in text_windows(exact)] == [exact]
    assert text_windows("   \n\x00 ") == []


def test_file_drafts_index_the_raw_text() -> None:
    raw = "\r\n  Heading line\r\n" + ("記憶與檔案。" * 120) + "\r\nlast line\x00 end  "
    drafts = chunk_text(raw)
    assert len(drafts) > 2
    for draft in drafts:
        assert draft.char_start is not None and draft.char_end is not None
        located = raw[draft.char_start : draft.char_end]
        # The raw slice is the window once line endings and NULs are normalized.
        assert located.replace("\r\n", "\n").replace("\x00", "") == draft.content
    normalized = raw.replace("\r\n", "\n").replace("\x00", "").strip()
    assert join_windows([draft.content for draft in drafts]) == normalized
    assert reassemble_chunks([d.content for d in drafts], windowed=True) == normalized


def test_reassembly_of_older_chunks_preserves_the_text() -> None:
    document = _document(3_000)
    pieces = _legacy_pieces(document)
    assert len(pieces) > 2
    assert reassemble_chunks(pieces, windowed=False) == document
    assert reassemble_chunks(["first part", "second part"], windowed=False) == (
        "first part\nsecond part"
    )


def test_search_limits_validation() -> None:
    assert DEFAULT_SEARCH_LIMITS == SearchLimits(16, 16, 16)
    for values in ((0, 16, 16), (16, 0, 16), (16, 16, 0)):
        with pytest.raises(InvalidSearchLimitsError):
            SearchLimits(*values)


def test_rebuild_estimate_counts_windows() -> None:
    inputs = RebuildEstimateInputs(
        files=10,
        source_chars=224_000,
        large_files=1,
        large_file_chars=22_400,
    )
    estimate = estimate_rebuild(
        inputs,
        context_enabled=True,
        embedding_batch_size=16,
        context_concurrency=4,
    )
    # 224,000 characters / a 224-character stride.
    assert estimate.est_chunks == 1_000
    assert estimate.context_calls == 1_000 - 100
    assert estimate.files_without_context == 1
    assert estimate.minutes_low <= estimate.minutes_high
    without = estimate_rebuild(
        inputs,
        context_enabled=False,
        embedding_batch_size=16,
        context_concurrency=4,
    )
    assert without.context_calls == 0
    assert without.files_without_context == 10


# --- agent default top-k --------------------------------------------------------


@dataclass
class _Services:
    file_search_top_k: int | None
    memory_search_top_k: int | None = None
    summary_search_top_k: int | None = None


def test_search_limits_use_the_configured_top_k_of_every_kind() -> None:
    """Tools are always the latest: every conversation uses the configured top-k."""
    omitted = SearchKnowledgeArgs(query="harbour")
    explicit = SearchKnowledgeArgs(query="harbour", result_number=5)
    services = cast(Any, _Services(30, 20, 12))
    # (memory, file, summary)
    assert _search_limits(omitted, services) == (20, 30, 12)
    assert _search_limits(explicit, services) == (5, 5, 5)
    assert _search_limits(omitted, cast(Any, _Services(None))) == (8, 8, 8)
    assert DEFAULT_SEARCH_RESULT_NUMBER == 8


def test_search_schema_never_states_the_configured_number() -> None:
    schema = SearchKnowledgeArgs.model_json_schema()["properties"]["result_number"]
    assert "30" not in schema["description"]
    assert schema.get("default") is None


# --- API and worker -------------------------------------------------------------


def _chunks(engine: Engine, file_id: int) -> list[Any]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT id, chunk_index, content, context, char_count, char_start, "
                    "char_end, is_current, rebuild_job_id "
                    "FROM chunk WHERE source_kind = 'file' AND source_id = :file_id "
                    "ORDER BY is_current DESC, chunk_index"
                ),
                {"file_id": file_id},
            ).all()
        )


def _file_row(engine: Engine, file_id: int) -> Any:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT chunk_profile, total_chunks FROM file WHERE id = :id"),
            {"id": file_id},
        ).one()


def _drain(client: TestClient) -> int:
    worker = build_file_index_rebuild_worker(client.app.state, client.app.state.db)
    assert client.portal is not None
    return cast(int, client.portal.call(worker.drain))


def test_new_files_are_cut_into_windows_with_ranges(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    document = _document()
    file_id = int(cast(int, create_text(client, "/notes/windows.txt", document)["id"]))
    rows = _chunks(owner_engine, file_id)
    expected = text_windows(document)
    assert [row.content for row in rows] == [window.content for window in expected]
    assert [(row.char_start, row.char_end) for row in rows] == [
        (window.start, window.end) for window in expected
    ]
    assert all(row.char_count <= WINDOW_CHARS for row in rows)
    assert _file_row(owner_engine, file_id).chunk_profile == WINDOW_SHAPE
    assert _file_row(owner_engine, file_id).total_chunks == len(rows)
    status = client.get("/api/v1/file-index/status").json()
    assert status["files_outdated"] == 0
    up_to_date = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"})
    assert up_to_date.status_code == 409
    assert up_to_date.json()["error"] == "file_index_up_to_date"


def test_settings_read_for_everyone_write_for_root(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    member: UserClient = user_client_factory()
    read = member.client.get("/api/v1/settings/file-index")
    assert read.status_code == 200, read.text
    body = read.json()
    defaults = {"file_search_top_k": 16, "memory_search_top_k": 16, "summary_search_top_k": 16}
    assert body["config"] == defaults
    assert body["defaults"] == defaults
    assert set(body) == {"config", "defaults", "limits", "updated_at"}

    denied = member.client.put("/api/v1/settings/file-index", json={"file_search_top_k": 8})
    assert denied.status_code == 403
    assert member.client.post("/api/v1/settings/file-index/rebuild-all").status_code == 403
    assert member.client.get("/api/v1/settings/file-index/accounts").status_code == 403

    # The chunk shape is no longer a setting.
    shaped = client.put(
        "/api/v1/settings/file-index",
        json={"chunk_unit": "chars", "chunk_size": 4_000, "file_search_top_k": 8},
    )
    assert shaped.status_code == 400
    assert shaped.json()["error"] == "invalid_request"

    # Every result count is bounded by the search candidate pool.
    pool = client.app.state.settings.search_candidate_limit
    assert body["limits"] == {"top_k_min": 1, "top_k_max": pool}
    for field in defaults:
        above = client.put("/api/v1/settings/file-index", json={**defaults, field: pool + 1})
        assert above.status_code == 400, above.text
        assert above.json()["error"] == "invalid_request"
        at_pool = client.put("/api/v1/settings/file-index", json={**defaults, field: pool})
        assert at_pool.status_code == 200, at_pool.text
        assert at_pool.json()["config"][field] == pool

    reset = client.post("/api/v1/settings/file-index/reset")
    assert reset.status_code == 200
    assert reset.json()["config"] == defaults


def test_rebuild_recuts_an_old_shape_file(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    document = _document()
    file_id = _legacy_file(
        client, owner_engine, root_account.user_id, "/notes/harbour.txt", document
    )
    assert len(_chunks(owner_engine, file_id)) == 3

    status = client.get("/api/v1/file-index/status").json()
    assert status["files_total"] == 1
    assert status["files_outdated"] == 1
    assert status["active_job"] is None

    estimate = client.get("/api/v1/file-index/rebuild/estimate", params={"scope": "outdated"})
    assert estimate.status_code == 200, estimate.text
    assert estimate.json()["files"] == 1
    # Estimated from the stored chunks' characters, overlaps included.
    windows = -(-len(document) // WINDOW_STRIDE_CHARS)
    assert windows <= estimate.json()["est_chunks"] <= windows * 1.2

    started = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"})
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["status"] == "queued"
    assert job["requested_by"] == "self"
    assert job["files_total"] == 1
    assert "target_profile" not in job
    again = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"})
    assert again.status_code == 409
    assert again.json()["error"] == "file_index_rebuild_active"

    assert _drain(client) == 1
    status = client.get("/api/v1/file-index/status").json()
    assert status["files_outdated"] == 0
    assert status["active_job"] is None
    assert status["last_job"]["status"] == "completed"
    assert status["last_job"]["files_done"] == 1

    rows = _chunks(owner_engine, file_id)
    assert all(row.is_current and row.rebuild_job_id is None for row in rows)
    assert [row.content for row in rows] == [window.content for window in text_windows(document)]
    file_row = _file_row(owner_engine, file_id)
    assert file_row.chunk_profile == WINDOW_SHAPE
    assert file_row.total_chunks == len(rows)
    assert reassemble_chunks([row.content for row in rows], windowed=True) == document

    found = client.get("/api/v1/search", params={"query": "zephyrquill", "result_number": 3})
    assert found.status_code == 200
    file_hits = found.json()["file_results"]
    assert file_hits and {hit["file_id"] for hit in file_hits} == {file_id}
    assert "zephyrquill" in file_hits[0]["content"]
    read = client.get(f"/api/v1/files/{file_id}")
    assert read.status_code == 200
    assert read.json()["total_chunks"] == len(rows)


def test_staged_rows_are_invisible_and_cancel_cleans_them(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    file_id = _legacy_file(
        client,
        owner_engine,
        root_account.user_id,
        "/notes/staged.txt",
        "A plain note about apples.",
    )
    job = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).json()
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                "char_count, token_count, is_current, rebuild_job_id, created_at, updated_at) "
                "VALUES (:user_id, 'file', :file_id, 1, 'stagedonlyword', 14, 1, false, "
                ":job_id, now(), now())"
            ),
            {"user_id": root_account.user_id, "file_id": file_id, "job_id": job["id"]},
        )

    for include_history in (False, True):
        hits = client.get(
            "/api/v1/search",
            params={"query": "stagedonlyword", "include_history": include_history},
        )
        assert hits.status_code == 200
        # The staged row never surfaces, even with no similarity threshold.
        assert all("stagedonlyword" not in hit["content"] for hit in hits.json()["file_results"])
    window = client.get(f"/api/v1/files/{file_id}/chunks", params={"chunk": 1})
    if window.status_code == 200:
        assert "stagedonlyword" not in window.text

    cancelled = client.post(f"/api/v1/file-index/rebuild/{job['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert all(row.rebuild_job_id is None for row in _chunks(owner_engine, file_id))
    assert client.post(f"/api/v1/file-index/rebuild/{job['id']}/cancel").status_code == 409


def test_jobs_are_private_to_their_account(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Any,
) -> None:
    _legacy_file(
        client,
        owner_engine,
        root_account.user_id,
        "/notes/root.txt",
        "Root keeps a note about pears.",
    )
    member: UserClient = user_client_factory()
    _legacy_file(
        member.client,
        owner_engine,
        member.user_id,
        "/notes/member.txt",
        "The member keeps a note about plums.",
    )

    job = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).json()
    member_status = member.client.get("/api/v1/file-index/status").json()
    assert member_status["files_total"] == 1
    assert member_status["active_job"] is None
    stolen = member.client.post(f"/api/v1/file-index/rebuild/{job['id']}/cancel")
    assert stolen.status_code == 404
    assert stolen.json()["error"] == "file_index_rebuild_not_found"

    accounts = client.get("/api/v1/settings/file-index/accounts")
    assert accounts.status_code == 200
    by_name = {row["username"]: row for row in accounts.json()}
    assert by_name[root_account.username]["job_status"] == "queued"
    assert by_name[member.username]["files_outdated"] == 1
    assert set(by_name[member.username]) == {
        "user_id",
        "username",
        "files_total",
        "files_outdated",
        "job_status",
        "files_done",
        "job_files_total",
    }

    fan_out = client.post("/api/v1/settings/file-index/rebuild-all")
    assert fan_out.status_code == 200
    assert fan_out.json() == {"queued": 1, "already_active": 1, "up_to_date": 0}
    member_job = member.client.get("/api/v1/file-index/status").json()["active_job"]
    assert member_job["requested_by"] == "root"

    assert _drain(client) == 2
    assert member.client.get("/api/v1/file-index/status").json()["files_outdated"] == 0
    hits = member.client.get("/api/v1/search", params={"query": "plums"}).json()
    assert len(hits["file_results"]) == 1
    assert "plums" in hits["file_results"][0]["content"]
    pears = member.client.get("/api/v1/search", params={"query": "pears"}).json()
    # The member sees only their own file, never root's.
    assert all("pears" not in hit["content"] for hit in pears["file_results"])


class _AllowanceSpent:
    """A configured auxiliary model whose chat allowance is spent."""

    configured = True
    model_name = "fake-aux"

    async def complete_brief(self, system_prompt: str, user_prompt: str, *, max_tokens: int) -> Any:
        raise ChatUsageLimitExceededError()


class _Contexts:
    configured = True
    model_name = "fake-aux"

    def __init__(self) -> None:
        self.calls = 0

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        self.calls += 1
        return AiCompletion(
            text="This passage comes from the harbour notes.",
            model="fake-aux",
            usage={"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
        )


def test_spent_allowance_pauses_and_resume_finishes(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    file_id = _legacy_file(
        client, owner_engine, root_account.user_id, "/notes/pause.txt", _document(600)
    )
    before = _chunks(owner_engine, file_id)
    job = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).json()

    client.app.state.context_generator = _AllowanceSpent()
    try:
        _drain(client)
    finally:
        client.app.state.context_generator = None
    status = client.get("/api/v1/file-index/status").json()
    assert status["active_job"]["status"] == "paused"
    assert status["active_job"]["error_code"] == "chat_allowance"
    assert [row.id for row in _chunks(owner_engine, file_id)] == [row.id for row in before]

    resumed = client.post(f"/api/v1/file-index/rebuild/{job['id']}/resume")
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "queued"
    contexts = _Contexts()
    client.app.state.context_generator = contexts
    try:
        _drain(client)
    finally:
        client.app.state.context_generator = None
    status = client.get("/api/v1/file-index/status").json()
    assert status["last_job"]["status"] == "completed"
    assert status["last_job"]["contexts_generated"] == contexts.calls > 0
    with owner_engine.connect() as connection:
        missing = connection.execute(
            text(
                "SELECT count(*) FROM chunk WHERE source_kind = 'file' AND source_id = :id "
                "AND is_current AND context IS NULL"
            ),
            {"id": file_id},
        ).scalar_one()
    assert missing == 0


# --- review hardening -----------------------------------------------------------


def _stage(engine: Engine, user_id: int, file_id: int, job_id: int, index: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                "char_count, token_count, is_current, rebuild_job_id, created_at, updated_at) "
                "VALUES (:user_id, 'file', :file_id, :index, 'staged piece', 12, 2, false, "
                ":job_id, now(), now())"
            ),
            {"user_id": user_id, "file_id": file_id, "job_id": job_id, "index": index},
        )


def test_swap_refuses_an_incomplete_staged_set(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    file_id = _legacy_file(
        client, owner_engine, root_account.user_id, "/notes/guard.txt", _document()
    )
    before = [row.id for row in _chunks(owner_engine, file_id)]
    job = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).json()
    # A second worker left a partial set: indexes 1 and 1 (duplicate), no 2.
    _stage(owner_engine, root_account.user_id, file_id, job["id"], 1)
    _stage(owner_engine, root_account.user_id, file_id, job["id"], 1)

    async def swap(expected: int) -> int | None:
        async with client.app.state.db.user_session(root_account.user_id, "root") as session:
            repository = ChunkRepository(session, root_account.user_id)
            return await repository.swap_staged_file_chunks(file_id, job["id"], expected=expected)

    assert client.portal is not None
    assert client.portal.call(swap, 2) is None
    assert client.portal.call(swap, 3) is None
    current = [row.id for row in _chunks(owner_engine, file_id) if row.is_current]
    assert current == before

    # The worker discards the bad set and rebuilds the file cleanly.
    assert _drain(client) == 1
    rows = _chunks(owner_engine, file_id)
    assert all(row.is_current and row.rebuild_job_id is None for row in rows)
    assert "staged piece" not in {row.content for row in rows}
    assert _file_row(owner_engine, file_id).chunk_profile == WINDOW_SHAPE


def test_completion_drops_staged_rows_of_a_vanished_file(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    gone = _legacy_file(
        client, owner_engine, root_account.user_id, "/notes/gone.txt", _document(300)
    )
    kept = _legacy_file(
        client, owner_engine, root_account.user_id, "/notes/kept.txt", _document(300)
    )
    job = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).json()
    # A crashed run staged ``gone`` before the owner deleted it.
    _stage(owner_engine, root_account.user_id, gone, job["id"], 1)
    assert client.delete(f"/api/v1/files/{gone}").status_code == 204

    assert _drain(client) == 1
    status = client.get("/api/v1/file-index/status").json()
    assert status["last_job"]["status"] == "completed"
    with owner_engine.connect() as connection:
        staged = connection.execute(
            text("SELECT count(*) FROM chunk WHERE rebuild_job_id IS NOT NULL")
        ).scalar_one()
    assert staged == 0
    assert _file_row(owner_engine, kept).chunk_profile == WINDOW_SHAPE


def test_a_racing_second_job_is_reported_as_active(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    _legacy_file(client, owner_engine, root_account.user_id, "/notes/race.txt", _document(300))
    assert client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).status_code == 202

    async def insert_second() -> object:
        async with client.app.state.db.user_session(root_account.user_id, "root") as session:
            repository = FileIndexRepository(session, root_account.user_id)
            added = await repository.add_job(
                FileIndexRebuildJobModel(
                    status="queued",
                    scope="outdated",
                    requested_by="self",
                    cancel_requested=False,
                    cursor_file_id=0,
                    files_total=1,
                    files_done=0,
                    files_skipped=0,
                    chunks_written=0,
                    contexts_generated=0,
                    contexts_missing=0,
                    estimate={},
                    attempts=0,
                )
            )
            # The transaction is still usable after the rejected insert.
            assert await repository.get_active_job() is not None
            return added

    assert client.portal is not None
    assert client.portal.call(insert_second) is None
