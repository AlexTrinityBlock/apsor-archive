"""Memories are cut into the archive's 256/32-character windows.

- The person's, the agent's, and the story memories are cut by the one shared
  rule; an edit replaces every window of the memory in one transaction.
- Story windows stay ownerless and read-only for accounts.
- A search hit is one window that names its memory; the agent reads the whole
  memory with ``read_memory``, which never reaches another account's memory.
- The worker's window re-index re-cuts memories and files indexed before the
  windows, without model calls, and the migration drops the shape settings.
"""

import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.dependencies import (
    build_file_index_rebuild_worker,
    build_window_reindex_worker,
)
from app.shared.text.windows import WINDOW_CHARS, WINDOW_SHAPE, text_windows
from tests.conftest import UserClient, rls_connection
from tests.helpers import add_story_memories, create_memory, create_text

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/b4e8d2a6c9f3_unified_window_chunks.py"
MEMORIES = "/api/v1/memories"
CONVERSATIONS = "/api/v1/agent/conversations"
STORY_ADMIN = "/api/v1/admin/companions/story-memories"


def _long(word: str, sentences: int = 12) -> str:
    return " ".join(
        f"Sentence {number} of the {word} letter remembers the orchard gate."
        for number in range(sentences)
    )


def _memory(client: TestClient, content: str, occurred_at: str) -> int:
    created = create_memory(client, content, occurred_at)
    return int(cast(dict[str, Any], created["memory"])["memory_id"])


def _windows(engine: Engine, kind: str, memory_id: int, *, current: bool = True) -> list[Any]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT id, user_id, chunk_index, content, char_count, char_start, char_end "
                    "FROM chunk WHERE source_kind = :kind AND source_id = :id "
                    "AND is_current = :current ORDER BY chunk_index"
                ),
                {"kind": kind, "id": memory_id, "current": current},
            ).all()
        )


def _assert_windows_of(rows: list[Any], content: str) -> None:
    expected = text_windows(content)
    assert len(expected) > 1
    assert [row.content for row in rows] == [window.content for window in expected]
    assert [row.chunk_index for row in rows] == [window.index for window in expected]
    assert [(row.char_start, row.char_end) for row in rows] == [
        (window.start, window.end) for window in expected
    ]
    assert all(row.char_count <= WINDOW_CHARS for row in rows)


def _turn(client: TestClient, steps: list[Any]) -> dict[str, Any]:
    client.app.state.agent_chat_generator = FakeChatGenerator(steps)
    conversation = client.post(CONVERSATIONS, json={"title": "Windows"}).json()
    response = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": "Go."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _tool_result(turn: dict[str, Any], tool: str) -> dict[str, Any]:
    return next(
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == tool
    )


# --- the person's and the agent's memories -------------------------------------------


