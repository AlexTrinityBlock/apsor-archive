"""Isomorphic memory: the person's, the agent's, and the story memories in one table.

- ``subject='user'`` rows are the archive; ``subject='agent'`` rows are the
  account's own agent memories; ``subject='story'`` rows are the global,
  read-only librarians' story in one locale.
- Archive reads never see agent or story rows; the agent's ``scope="self"``
  never sees the person's rows.
- Story memories are immutable for users and the agent; root edits them
  centrally and every account of that locale sees the edit at once.
- save_memory with ``subject="agent"`` needs no approval.
"""

import asyncio
import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.dependencies import build_story_memory_service
from tests.conftest import UserClient, rls_connection
from tests.helpers import add_story_memories, create_memory, use_keyword_embedder

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/c6e2a9f4b8d1_isomorphic_agent_memory.py"
# A later revision dropped ``chunk_ngram``; its downgrade recreates the table
# the isomorphic-memory downgrade expects.
DROP_NGRAM_MIGRATION = "alembic/versions/f3a8c1e6b2d9_drop_chunk_ngram.py"
LIFE_STORY_MIGRATION = "alembic/versions/a7d3e9c1f5b2_life_stories_in_memory.py"
MEMORIES = "/api/v1/memories"
CONVERSATIONS = "/api/v1/agent/conversations"
STORY_ADMIN = "/api/v1/admin/companions/story-memories"


