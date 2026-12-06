"""File index profile, token-sized chunking, and per-account index rebuilds."""

import re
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
    DEFAULT_PROFILE,
    LEGACY_PROFILE,
    FileIndexProfile,
    InvalidFileIndexProfileError,
    RebuildEstimateInputs,
    estimate_rebuild,
    parse_profile_key,
    preset_profile,
)
from app.module.knowledge.exception.domain_error import ChatUsageLimitExceededError
from app.module.knowledge.model.file_index_model import FileIndexRebuildJobModel
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from app.module.knowledge.repository.file_index_repository import FileIndexRepository
from app.shared.text.token_estimate import estimate_tokens
from tests.conftest import UserClient
from tests.helpers import create_text

TOKENS_KEY = "tokens:256:32:c1+e1"
LEGACY_KEY = "chars:4000:500:c1"


def _no_space(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _document(words: int = 1_400) -> str:
    sentences = [
        f"Sentence {index} remembers the harbour lighthouse and the blue kettle."
        for index in range(words // 10)
    ]
    return " ".join(sentences) + " Finally the zephyrquill marker closes the story."


# --- pure rules ---------------------------------------------------------------


def test_token_estimate_rules() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("   \n") == 0
    assert estimate_tokens("記憶檔案") == 4
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("hello, world!") == 6
    # Additive across whitespace, which the chunker's running total relies on.
    assert estimate_tokens("alpha beta") == estimate_tokens("alpha") + estimate_tokens("beta")


def test_token_chunks_respect_the_size_and_overlap() -> None:
    document = _document()
    drafts = chunk_text(document, size=256, overlap=32, unit="tokens")
    assert len(drafts) > 3
    assert all(estimate_tokens(draft.content) <= 256 for draft in drafts)
    assert [draft.index for draft in drafts] == list(range(1, len(drafts) + 1))
    # Each later chunk starts with the previous chunk's measured tail.
    for previous, current in pairwise(drafts):
        assert current.content.split("\n")[0] in previous.content


def test_long_unbroken_text_is_cut_by_tokens() -> None:
    drafts = chunk_text("記" * 1_000, size=64, overlap=8, unit="tokens")
    assert all(estimate_tokens(draft.content) <= 64 for draft in drafts)
    assert _no_space(reassemble_chunks([d.content for d in drafts], unit="tokens", overlap=8)) == (
        "記" * 1_000
    )


def test_character_chunking_is_unchanged() -> None:
    document = _document(3_000)
    drafts = chunk_text(document, size=4_000, overlap=500, unit="chars")
    assert all(draft.char_count <= 4_000 for draft in drafts)
    assert drafts[1].content.startswith(drafts[0].content[-500:].strip())


@pytest.mark.parametrize(
    ("unit", "size", "overlap"),
    [("tokens", 256, 32), ("tokens", 64, 16), ("chars", 1_000, 100), ("chars", 4_000, 500)],
)
def test_reassembly_preserves_the_text(unit: str, size: int, overlap: int) -> None:
    document = _document(2_000) + "\n\n" + "混合中文句子。" * 300
    drafts = chunk_text(document, size=size, overlap=overlap, unit=unit)  # type: ignore[arg-type]
    rebuilt = reassemble_chunks(
        [draft.content for draft in drafts],
        unit=unit,  # type: ignore[arg-type]
        overlap=overlap,
    )
    assert _no_space(rebuilt) == _no_space(document)


def test_reassembly_without_a_known_profile_joins_safely() -> None:
    rebuilt = reassemble_chunks(["first part", "second part"], unit=None, overlap=None)
    assert rebuilt == "first part\nsecond part"


def test_profile_validation_and_keys() -> None:
    assert DEFAULT_PROFILE.preset == "precise"
    assert DEFAULT_PROFILE.values() == ("tokens", 256, 32, 16)
    assert preset_profile("balanced").values() == ("tokens", 256, 32, 8)
    assert DEFAULT_PROFILE.profile_key == preset_profile("balanced").profile_key == TOKENS_KEY
    assert LEGACY_PROFILE.profile_key == LEGACY_KEY
    parsed = parse_profile_key(TOKENS_KEY)
    assert parsed is not None and (parsed.unit, parsed.size, parsed.overlap) == ("tokens", 256, 32)
    assert parse_profile_key("nonsense") is None
    assert parse_profile_key(None) is None
    for values in (
        {"chunk_unit": "tokens", "chunk_size": 32, "chunk_overlap": 0, "file_search_top_k": 8},
        {"chunk_unit": "tokens", "chunk_size": 256, "chunk_overlap": 200, "file_search_top_k": 8},
        {"chunk_unit": "chars", "chunk_size": 500, "chunk_overlap": 0, "file_search_top_k": 8},
        {"chunk_unit": "tokens", "chunk_size": 256, "chunk_overlap": 32, "file_search_top_k": 0},
    ):
        with pytest.raises(InvalidFileIndexProfileError):
            FileIndexProfile(preset="custom", **values)  # type: ignore[arg-type]
    with pytest.raises(InvalidFileIndexProfileError):
        FileIndexProfile(
            preset="precise",
            chunk_unit="tokens",
            chunk_size=512,
            chunk_overlap=32,
            file_search_top_k=30,
        )


def test_rebuild_estimate_counts() -> None:
    inputs = RebuildEstimateInputs(
        files=10,
        source_chars=230_000,
        sample_chars=2_300,
        sample_tokens=1_000,
        large_files=1,
        large_file_chars=23_000,
    )
    estimate = estimate_rebuild(
        inputs,
        DEFAULT_PROFILE,
        context_enabled=True,
        embedding_batch_size=16,
        context_concurrency=4,
    )
    # 100,000 tokens / (256 - 32) per chunk.
    assert estimate.est_chunks == 447
    assert estimate.context_calls == 447 - 45
    assert estimate.files_without_context == 1
    assert estimate.minutes_low <= estimate.minutes_high
    without = estimate_rebuild(
        inputs,
        DEFAULT_PROFILE,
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


def _put_profile(client: TestClient, preset: str, **values: Any) -> dict[str, Any]:
    body = {
        "precise": {
            "chunk_unit": "tokens",
            "chunk_size": 256,
            "chunk_overlap": 32,
            "file_search_top_k": 16,
        },
        "balanced": {
            "chunk_unit": "tokens",
            "chunk_size": 256,
            "chunk_overlap": 32,
            "file_search_top_k": 8,
        },
        "legacy": {
            "chunk_unit": "chars",
            "chunk_size": 4_000,
            "chunk_overlap": 500,
            "file_search_top_k": 8,
        },
    }.get(preset, {})
    response = client.put(
        "/api/v1/settings/file-index",
        json={"preset": preset, **body, **values},
    )
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _chunks(engine: Engine, file_id: int) -> list[Any]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT id, chunk_index, content, is_current, rebuild_job_id "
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


def test_settings_read_for_everyone_write_for_root(
    client: TestClient,
    user_client_factory: Any,
) -> None:
    member: UserClient = user_client_factory()
    read = member.client.get("/api/v1/settings/file-index")
    assert read.status_code == 200, read.text
    body = read.json()
    assert body["config"]["preset"] == "precise"
    assert body["profile_key"] == TOKENS_KEY
    assert [preset["id"] for preset in body["presets"]] == ["precise", "balanced", "legacy"]

    denied = member.client.put(
        "/api/v1/settings/file-index",
        json={
            "preset": "legacy",
            "chunk_unit": "chars",
            "chunk_size": 4_000,
            "chunk_overlap": 500,
            "file_search_top_k": 8,
        },
    )
    assert denied.status_code == 403
    assert member.client.post("/api/v1/settings/file-index/rebuild-all").status_code == 403
    assert member.client.get("/api/v1/settings/file-index/accounts").status_code == 403

    mismatched = client.put(
        "/api/v1/settings/file-index",
        json={
            "preset": "precise",
            "chunk_unit": "tokens",
            "chunk_size": 512,
            "chunk_overlap": 32,
            "file_search_top_k": 30,
        },
    )
    assert mismatched.status_code == 400
    assert mismatched.json()["error"] == "invalid_request"
    too_much_overlap = client.put(
        "/api/v1/settings/file-index",
        json={
            "preset": "custom",
            "chunk_unit": "tokens",
            "chunk_size": 128,
            "chunk_overlap": 100,
            "file_search_top_k": 10,
        },
    )
    assert too_much_overlap.status_code == 400

    # Every result count is bounded by the search candidate pool.
    pool = client.app.state.settings.search_candidate_limit
    assert body["limits"]["top_k_max"] == pool
    custom_values = {
        "preset": "custom",
        "chunk_unit": "tokens",
        "chunk_size": 256,
        "chunk_overlap": 32,
        "file_search_top_k": 16,
    }
    for field in ("file_search_top_k", "memory_search_top_k", "summary_search_top_k"):
        above = client.put("/api/v1/settings/file-index", json={**custom_values, field: pool + 1})
        assert above.status_code == 400, above.text
        assert above.json()["error"] == "invalid_request"
        at_pool = client.put("/api/v1/settings/file-index", json={**custom_values, field: pool})
        assert at_pool.status_code == 200, at_pool.text
        assert at_pool.json()["config"][field] == pool

    custom = _put_profile(
        client,
        "custom",
        chunk_unit="tokens",
        chunk_size=512,
        chunk_overlap=64,
        file_search_top_k=12,
    )
    assert custom["profile_key"] == "tokens:512:64:c1+e1"
    reset = client.post("/api/v1/settings/file-index/reset")
    assert reset.status_code == 200
    assert reset.json()["config"]["preset"] == "precise"


def test_rebuild_rechunks_an_outdated_file(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    _put_profile(client, "legacy")
    document = _document()
    created = create_text(client, "/notes/harbour.txt", document)
    file_id = int(cast(int, created["id"]))
    legacy_rows = _chunks(owner_engine, file_id)
    assert len(legacy_rows) == 3
    assert _file_row(owner_engine, file_id).chunk_profile == LEGACY_KEY

    # The legacy profile matches, so there is nothing to rebuild.
    status = client.get("/api/v1/file-index/status").json()
    assert status["files_outdated"] == 0
    up_to_date = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"})
    assert up_to_date.status_code == 409
    assert up_to_date.json()["error"] == "file_index_up_to_date"

    _put_profile(client, "precise")
    status = client.get("/api/v1/file-index/status").json()
    assert status["files_total"] == 1
    assert status["files_outdated"] == 1
    assert status["active_job"] is None

    estimate = client.get("/api/v1/file-index/rebuild/estimate", params={"scope": "outdated"})
    assert estimate.status_code == 200, estimate.text
    assert estimate.json()["files"] == 1
    assert estimate.json()["est_chunks"] > 3

    started = client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"})
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["status"] == "queued"
    assert job["files_total"] == 1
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
    assert len(rows) > 3
    assert all(estimate_tokens(row.content) <= 256 for row in rows)
    file_row = _file_row(owner_engine, file_id)
    assert file_row.chunk_profile == TOKENS_KEY
    assert file_row.total_chunks == len(rows)
    rebuilt = reassemble_chunks([row.content for row in rows], unit="tokens", overlap=32)
    assert _no_space(rebuilt) == _no_space(document)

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
    _put_profile(client, "legacy")
    created = create_text(client, "/notes/staged.txt", "A plain note about apples.")
    file_id = int(cast(int, created["id"]))
    _put_profile(client, "precise")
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
    user_client_factory: Any,
) -> None:
    _put_profile(client, "legacy")
    create_text(client, "/notes/root.txt", "Root keeps a note about pears.")
    member: UserClient = user_client_factory()
    create_text(member.client, "/notes/member.txt", "The member keeps a note about plums.")
    _put_profile(client, "precise")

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
    _put_profile(client, "legacy")
    created = create_text(client, "/notes/pause.txt", _document(600))
    file_id = int(cast(int, created["id"]))
    before = _chunks(owner_engine, file_id)
    _put_profile(client, "precise")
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


def test_reassembly_tolerates_a_larger_overlap_than_recorded() -> None:
    """Files stamped at migration time may have been built with a larger overlap."""
    document = _document(3_000)
    drafts = chunk_text(document, size=4_000, overlap=1_500, unit="chars")
    assert len(drafts) > 2
    rebuilt = reassemble_chunks([draft.content for draft in drafts], unit="chars", overlap=500)
    assert _no_space(rebuilt) == _no_space(document)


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
    _put_profile(client, "legacy")
    created = create_text(client, "/notes/guard.txt", _document())
    file_id = int(cast(int, created["id"]))
    before = [row.id for row in _chunks(owner_engine, file_id)]
    _put_profile(client, "precise")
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
    assert _file_row(owner_engine, file_id).chunk_profile == TOKENS_KEY


def test_completion_drops_staged_rows_of_a_vanished_file(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    _put_profile(client, "legacy")
    gone = int(cast(int, create_text(client, "/notes/gone.txt", _document(300))["id"]))
    kept = int(cast(int, create_text(client, "/notes/kept.txt", _document(300))["id"]))
    _put_profile(client, "precise")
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
    assert _file_row(owner_engine, kept).chunk_profile == TOKENS_KEY


def test_a_racing_second_job_is_reported_as_active(
    client: TestClient,
    root_account: UserClient,
) -> None:
    _put_profile(client, "legacy")
    create_text(client, "/notes/race.txt", _document(300))
    _put_profile(client, "precise")
    assert client.post("/api/v1/file-index/rebuild", json={"scope": "outdated"}).status_code == 202

    async def insert_second() -> object:
        async with client.app.state.db.user_session(root_account.user_id, "root") as session:
            repository = FileIndexRepository(session, root_account.user_id)
            added = await repository.add_job(
                FileIndexRebuildJobModel(
                    status="queued",
                    scope="outdated",
                    target_profile=TOKENS_KEY,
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