def test_a_memory_is_cut_into_windows_and_an_edit_replaces_them(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    content = _long("walnut")
    memory_id = _memory(client, content, "2026-02-01T09:00:00Z")
    first = _windows(owner_engine, "memory", memory_id)
    _assert_windows_of(first, content)
    assert {row.user_id for row in first} == {root_account.user_id}

    edited = _long("chestnut", 7)
    response = client.patch(f"{MEMORIES}/{memory_id}", json={"content": edited})
    assert response.status_code == 200, response.text
    _assert_windows_of(_windows(owner_engine, "memory", memory_id), edited)
    # The old windows are kept, no longer current; none of them is still live.
    retired = _windows(owner_engine, "memory", memory_id, current=False)
    assert {row.id for row in retired} == {row.id for row in first}


def test_agent_memory_windows_stay_owned_and_private(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    content = _long("lantern")
    created = client.post(MEMORIES, params={"subject": "agent"}, json={"content": content})
    assert created.status_code == 201, created.text
    memory_id = int(created.json()["memory"]["memory_id"])
    rows = _windows(owner_engine, "agent_memory", memory_id)
    _assert_windows_of(rows, content)
    assert {row.user_id for row in rows} == {root_account.user_id}

    other = user_client_factory()
    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        seen = connection.execute(
            text("SELECT count(*) FROM chunk WHERE source_id = :id"), {"id": memory_id}
        ).scalar_one()
    assert seen == 0


# --- story memories ----------------------------------------------------------------------


def test_story_windows_are_ownerless_read_only_and_replaced_on_edit(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    content = _long("vellum")
    [story_id] = add_story_memories(client, [("en", "Vellum — Letters", content)])
    rows = _windows(owner_engine, "story_memory", story_id)
    _assert_windows_of(rows, content)
    assert {row.user_id for row in rows} == {None}

    other = user_client_factory()
    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        visible = connection.execute(
            text("SELECT count(*) FROM chunk WHERE source_kind = 'story_memory'")
        ).scalar_one()
        assert visible == len(rows)
        changed = connection.execute(
            text("UPDATE chunk SET content = 'hacked' WHERE source_id = :id"), {"id": story_id}
        )
        assert changed.rowcount == 0
    with (
        pytest.raises(DBAPIError),
        rls_connection(owner_engine, user_id=other.user_id, role="user") as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                "char_count, token_count, is_current, created_at, updated_at) VALUES "
                "(NULL, 'story_memory', :id, 99, 'forged', 6, 1, true, now(), now())"
            ),
            {"id": story_id},
        )
    # An owner row can never become ownerless, nor a story row owned.
    with pytest.raises(DBAPIError), owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE chunk SET user_id = :owner WHERE id = :id"),
            {"owner": other.user_id, "id": rows[0].id},
        )

    edited = _long("parchment", 6)
    response = client.patch(f"{STORY_ADMIN}/{story_id}", json={"content": edited})
    assert response.status_code == 200, response.text
    current = _windows(owner_engine, "story_memory", story_id)
    _assert_windows_of(current, edited)
    assert {row.user_id for row in current} == {None}

    # Retire and restore revives the newest set, not the first wording.
    client.post(f"{STORY_ADMIN}/{story_id}/retire")
    assert _windows(owner_engine, "story_memory", story_id) == []
    client.post(f"{STORY_ADMIN}/{story_id}/retire")
    _assert_windows_of(_windows(owner_engine, "story_memory", story_id), edited)


# --- search hits are windows -----------------------------------------------------------


def test_search_returns_windows_that_name_their_memory(client: TestClient) -> None:
    content = " ".join(
        f"Part {number}: the quincemark ledger counts the harbour boats." for number in range(14)
    )
    memory_id = _memory(client, content, "2026-03-01T09:00:00Z")
    response = client.get("/api/v1/search", params={"query": "quincemark", "result_number": 16})
    assert response.status_code == 200, response.text
    hits = [hit for hit in response.json()["memory_results"] if hit["memory_id"] == memory_id]
    windows = text_windows(content)
    # Every window is its own hit: no per-memory collapse, no threshold.
    assert len(hits) == len(windows) > 1
    assert sorted(hit["chunk"] for hit in hits) == [window.index for window in windows]
    assert len({hit["chunk_id"] for hit in hits}) == len(hits)
    by_chunk = {window.index: window.content for window in windows}
    for hit in hits:
        assert hit["content"] == by_chunk[hit["chunk"]]
        assert hit["memory_chars"] == len(content)


def test_the_agent_sees_windows_and_reads_whole_memories(client: TestClient) -> None:
    content = " ".join(
        f"Clause {number}: the plumquartz recipe needs honey and rain." for number in range(10)
    )
    memory_id = _memory(client, content, "2026-03-02T09:00:00Z")
    agent = client.post(MEMORIES, params={"subject": "agent"}, json={"content": content}).json()
    agent_id = int(agent["memory"]["memory_id"])
    turn = _turn(
        client,
        [
            tool_call_result("search_knowledge", {"query": "plumquartz", "result_number": 16}),
            tool_call_result(
                "search_knowledge",
                {"query": "plumquartz", "scope": "self", "result_number": 16},
            ),
            tool_call_result("read_memory", {"memory_id": memory_id, "memory_range": 0}),
            text_result("Done."),
        ],
    )
    results = [entry for entry in turn["entries"] if entry["kind"] == "pi.tool-result"]
    archive, own, read = results[0]["data"], results[1]["data"], results[2]["data"]
    archive_hits = [item for item in archive["memory_results"] if item["memory_id"] == memory_id]
    assert len(archive_hits) == len(text_windows(content)) > 1
    model_text = results[0]["model"][0]["content"]
    # Each window names its memory and its place in it.
    assert model_text.count(f'kind="memory" id="{memory_id}"') == len(archive_hits)
    assert 'chunk="2"' in model_text and f'memory_chars="{len(content)}"' in model_text

    own_hits = [item for item in own["memories"] if item["id"] == agent_id]
    assert sorted(item["chunk"] for item in own_hits) == [
        window.index for window in text_windows(content)
    ]
    assert all(len(item["text"]) <= WINDOW_CHARS for item in own_hits)
    # read_memory returns the whole memory, not a window.
    assert read["target"]["content"] == content


def test_read_memory_never_reads_another_accounts_memory(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    mine = _memory(client, _long("secret"), "2026-03-03T09:00:00Z")
    agent = client.post(MEMORIES, params={"subject": "agent"}, json={"content": _long("diary")})
    agent_id = int(agent.json()["memory"]["memory_id"])
    other = user_client_factory()
    turn = _turn(
        other.client,
        [
            tool_call_result("read_memory", {"memory_id": mine, "memory_range": 0}),
            tool_call_result(
                "read_memory", {"memory_id": agent_id, "memory_range": 0, "scope": "self"}
            ),
            text_result("Done."),
        ],
    )
    results = [entry for entry in turn["entries"] if entry["kind"] == "pi.tool-result"]
    assert len(results) == 2
    for result in results:
        assert result["data"].get("status") != "ok" or "target" not in result["data"]
        rendered = " ".join(str(part.get("content", "")) for part in result["model"])
        assert "secret letter" not in rendered and "diary letter" not in rendered


# --- the automatic window re-index -------------------------------------------------------


def _make_old_shape(engine: Engine, kind: str, memory_id: int, owner: int | None) -> None:
    """Replace a memory's windows with one whole-memory chunk, the pre-window shape."""
    with engine.begin() as connection:
        content = connection.execute(
            text("SELECT content FROM memory WHERE id = :id"), {"id": memory_id}
        ).scalar_one()
        connection.execute(
            text("DELETE FROM chunk WHERE source_kind = :kind AND source_id = :id"),
            {"kind": kind, "id": memory_id},
        )
        connection.execute(
            text(
                "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                "char_count, token_count, is_current, created_at, updated_at) VALUES "
                "(:owner, :kind, :id, 1, :content, :chars, 1, true, now(), now())"
            ),
            {
                "owner": owner,
                "kind": kind,
                "id": memory_id,
                "content": content,
                "chars": len(content),
            },
        )


class _NoModel:
    """An auxiliary model the automatic re-index must never call."""

    configured = True
    model_name = "fake-aux"

    async def complete_brief(self, system_prompt: str, user_prompt: str, *, max_tokens: int) -> Any:
        raise AssertionError("the automatic re-index must not call a model")


def test_the_worker_recuts_old_shape_memories_and_files(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    content = _long("heron")
    user_memory = _memory(client, content, "2026-04-01T09:00:00Z")
    agent = client.post(MEMORIES, params={"subject": "agent"}, json={"content": content})
    agent_memory = int(agent.json()["memory"]["memory_id"])
    [story] = add_story_memories(client, [("en", "Vellum — Heron", content)])
    other = user_client_factory()
    other_memory = _memory(other.client, content, "2026-04-02T09:00:00Z")
    short = _memory(client, "A short note.", "2026-04-03T09:00:00Z")
    _make_old_shape(owner_engine, "memory", user_memory, root_account.user_id)
    _make_old_shape(owner_engine, "agent_memory", agent_memory, root_account.user_id)
    _make_old_shape(owner_engine, "story_memory", story, None)
    _make_old_shape(owner_engine, "memory", other_memory, other.user_id)
    short_before = _windows(owner_engine, "memory", short)

    # One file cut before the windows: three large chunks, each with a context.
    document = " ".join(f"Line {number} of the tide table for the pier." for number in range(200))
    file_id = int(cast(int, create_text(client, "/notes/tides.txt", document)["id"]))
    # Like the former character chunker: word boundaries, ~500 characters repeated.
    first_end = document.rindex(" ", 0, 4_000)
    second_start = document.index(" ", first_end - 500) + 1
    second_end = document.rindex(" ", 0, second_start + 4_000)
    third_start = document.index(" ", second_end - 500) + 1
    pieces = [
        document[:first_end],
        document[second_start:second_end],
        document[third_start:],
    ]
    with owner_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM chunk WHERE source_kind = 'file' AND source_id = :id"),
            {"id": file_id},
        )
        for index, piece in enumerate(pieces, start=1):
            connection.execute(
                text(
                    "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
                    "context, char_count, token_count, is_current, created_at, updated_at) "
                    "VALUES (:owner, 'file', :id, :index, :content, :context, :chars, 1, true, "
                    "now(), now())"
                ),
                {
                    "owner": root_account.user_id,
                    "id": file_id,
                    "index": index,
                    "content": piece,
                    "context": f"Old note {index}.",
                    "chars": len(piece),
                },
            )
        connection.execute(
            text("UPDATE file SET chunk_profile = 'chars:4000:500:c1' WHERE id = :id"),
            {"id": file_id},
        )

    state = client.app.state
    worker = build_window_reindex_worker(state, state.db)
    assert client.portal is not None
    batch = client.portal.call(worker.run_once)
    assert batch.memories == 4
    assert batch.files_queued == 1
    _assert_windows_of(_windows(owner_engine, "memory", user_memory), content)
    _assert_windows_of(_windows(owner_engine, "agent_memory", agent_memory), content)
    _assert_windows_of(_windows(owner_engine, "memory", other_memory), content)
    stories = _windows(owner_engine, "story_memory", story)
    _assert_windows_of(stories, content)
    assert {row.user_id for row in stories} == {None}
    assert {row.user_id for row in _windows(owner_engine, "memory", other_memory)} == {
        other.user_id
    }
    # A memory already in windows is left alone.
    assert _windows(owner_engine, "memory", short) == short_before

    status = client.get("/api/v1/file-index/status").json()
    assert status["active_job"]["requested_by"] == "system"
    state.context_generator = _NoModel()
    try:
        assert client.portal.call(build_file_index_rebuild_worker(state, state.db).drain) == 1
    finally:
        state.context_generator = None
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT content, context FROM chunk WHERE source_kind = 'file' "
                "AND source_id = :id AND is_current ORDER BY chunk_index"
            ),
            {"id": file_id},
        ).all()
        profile = connection.execute(
            text("SELECT chunk_profile FROM file WHERE id = :id"), {"id": file_id}
        ).scalar_one()
    assert profile == WINDOW_SHAPE
    assert [row.content for row in rows] == [window.content for window in text_windows(document)]
    # Every window carries the context of the old chunk it overlaps most.
    assert {row.context for row in rows} == {"Old note 1.", "Old note 2.", "Old note 3."}
    assert rows[0].context == "Old note 1." and rows[-1].context == "Old note 3."
    last_job = client.get("/api/v1/file-index/status").json()["last_job"]
    assert last_job["status"] == "completed" and last_job["requested_by"] == "system"

    # Nothing is left to do, and files are not queued again within a day.
    again = client.portal.call(worker.run_once)
    assert (again.memories, again.files_queued) == (0, 0)