def _load(path: str, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, BACKEND / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _turn(client: TestClient, steps: list[Any], content: str = "Go.") -> dict[str, Any]:
    client.app.state.agent_chat_generator = FakeChatGenerator(steps)
    conversation = client.post(CONVERSATIONS, json={"title": "Memory"}).json()
    response = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _tool_result(turn: dict[str, Any], tool: str) -> dict[str, Any]:
    return next(
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == tool
    )


def _agent_memories(client: TestClient) -> list[dict[str, Any]]:
    response = client.get(MEMORIES, params={"subject": "agent", "limit": 100})
    assert response.status_code == 200, response.text
    resources: list[dict[str, Any]] = response.json()["resources"]
    return resources


def _set_story_locale(engine: Engine, user_id: int, locale: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE app_user SET story_locale = :locale WHERE id = :id"),
            {"locale": locale, "id": user_id},
        )


# --- the memory API: subject both ways -------------------------------------------


def test_subjects_never_mix_in_the_memory_api_or_archive_search(client: TestClient) -> None:
    person = create_memory(client, "I planted tomatoes.", "2026-01-20T10:00:00+08:00")
    created = client.post(
        MEMORIES,
        params={"subject": "agent"},
        json={"content": "The person likes tomatoes."},
    )
    assert created.status_code == 201, created.text
    agent = created.json()["memory"]
    assert agent["subject"] == "agent" and agent["is_story"] is False
    [story_id] = add_story_memories(client, [("en", "Vellum — Tomatoes", "I grew tomatoes once.")])

    archive = client.get(MEMORIES).json()["resources"]
    assert [item["memory_id"] for item in archive] == [person["memory"]["memory_id"]]
    assert all(item["subject"] == "user" for item in archive)
    own = {item["memory_id"]: item for item in _agent_memories(client)}
    assert set(own) == {agent["memory_id"], story_id}
    assert own[story_id]["is_story"] is True and own[story_id]["subject"] == "story"

    # Reading across subjects is a plain not-found.
    assert client.get(f"{MEMORIES}/{agent['memory_id']}").status_code == 404
    assert (
        client.get(f"{MEMORIES}/{person['memory']['memory_id']}", params={"subject": "agent"})
    ).status_code == 404
    assert client.get(f"{MEMORIES}/{story_id}", params={"subject": "agent"}).status_code == 200

    found = client.get("/api/v1/search", params={"query": "tomatoes"}).json()
    ids = {item["memory_id"] for item in found["memory_results"]}
    assert ids == {person["memory"]["memory_id"]}
    # Archive counts never include the agent's pool.
    assert found["stats"]["chunks_scanned"] == 1
    stats = client.get("/api/v1/stats").json()
    assert stats["chunk_count"] == 1 and stats["memory_count"] == 1


def test_story_memories_are_read_only_for_the_user(client: TestClient) -> None:
    [story_id] = add_story_memories(client, [("en", "Vellum — Ink", "The ink lifted off.")])
    edit = client.patch(
        f"{MEMORIES}/{story_id}", params={"subject": "agent"}, json={"content": "Changed."}
    )
    assert edit.status_code == 403
    assert edit.json()["error"] == "story_memory_read_only"
    retire = client.post(f"{MEMORIES}/{story_id}/deprecate", params={"subject": "agent"})
    assert retire.status_code == 403
    assert retire.json()["error"] == "story_memory_read_only"
    supersede = client.post(
        MEMORIES,
        params={"subject": "agent"},
        json={"content": "A replacement.", "supersedes": [story_id]},
    )
    assert supersede.status_code == 403
    assert supersede.json()["error"] == "story_memory_read_only"

    # The agent's own memories stay editable by the person.
    own = client.post(MEMORIES, params={"subject": "agent"}, json={"content": "First."}).json()
    own_id = own["memory"]["memory_id"]
    updated = client.patch(
        f"{MEMORIES}/{own_id}", params={"subject": "agent"}, json={"content": "Second."}
    )
    assert updated.status_code == 200 and updated.json()["content"] == "Second."
    retired = client.post(f"{MEMORIES}/{own_id}/deprecate", params={"subject": "agent"})
    assert retired.status_code == 200 and retired.json()["status"] == "deprecated"


# --- save_memory --------------------------------------------------------------------


def test_agent_subject_saves_without_approval_and_user_subject_still_waits(
    client: TestClient,
) -> None:
    settings = client.get("/api/v1/agent/settings").json()["config"]
    assert settings["save_memory_requires_approval"] is True

    turn = _turn(
        client,
        [
            tool_call_result(
                "save_memory",
                {"content": "I like how the person names their files.", "subject": "agent"},
                call_id="call_agent_save",
            ),
            text_result("Noted for myself."),
        ],
    )
    assert turn["run"]["status"] == "completed"
    result = _tool_result(turn, "save_memory")
    assert result["data"]["status"] == "ok", result["data"]
    assert result["data"]["subject"] == "agent"
    own = [item for item in _agent_memories(client) if not item["is_story"]]
    assert [item["content"] for item in own] == ["I like how the person names their files."]
    assert own[0]["source"] == "ai"
    assert client.get(MEMORIES).json()["resources"] == []

    waiting = _turn(
        client,
        [
            tool_call_result(
                "save_memory", {"content": "The person's own fact."}, call_id="call_user_save"
            ),
            text_result("Saved."),
        ],
    )
    assert waiting["run"]["status"] == "waiting"
    assert waiting["pending_approvals"][0]["tool_name"] == "save_memory"


def test_a_cited_agent_memory_opens_through_the_agent_pool_for_its_owner_only(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    """A ``[memory:id]`` the agent cites from its own pool opens with ``subject=agent``.

    The citation does not say whose memory it is: the person's pool answers a
    plain not-found and the chat preview retries the agent's pool, which only
    the owner can read.
    """
    turn = _turn(
        client,
        [
            tool_call_result(
                "save_memory",
                {"content": "Gauges exist; levers do not.", "subject": "agent"},
                call_id="call_agent_note",
            ),
            text_result("Noted."),
        ],
    )
    saved = _tool_result(turn, "save_memory")["data"]
    assert saved["status"] == "ok" and saved["subject"] == "agent"
    memory_id = saved["memory_id"]
    [story_id] = add_story_memories(client, [("en", "Vellum — Gauge", "A gauge, no lever.")])

    assert client.get(f"{MEMORIES}/{memory_id}").status_code == 404
    read = client.get(
        f"{MEMORIES}/{memory_id}",
        params={"subject": "agent", "memory_range": 1, "trace_history": True},
    )
    assert read.status_code == 200, read.text
    target = read.json()["target"]
    assert target["memory_id"] == memory_id
    assert target["subject"] == "agent" and target["is_story"] is False
    story = client.get(f"{MEMORIES}/{story_id}", params={"subject": "agent"})
    assert story.status_code == 200 and story.json()["target"]["is_story"] is True

    other = user_client_factory()
    for params in ({}, {"subject": "agent"}):
        assert other.client.get(f"{MEMORIES}/{memory_id}", params=params).status_code == 404


def test_agent_may_change_only_its_own_memories(client: TestClient) -> None:
    [story_id] = add_story_memories(client, [("en", "Vellum — Pear", "It weighs like a pear.")])
    own = client.post(MEMORIES, params={"subject": "agent"}, json={"content": "Old note."})
    own_id = own.json()["memory"]["memory_id"]

    refused = _turn(
        client,
        [
            tool_call_result(
                "save_memory",
                {"content": "It weighs like a plum.", "supersedes": [story_id], "subject": "agent"},
            ),
            text_result("I cannot."),
        ],
    )
    error = _tool_result(refused, "save_memory")["data"]
    assert error["status"] == "error"
    assert error["error_code"] == "story_memory_read_only"
    retire_story = _turn(
        client,
        [
            tool_call_result("save_memory", {"supersedes": [story_id], "subject": "agent"}),
            text_result("I cannot."),
        ],
    )
    assert _tool_result(retire_story, "save_memory")["data"]["error_code"] == (
        "story_memory_read_only"
    )

    replaced = _turn(
        client,
        [
            tool_call_result(
                "save_memory",
                {"content": "New note.", "supersedes": [own_id], "subject": "agent"},
            ),
            text_result("Updated."),
        ],
    )
    assert _tool_result(replaced, "save_memory")["data"]["supersedes"] == [own_id]
    by_id = {item["memory_id"]: item for item in _agent_memories(client)}
    assert by_id[own_id]["status"] == "deprecated"
    assert by_id[story_id]["status"] == "active"
    assert by_id[story_id]["content"] == "It weighs like a pear."

    # The agent cannot reach the person's memories through its own subject.
    person = create_memory(client, "Mine.", "2026-01-20T10:00:00+08:00")
    blocked = _turn(
        client,
        [
            tool_call_result(
                "save_memory",
                {"supersedes": [person["memory"]["memory_id"]], "subject": "agent"},
            ),
            text_result("No."),
        ],
    )
    assert _tool_result(blocked, "save_memory")["data"]["error_code"] == "memory_not_found_error"


# --- scope "self" --------------------------------------------------------------------


def test_self_scope_reads_the_pool_and_never_the_archive(client: TestClient) -> None:
    use_keyword_embedder(client)
    create_memory(client, "The person's rain diary.", "2026-01-20T10:00:00+08:00")
    [story_id] = add_story_memories(client, [("en", "Vellum — Rain", "I love the rain.")])
    own = client.post(
        MEMORIES, params={"subject": "agent"}, json={"content": "Rain makes them sleepy."}
    ).json()["memory"]["memory_id"]

    turn = _turn(
        client,
        [
            tool_call_result("search_knowledge", {"query": "rain", "scope": "self"}),
            tool_call_result("read_memory", {"memory_id": story_id, "scope": "self"}),
            tool_call_result(
                "read_timeline", {"year": 2026, "month": 1, "day": 1, "scope": "self"}
            ),
            text_result("Done."),
        ],
    )
    search = _tool_result(turn, "search_knowledge")
    assert {item["id"] for item in search["data"]["memories"]} == {story_id, own}
    content = search["model"][0]["content"]
    assert "rain diary" not in content
    assert "[memory:" not in content
    read = _tool_result(turn, "read_memory")
    assert read["data"]["target"]["memory_id"] == story_id
    assert read["data"]["target"]["kind"] == "story"
    timeline = _tool_result(turn, "read_timeline")
    assert {item["id"] for item in timeline["data"]["memories"]} == {story_id, own}

    archive = _turn(
        client,
        [tool_call_result("search_knowledge", {"query": "rain"}), text_result("Done.")],
    )
    archive_ids = {
        item["memory_id"]
        for item in _tool_result(archive, "search_knowledge")["data"].get("memory_results", [])
    }
    assert story_id not in archive_ids and own not in archive_ids


def test_plain_conversations_get_scope_self_and_save_memory_subject(client: TestClient) -> None:
    client.patch("/api/v1/companions/preference", json={"enabled": False})
    client.app.state.agent_chat_generator = FakeChatGenerator([])
    conversation = client.post(CONVERSATIONS, json={"title": "Plain"}).json()
    detail = client.get(f"{CONVERSATIONS}/{conversation['id']}").json()
    system = next(entry for entry in detail["entries"] if entry["kind"] == "pi.system")
    tools = {tool["function"]["name"]: tool["function"] for tool in system["data"]["tools"]}
    assert "scope" in tools["search_knowledge"]["parameters"]["properties"]
    assert "subject" in tools["save_memory"]["parameters"]["properties"]
    assert (
        "written freely"
        in tools["save_memory"]["parameters"]["properties"]["subject"]["description"]
    )
    assert "no permission or approval" in tools["save_memory"]["description"]


# --- locale and isolation -----------------------------------------------------------


def test_story_rows_follow_the_story_locale_and_agent_rows_stay_private(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    english, chinese = add_story_memories(
        client,
        [
            ("en", "Vellum — Violet", "A pressed violet."),
            ("zh-TW", "Vellum — 紫羅蘭", "一朵壓花。"),
        ],
    )
    other = user_client_factory()
    _set_story_locale(owner_engine, other.user_id, "zh-TW")
    mine = client.post(MEMORIES, params={"subject": "agent"}, json={"content": "Root's own."})
    mine_id = mine.json()["memory"]["memory_id"]

    assert {item["memory_id"] for item in _agent_memories(client)} == {english, mine_id}
    assert {item["memory_id"] for item in _agent_memories(other.client)} == {chinese}
    assert other.client.get(f"{MEMORIES}/{mine_id}", params={"subject": "agent"}).status_code == 404
    assert other.client.get(f"{MEMORIES}/{english}", params={"subject": "agent"}).status_code == (
        404
    )


def test_rls_exposes_story_rows_read_only_and_never_another_accounts_rows(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    [story_id] = add_story_memories(client, [("en", "Vellum — Lamp", "The first lamp.")])
    client.post(MEMORIES, params={"subject": "agent"}, json={"content": "Root's agent row."})
    create_memory(client, "Root's own archive.", "2026-01-20T10:00:00+08:00")
    other = user_client_factory()

    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        rows = connection.execute(text("SELECT id, subject FROM memory")).all()
        assert [(row.id, row.subject) for row in rows] == [(story_id, "story")]
        kinds = connection.execute(text("SELECT DISTINCT source_kind FROM chunk")).scalars().all()
        assert kinds == ["story_memory"]
    with rls_connection(owner_engine) as connection:
        assert connection.execute(text("SELECT count(*) FROM memory")).scalar_one() == 0
    with (
        pytest.raises(DBAPIError),
        rls_connection(owner_engine, user_id=other.user_id, role="user") as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO memory (user_id, title, content, status, supersedes_ids, "
                "memory_time, source, created_at, updated_at, subject, locale) VALUES "
                "(NULL, 't', 'c', 'active', '{}', now(), 'manual', now(), now(), 'story', 'en')"
            )
        )
    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        changed = connection.execute(
            text("UPDATE memory SET content = 'hacked' WHERE id = :id"), {"id": story_id}
        )
        assert changed.rowcount == 0


# --- root's central story ------------------------------------------------------------


def test_root_edits_the_central_story_and_every_account_sees_it(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    embedder = use_keyword_embedder(client)
    created = client.post(
        STORY_ADMIN,
        json={"preset_id": "vellum", "locale": "en", "content": "The clock stopped."},
    )
    assert created.status_code == 201, created.text
    story = created.json()
    assert story["title"].startswith("Vellum — ")
    other = user_client_factory()
    assert (
        other.client.post(STORY_ADMIN, json={"preset_id": "vellum", "content": "No."}).status_code
        == 403
    )

    calls = embedder.calls
    edited = client.patch(
        f"{STORY_ADMIN}/{story['memory_id']}", json={"content": "The clock struck seed."}
    )
    assert edited.status_code == 200, edited.text
    assert embedder.calls > calls, "an edit re-embeds the story memory"
    seen = {item["memory_id"]: item for item in _agent_memories(other.client)}
    assert seen[story["memory_id"]]["content"] == "The clock struck seed."
    listed = client.get(STORY_ADMIN, params={"locale": "en", "preset": "vellum"}).json()
    assert [item["memory_id"] for item in listed] == [story["memory_id"]]

    retired = client.post(f"{STORY_ADMIN}/{story['memory_id']}/retire")
    assert retired.json()["status"] == "deprecated"
    active = [item for item in _agent_memories(other.client) if item["status"] == "active"]
    assert story["memory_id"] not in {item["memory_id"] for item in active}


def _story_chunks(engine: Engine, memory_id: int) -> list[tuple[str, bool]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT content, is_current FROM chunk WHERE source_kind = 'story_memory' "
                "AND source_id = :id ORDER BY id"
            ),
            {"id": memory_id},
        ).all()
    return [(row.content, row.is_current) for row in rows]


def test_restoring_a_retired_story_memory_indexes_only_its_current_text(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    story = client.post(
        STORY_ADMIN, json={"preset_id": "vellum", "content": "The first wording."}
    ).json()
    memory_id = story["memory_id"]
    client.patch(f"{STORY_ADMIN}/{memory_id}", json={"content": "The second wording."})
    client.post(f"{STORY_ADMIN}/{memory_id}/retire")
    assert not any(current for _content, current in _story_chunks(owner_engine, memory_id))
    client.post(f"{STORY_ADMIN}/{memory_id}/retire")
    chunks = _story_chunks(owner_engine, memory_id)
    assert [content for content, live in chunks if live] == ["The second wording."]
    # The newest chunk is revived as is: no re-index, no growing chunk set.
    assert len(chunks) == 2


def test_story_titles_are_unique_per_locale(client: TestClient, owner_engine: Engine) -> None:
    first = client.post(
        STORY_ADMIN,
        json={"preset_id": "vellum", "content": "A lamp.", "title": "Vellum — Lamp"},
    )
    assert first.status_code == 201, first.text
    taken = client.post(
        STORY_ADMIN,
        json={"preset_id": "vellum", "content": "Another lamp.", "title": "Vellum — Lamp"},
    )
    assert taken.status_code == 409 and taken.json()["error"] == "story_memory_title_taken"
    other_locale = client.post(
        STORY_ADMIN,
        json={
            "preset_id": "vellum",
            "locale": "zh-TW",
            "content": "燈。",
            "title": "Vellum — Lamp",
        },
    )
    assert other_locale.status_code == 201
    with pytest.raises(IntegrityError), owner_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO memory (user_id, title, content, status, supersedes_ids, "
                "memory_time, source, created_at, updated_at, subject, locale) VALUES "
                "(NULL, 'Vellum — Lamp', 'x', 'active', '{}', now(), 'manual', now(), "
                "now(), 'story', 'en')"
            )
        )


def test_concurrent_seeds_import_the_story_once(client: TestClient, owner_engine: Engine) -> None:
    """API and worker may start together; the seed lock makes the second a no-op."""
    stories = {
        "en": [("Vellum — One", "One."), ("Vellum — Two", "Two."), ("Vellum — One", "One more.")],
        "zh-TW": [("Vellum — 一", "一。")],
    }
    state = client.app.state

    async def seed() -> int:
        async with state.db.system_session() as session:
            return await build_story_memory_service(state, session).seed_if_empty(stories)

    async def both() -> list[int]:
        return list(await asyncio.gather(seed(), seed()))

    results = client.portal.call(both)
    assert sorted(results) == [0, 4]
    with owner_engine.connect() as connection:
        titles = connection.execute(
            text("SELECT title FROM memory WHERE subject = 'story' AND locale = 'en' ORDER BY id")
        ).scalars()
        count = connection.execute(
            text("SELECT count(*) FROM memory WHERE subject = 'story'")
        ).scalar_one()
        # A repeated title gets a suffix instead of dropping the passage.
        assert list(titles) == ["Vellum — One", "Vellum — Two", "Vellum — One (2)"]
    assert count == 4
    assert client.portal.call(seed) == 0


# --- migration ----------------------------------------------------------------------


def test_migration_imports_story_memories_and_keeps_account_edits(owner_engine: Engine) -> None:
    module = _load(MIGRATION, "isomorphic_memory_migration")
    assert module.down_revision == "b7d3f9a2c5e8"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                _load(LIFE_STORY_MIGRATION, "life_story_migration").downgrade()
                _load(DROP_NGRAM_MIGRATION, "drop_chunk_ngram_migration").downgrade()
                module.downgrade()
                user_id = connection.execute(
                    text(
                        "INSERT INTO app_user (username, display_name, password_hash, role, "
                        "is_active, must_change_password, created_at, updated_at) VALUES "
                        "('migrated', 'M', 'x', 'root', true, false, now(), now()) RETURNING id"
                    )
                ).scalar_one()
                items = []
                for position, key in enumerate(("vellum-901", "vellum-902")):
                    items.append(
                        connection.execute(
                            text(
                                "INSERT INTO companion_lore_item (preset_id, fragment_key, "
                                "weight, position) VALUES ('vellum', :key, 'everyday', :pos) "
                                "RETURNING id"
                            ),
                            {"key": key, "pos": position},
                        ).scalar_one()
                    )
                for item_id, english in zip(
                    items, ("First English.", "Second English."), strict=True
                ):
                    connection.execute(
                        text(
                            "INSERT INTO companion_lore_item_text (item_id, locale, text) "
                            "VALUES (:item, 'en', :text)"
                        ),
                        {"item": item_id, "text": english},
                    )
                connection.execute(
                    text(
                        "INSERT INTO companion_lore_item_text (item_id, locale, text) "
                        "VALUES (:item, 'zh-TW', '第一。')"
                    ),
                    {"item": items[0]},
                )
                story_id = connection.execute(
                    text(
                        "INSERT INTO companion_story (user_id, preset_id, locale, "
                        "lore_customized) VALUES (:user, 'vellum', 'zh-TW', true) RETURNING id"
                    ),
                    {"user": user_id},
                ).scalar_one()
                for position, (key, body) in enumerate(
                    (("vellum-901", "第一。"), ("vellum-902", "我改寫了第二段。"))
                ):
                    connection.execute(
                        text(
                            "INSERT INTO companion_lore_fragment (user_id, story_id, "
                            "fragment_key, text, weight, position) VALUES "
                            "(:user, :story, :key, :text, 'everyday', :pos)"
                        ),
                        {
                            "user": user_id,
                            "story": story_id,
                            "key": key,
                            "text": body,
                            "pos": position,
                        },
                    )
                # The same account also customized English (not its story
                # language): one new text and one it already wrote in zh-TW.
                en_story = connection.execute(
                    text(
                        "INSERT INTO companion_story (user_id, preset_id, locale, "
                        "lore_customized, updated_at) VALUES (:user, 'vellum', 'en', true, "
                        "now() - interval '1 day') RETURNING id"
                    ),
                    {"user": user_id},
                ).scalar_one()
                for position, (key, body) in enumerate(
                    (
                        ("vellum-901", "First English."),
                        ("vellum-902", "I rewrote the second in English."),
                        ("vellum-903", "我改寫了第二段。"),
                    )
                ):
                    connection.execute(
                        text(
                            "INSERT INTO companion_lore_fragment (user_id, story_id, "
                            "fragment_key, text, weight, position) VALUES "
                            "(:user, :story, :key, :text, 'everyday', :pos)"
                        ),
                        {
                            "user": user_id,
                            "story": en_story,
                            "key": key,
                            "text": body,
                            "pos": position,
                        },
                    )
                # Root's per-account layer: a zh-CN replacement (no copy there,
                # so it was in effect and is kept) and an English one (the
                # English copy replaced it, so it was never in effect).
                for override_locale, body in (
                    ("zh-CN", "管理員改寫的第二段。"),
                    ("en", "An override the English copy replaced."),
                ):
                    connection.execute(
                        text(
                            "INSERT INTO companion_admin_lore_override (user_id, "
                            "companion_ref, locale, fragment_key, action, text, weight) "
                            "VALUES (:user, 'preset:vellum', :locale, 'vellum-902', "
                            "'replace', :text, 'everyday')"
                        ),
                        {"user": user_id, "locale": override_locale, "text": body},
                    )
                module.upgrade()

                locale = connection.execute(
                    text("SELECT story_locale FROM app_user WHERE id = :id"), {"id": user_id}
                ).scalar_one()
                assert locale == "zh-TW"
                stories = connection.execute(
                    text(
                        "SELECT locale, content FROM memory WHERE subject = 'story' "
                        "AND content IN ('First English.', 'Second English.', '第一。')"
                    )
                ).all()
                assert sorted(stories) == sorted(
                    [
                        ("en", "First English."),
                        ("en", "Second English."),
                        ("zh-TW", "第一。"),
                        ("zh-TW", "Second English."),
                        ("zh-CN", "First English."),
                        ("zh-CN", "Second English."),
                    ]
                )
                assert (
                    connection.execute(
                        text(
                            "SELECT count(*) FROM memory "
                            "WHERE subject = 'story' AND user_id IS NOT NULL"
                        )
                    ).scalar_one()
                    == 0
                )
                own = connection.execute(
                    text(
                        "SELECT content, title FROM memory WHERE subject = 'agent' AND user_id = :u"
                    ),
                    {"u": user_id},
                ).all()
                assert sorted(row.content for row in own) == sorted(
                    ["我改寫了第二段。", "I rewrote the second in English.", "管理員改寫的第二段。"]
                )
                assert all(" — " in row.title for row in own)
                chunks = connection.execute(
                    text(
                        "SELECT source_kind, user_id IS NULL AS global FROM chunk "
                        "WHERE source_kind IN ('story_memory', 'agent_memory')"
                    )
                ).all()
                assert {(row[0], row[1]) for row in chunks} == {
                    ("story_memory", True),
                    ("agent_memory", False),
                }
                tables = set(
                    connection.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    ).scalars()
                )
                assert not tables & {
                    "companion_lore_item",
                    "companion_lore_fragment",
                    "companion_lore_told",
                    "companion_admin_lore_override",
                }
        finally:
            transaction.rollback()