def test_a_spent_embedding_allowance_keeps_the_old_chunk(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    other = user_client_factory()
    content = _long("osprey")
    memory_id = _memory(other.client, content, "2026-04-04T09:00:00Z")
    _make_old_shape(owner_engine, "memory", memory_id, other.user_id)
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE app_user SET embedding_enabled = false WHERE id = :id"),
            {"id": other.user_id},
        )
    state = client.app.state
    worker = build_window_reindex_worker(state, state.db)
    assert client.portal is not None
    assert client.portal.call(worker.run_once).memories == 0
    # Still searchable as before: the one old chunk, current and embedded.
    [old] = _windows(owner_engine, "memory", memory_id)
    assert old.content == content

    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE app_user SET embedding_enabled = true WHERE id = :id"),
            {"id": other.user_id},
        )
    assert client.portal.call(worker.run_once).memories == 1
    _assert_windows_of(_windows(owner_engine, "memory", memory_id), content)


# --- the migration --------------------------------------------------------------------------


def _load(path: str, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, BACKEND / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(connection: Any, table: str) -> set[str]:
    return set(
        connection.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = :table"),
            {"table": table},
        ).scalars()
    )


def test_migration_drops_the_shape_settings_and_downgrade_restores_them(
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    module = _load(MIGRATION, "unified_window_chunks_migration")
    assert module.down_revision == "e3a7c9b5d2f1"
    shape = {"preset", "chunk_unit", "chunk_size", "chunk_overlap"}
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            assert not shape & _columns(connection, "file_index_config")
            assert "target_profile" not in _columns(connection, "file_index_rebuild_job")
            assert "chunk_profile" not in _columns(connection, "file_ingest_job")
            connection.execute(
                text(
                    "INSERT INTO file_index_rebuild_job (user_id, status, scope, requested_by, "
                    "files_total, files_done, files_skipped, chunks_written, contexts_generated, "
                    "contexts_missing, attempts) VALUES (:user_id, 'completed', 'outdated', "
                    "'system', 1, 1, 0, 3, 3, 0, 1)"
                ),
                {"user_id": root_account.user_id},
            )
            connection.execute(
                text(
                    "INSERT INTO file_index_config (id, file_search_top_k) VALUES (1, 8) "
                    "ON CONFLICT (id) DO UPDATE SET file_search_top_k = 8"
                )
            )
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                assert shape <= _columns(connection, "file_index_config")
                config = connection.execute(
                    text(
                        "SELECT preset, chunk_unit, chunk_size, chunk_overlap, file_search_top_k "
                        "FROM file_index_config"
                    )
                ).one()
                assert tuple(config) == ("balanced", "tokens", 256, 32, 8)
                job = connection.execute(
                    text("SELECT requested_by, target_profile FROM file_index_rebuild_job")
                ).one()
                assert tuple(job) == ("root", "tokens:256:32:c1+e1")
                assert "chunk_profile" in _columns(connection, "file_ingest_job")

                module.upgrade()
                assert not shape & _columns(connection, "file_index_config")
                assert "target_profile" not in _columns(connection, "file_index_rebuild_job")
                assert "chunk_profile" not in _columns(connection, "file_ingest_job")
                connection.execute(
                    text("UPDATE file_index_rebuild_job SET requested_by = 'system'")
                )
        finally:
            transaction.rollback()
