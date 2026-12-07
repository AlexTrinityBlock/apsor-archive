"""Life stories as memories: the companion admin exception, the read-only rule, the migration.

A life story's text is a ``memory`` row with ``subject = 'life_story'`` owned by
its account; ``companion_generated_story`` keeps its metadata. Covers:

1. root's companion admin scope reads and edits life stories across accounts,
   and every read and edit is logged;
2. that scope sees no ``user``, ``agent`` or ``story`` memory and no chunk it
   could not see without it, not even of the same account, and cannot delete,
   insert, move, or re-subject a row;
3. without the scope root sees no other account's life story;
4. users and the agent cannot write a life story, and the agent reads one only
   while its librarian speaks;
5. the migration's upgrade, downgrade, and upgrade again, byte for byte;
6. the structural rewrite: idempotent, and look-alike free text untouched.
"""

import importlib.util
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from app.module.companion.dependencies import build_life_story_worker
from app.module.knowledge.exception.domain_error import LifeStoryReadOnlyError
from tests.conftest import UserClient, rls_connection
from tests.helpers import add_story_memories, create_memory, use_keyword_embedder
from tests.test_librarian_memory_scope import PREFERENCE, _inner, _tool

ADMIN = "/api/v1/admin/companions"
BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/a7d3e9c1f5b2_life_stories_in_memory.py"
VELLUM = "preset:vellum"


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("life_story_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _life_story(
    engine: Engine,
    user_id: int,
    *,
    body: str,
    ref: str = VELLUM,
    status: str = "published",
) -> tuple[int, int]:
    """Store a life story as the pipeline does; return ``(story_id, memory_id)``."""
    with engine.begin() as connection:
        # As the pipeline's writer: the guard refuses any other insert.
        connection.execute(text("SELECT set_config('app.life_story_writer', 'worker', true)"))
        memory_id = int(
            connection.execute(
                text(
                    "INSERT INTO memory (user_id, subject, locale, title, content, status, "
                    "supersedes_ids, memory_time, source, created_at, updated_at) VALUES "
                    "(:user_id, 'life_story', 'en', 'Through the door', :body, 'active', "
                    "'{}', now(), 'ai', now(), now()) RETURNING id"
                ),
                {"user_id": user_id, "body": body},
            ).scalar_one()
        )
        story_id = int(
            connection.execute(
                text(
                    "INSERT INTO companion_generated_story (user_id, companion_ref, locale, "
                    "fragment_key, title, memory_id, weight, themes, status, source_refs) "
                    "VALUES (:user_id, :ref, 'en', :key, 'Through the door', :memory_id, "
                    "'past', '[]'::jsonb, :status, '{}'::jsonb) RETURNING id"
                ),
                {
                    "user_id": user_id,
                    "ref": ref,
                    "key": f"g-m{memory_id}",
                    "memory_id": memory_id,
                    "status": status,
                },
            ).scalar_one()
        )
    return story_id, memory_id


def _queue_sync(engine: Engine, user_id: int, ref: str = VELLUM) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO companion_story_job (user_id, companion_ref, locale, trigger, "
                "trigger_key, status, attempts, not_before, created_at) VALUES "
                "(:user_id, :ref, 'en', 'sync', :key, 'queued', 0, now(), now())"
            ),
            {"user_id": user_id, "ref": ref, "key": f"sync:{ref}:{uuid4().hex}"},
        )


def _drain(client: TestClient) -> None:
    worker = build_life_story_worker(client.app.state)
    client.portal.call(worker.drain)


def _windows(engine: Engine, memory_id: int) -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT content FROM chunk WHERE source_kind = 'life_story' "
                "AND source_id = :id AND is_current ORDER BY chunk_index"
            ),
            {"id": memory_id},
        )
        return [str(row[0]) for row in rows]


def _memory(engine: Engine, memory_id: int) -> dict[str, Any] | None:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT user_id, subject, locale, title, content, deleted_at "
                    "FROM memory WHERE id = :id"
                ),
                {"id": memory_id},
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row is not None else None


def _access_actions(engine: Engine, target: int) -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT action FROM companion_admin_access_log WHERE target_user_id = :id "
                "ORDER BY id"
            ),
            {"id": target},
        )
        return [str(row[0]) for row in rows]


def _scope(connection: Connection) -> None:
    connection.execute(text("SELECT set_config('app.admin_scope', 'companion', true)"))


# --- 1. the admin scope reads and edits life stories, logged -----------------------


def test_admin_reads_and_edits_life_stories_across_accounts_and_logs_it(
    client: TestClient,
    owner_engine: Engine,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    del root_account
    member = user_client_factory("story.owner")
    first = "The door opened onto a kitchen I had never seen."
    story_id, memory_id = _life_story(owner_engine, member.user_id, body=first)
    _queue_sync(owner_engine, member.user_id)
    _drain(client)
    assert _windows(owner_engine, memory_id) == [first]

    listed = client.get(f"{ADMIN}/users/{member.user_id}/stories")
    assert listed.status_code == 200, listed.text
    [summary] = listed.json()
    assert summary["chars"] == len(first) and "text" not in summary

    story = f"{ADMIN}/users/{member.user_id}/stories/{story_id}"
    full = client.get(story)
    assert full.status_code == 200 and full.json()["text"] == first

    second = "The door, as root rewrote it, opened onto a garden."
    edited = client.patch(story, json={"text": second, "title": "The garden door"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["text"] == second
    row = _memory(owner_engine, memory_id)
    assert row is not None
    # Same row, same owner, same subject: only the text and title changed.
    assert (row["user_id"], row["subject"], row["locale"]) == (member.user_id, "life_story", "en")
    assert (row["title"], row["content"]) == ("The garden door", second)
    # The admin scope never touches a window; the worker re-cuts it.
    assert _windows(owner_engine, memory_id) == [first]
    _drain(client)
    assert _windows(owner_engine, memory_id) == [second]

    deleted = client.delete(story)
    assert deleted.status_code in (200, 204), deleted.text
    row = _memory(owner_engine, memory_id)
    assert row is not None and row["deleted_at"] is not None
    _drain(client)
    assert _memory(owner_engine, memory_id) is None
    assert _windows(owner_engine, memory_id) == []

    assert _access_actions(owner_engine, member.user_id) == ["view_full_text", "edit", "delete"]
    # Root never sees the sync jobs as story jobs.
    jobs = client.get(f"{ADMIN}/users/{member.user_id}/jobs")
    assert jobs.status_code == 200 and jobs.json() == []


# --- 2. and 3. what the scope exposes, and what it never does ---------------------


def test_admin_scope_exposes_life_stories_and_no_other_archive_row(
    client: TestClient,
    owner_engine: Engine,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    member = user_client_factory("scope.owner")
    create_memory(member.client, "A private memory about the garden.", "2026-01-01T00:00:00Z")
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO memory (user_id, subject, title, content, status, supersedes_ids, "
                "memory_time, source, created_at, updated_at) VALUES "
                "(:user_id, 'agent', 'Own note', 'The agent noted the lamp.', 'active', '{}', "
                "now(), 'ai', now(), now())"
            ),
            {"user_id": member.user_id},
        )
    add_story_memories(client, [("en", "Vellum — Lamp", "The first lamp of the hall.")])
    _, life_id = _life_story(owner_engine, member.user_id, body="A life story for the member.")
    _queue_sync(owner_engine, member.user_id)
    _drain(client)
    assert _windows(owner_engine, life_id)

    def seen(*, scope: bool) -> dict[str, Any]:
        with rls_connection(owner_engine, user_id=root_account.user_id, role="root") as connection:
            if scope:
                _scope(connection)
            member_rows = connection.execute(
                text("SELECT id, subject FROM memory WHERE user_id = :id ORDER BY id"),
                {"id": member.user_id},
            ).all()
            return {
                "member": [(int(row[0]), str(row[1])) for row in member_rows],
                "member_chunks": connection.execute(
                    text("SELECT count(*) FROM chunk WHERE user_id = :id"),
                    {"id": member.user_id},
                ).scalar_one(),
                "stories": connection.execute(
                    text("SELECT count(*) FROM memory WHERE subject = 'story'")
                ).scalar_one(),
                "chunks": connection.execute(text("SELECT count(*) FROM chunk")).scalar_one(),
            }

    scoped, plain = seen(scope=True), seen(scope=False)
    # With the scope: the member's life story, and none of the member's other rows.
    assert scoped["member"] == [(life_id, "life_story")]
    assert scoped["member_chunks"] == 0
    # Without it root sees no row of the member's at all.
    assert plain["member"] == [] and plain["member_chunks"] == 0
    # The scope adds no story memory and no chunk to what root already reads.
    assert scoped["stories"] == plain["stories"] > 0
    assert scoped["chunks"] == plain["chunks"]

    # Read and update only, life stories only.
    with rls_connection(owner_engine, user_id=root_account.user_id, role="root") as connection:
        _scope(connection)
        for statement in (
            "UPDATE memory SET content = 'x' WHERE user_id = :id AND subject <> 'life_story'",
            "DELETE FROM memory WHERE user_id = :id",
            "UPDATE chunk SET content = 'x' WHERE user_id = :id",
            "DELETE FROM chunk WHERE user_id = :id",
        ):
            result = connection.execute(text(statement), {"id": member.user_id})
            assert result.rowcount == 0, statement
    for statement in (
        # Never ownerless, never another subject, never another account's row.
        "UPDATE memory SET subject = 'user' WHERE id = :life",
        "UPDATE memory SET user_id = NULL WHERE id = :life",
        "UPDATE memory SET user_id = :root WHERE id = :life",
        "INSERT INTO memory (user_id, subject, locale, title, content, status, supersedes_ids, "
        "memory_time, source, created_at, updated_at) VALUES (:id, 'life_story', 'en', 't', "
        "'c', 'active', '{}', now(), 'ai', now(), now())",
    ):
        with (
            pytest.raises(Exception),  # noqa: B017 - RLS, a check, or a foreign key
            rls_connection(owner_engine, user_id=root_account.user_id, role="root") as connection,
        ):
            _scope(connection)
            connection.execute(
                text(statement),
                {"life": life_id, "id": member.user_id, "root": root_account.user_id},
            )
    row = _memory(owner_engine, life_id)
    assert row is not None and (row["user_id"], row["subject"]) == (member.user_id, "life_story")

    # Another normal account never sees the member's life story.
    other = user_client_factory("scope.other")
    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM memory WHERE subject = 'life_story'")
            ).scalar_one()
            == 0
        )


# --- 4. read-only for the person and the agent; seen only while she speaks ---------


def test_life_story_is_read_only_and_only_her_own_while_she_speaks(
    client: TestClient,
    owner_engine: Engine,
    root_account: UserClient,
) -> None:
    use_keyword_embedder(client)
    body = "Vellum walked the heron gallery at dusk and counted the lanterns."
    _, memory_id = _life_story(owner_engine, root_account.user_id, body=body)
    _queue_sync(owner_engine, root_account.user_id)
    _drain(client)

    # The person's Memory page never lists or edits it.
    for subject in ("user", "agent"):
        assert client.get(f"/api/v1/memories/{memory_id}?subject={subject}").status_code == 404
        patched = client.patch(
            f"/api/v1/memories/{memory_id}?subject={subject}", json={"content": "Changed."}
        )
        assert patched.status_code == 404

    # While Vellum speaks, it is one of her memories, read-only.
    read = _tool(client, "read_memory", {"memory_id": memory_id, "scope": "self"})
    assert read["data"]["status"] != "error", read["data"]
    assert read["data"]["kind"] == "life_story"
    found = _inner(_tool(client, "search_knowledge", {"query": "heron lanterns", "scope": "self"}))
    hits = [item for item in found if item.tag == "agent_memory"]
    assert any(
        item.get("id") == str(memory_id) and item.get("kind") == "life_story" for item in hits
    )
    for arguments in (
        {"content": "A rewrite.", "supersedes": [memory_id], "subject": "agent"},
        {"supersedes": [memory_id], "reason": "Outdated.", "subject": "agent"},
    ):
        refused = _tool(client, "save_memory", arguments)
        assert refused["data"]["error_code"] == "life_story_read_only", refused["data"]
    row = _memory(owner_engine, memory_id)
    assert row is not None and row["content"] == body and row["deleted_at"] is None

    # Another librarian does not have it.
    assert client.patch(PREFERENCE, json={"selected": "preset:atlas"}).status_code == 200
    other = _tool(client, "read_memory", {"memory_id": memory_id, "scope": "self"})
    assert other["data"]["error_code"] == "memory_not_found"


def _attempt(
    engine: Engine,
    statement: str,
    params: dict[str, Any],
    *,
    user_id: int,
    role: str,
    scope: bool = False,
    writer: bool = False,
) -> str | None:
    """Run one statement in a rolled-back app transaction; return the error, if any."""
    with rls_connection(engine, user_id=user_id, role=role) as connection:
        if scope:
            _scope(connection)
        if writer:
            connection.execute(text("SELECT set_config('app.life_story_writer', 'worker', true)"))
        try:
            result = connection.execute(text(statement), params)
        except DBAPIError as exc:
            return str(exc.orig)
        assert result.rowcount == 1, statement
        return None


def test_database_guard_pins_owner_subject_and_life_story_columns(
    owner_engine: Engine,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    bob = user_client_factory("guard.bob")
    alice = user_client_factory("guard.alice")
    root = root_account.user_id
    _, referenced = _life_story(owner_engine, bob.user_id, body="Bob's kept story.")
    story_id, orphan = _life_story(owner_engine, bob.user_id, body="Bob's removed story.")
    with owner_engine.begin() as connection:
        # The window between an admin delete and the worker's sync: no metadata row.
        connection.execute(
            text("DELETE FROM companion_generated_story WHERE id = :id"), {"id": story_id}
        )
        root_memory = int(
            connection.execute(
                text(
                    "INSERT INTO memory (user_id, subject, title, content, status, "
                    "supersedes_ids, memory_time, source, created_at, updated_at) VALUES "
                    "(:id, 'user', 't', 'c', 'active', '{}', now(), 'manual', now(), now()) "
                    "RETURNING id"
                ),
                {"id": root},
            ).scalar_one()
        )
    admin: dict[str, Any] = {"user_id": root, "role": "root", "scope": True}
    owner: dict[str, Any] = {"user_id": bob.user_id, "role": "user"}

    # 1. No session moves a memory to another owner or subject.
    for target in (orphan, referenced):
        for new_owner in (root, alice.user_id):
            error = _attempt(
                owner_engine,
                "UPDATE memory SET user_id = :owner WHERE id = :id",
                {"owner": new_owner, "id": target},
                **admin,
            )
            assert error is not None and "memory_identity_fixed" in error
    for statement, params, who in (
        ("UPDATE memory SET subject = 'user' WHERE id = :id", {"id": orphan}, owner),
        (
            "UPDATE memory SET subject = 'life_story', locale = 'en' WHERE id = :id",
            {"id": root_memory},
            admin,
        ),
    ):
        error = _attempt(owner_engine, statement, params, **who, writer=True)
        assert error is not None and "memory_identity_fixed" in error, statement
    # The migration role is no exception.
    with pytest.raises(DBAPIError, match="memory_identity_fixed"), owner_engine.begin() as raw:
        raw.execute(
            text("UPDATE memory SET user_id = :owner WHERE id = :id"),
            {"owner": root, "id": orphan},
        )

    # 2. Under the admin scope only title, content, updated_at and deleted_at change.
    for column, value in (
        ("status", "'deprecated'"),
        ("deprecated_at", "now()"),
        ("locale", "'zh-TW'"),
        ("memory_time", "'2000-01-01'"),
        ("source", "'manual'"),
    ):
        error = _attempt(
            owner_engine,
            f"UPDATE memory SET {column} = {value} WHERE id = :id",
            {"id": orphan},
            **admin,
        )
        assert error is not None and "life_story_read_only" in error, column
    edited = _attempt(
        owner_engine,
        "UPDATE memory SET title = 'Edited', content = 'Edited text.', "
        "updated_at = now(), deleted_at = now() WHERE id = :id",
        {"id": referenced},
        **admin,
    )
    assert edited is None

    # 3. Outside the admin scope and the writer, a life story is read-only, even to its owner.
    for statement in (
        "UPDATE memory SET content = 'mine' WHERE id = :id",
        "DELETE FROM memory WHERE id = :id",
    ):
        error = _attempt(owner_engine, statement, {"id": orphan}, **owner)
        assert error is not None and "life_story_read_only" in error, statement
    insert = (
        "INSERT INTO memory (user_id, subject, locale, title, content, status, supersedes_ids, "
        "memory_time, source, created_at, updated_at) VALUES (:id, 'life_story', 'en', 't', "
        "'c', 'active', '{}', now(), 'ai', now(), now())"
    )
    error = _attempt(owner_engine, insert, {"id": bob.user_id}, **owner)
    assert error is not None and "life_story_read_only" in error
    # The owner-session writer may add and remove one.
    assert _attempt(owner_engine, insert, {"id": bob.user_id}, **owner, writer=True) is None
    removed = _attempt(
        owner_engine, "DELETE FROM memory WHERE id = :id", {"id": orphan}, **owner, writer=True
    )
    assert removed is None


def test_memory_service_refuses_every_write_to_a_life_story() -> None:
    from app.module.knowledge.model.memory_model import MemoryModel
    from app.module.knowledge.service.memory_service import MemoryService

    row = MemoryModel(id=7, subject="life_story", content="x", title="t")
    with pytest.raises(LifeStoryReadOnlyError):
        MemoryService._writable(row)


# --- 5. and 6. the migration --------------------------------------------------------

_TABLES = ("agent_entry", "companion_generated_story", "memory", "chunk", "companion_story_job")


def _fingerprint(connection: Connection) -> dict[str, str]:
    prints: dict[str, str] = {}
    for table in _TABLES:
        prints[table] = str(
            connection.execute(
                text(
                    "SELECT md5(coalesce(string_agg(j, E'\\n' ORDER BY j), '')) FROM "
                    f"(SELECT to_jsonb(t)::text AS j FROM {table} t) rows"
                )
            ).scalar_one()
        )
    return prints


def _entry(
    connection: Connection,
    conversation_id: int,
    user_id: int,
    kind: str,
    *,
    model: Any = None,
    data: Any = None,
) -> int:
    return int(
        connection.execute(
            text(
                "INSERT INTO agent_entry (conversation_id, user_id, kind, model, data, "
                "created_at) VALUES (:conversation, :user_id, :kind, CAST(:model AS jsonb), "
                "CAST(:data AS jsonb), now()) RETURNING id"
            ),
            {
                "conversation": conversation_id,
                "user_id": user_id,
                "kind": kind,
                "model": None if model is None else json.dumps(model, ensure_ascii=False),
                "data": None if data is None else data,
            },
        ).scalar_one()
    )


def _old_world(connection: Connection, user_id: int) -> dict[str, Any]:
    """Seed the pre-move shape: a story with its text and refs to ``g-N``."""
    story_id = int(
        connection.execute(
            text(
                "INSERT INTO companion_generated_story (user_id, companion_ref, locale, "
                "fragment_key, title, text, weight, themes, status, source_refs) VALUES "
                "(:user_id, 'preset:vellum', 'zh-TW', 'g-pending-0', '門', :body, 'past', "
                "'[]'::jsonb, 'published', '{}'::jsonb) RETURNING id"
            ),
            {"user_id": user_id, "body": "門是在兩排書架之間出現的。\n\n我沒有聽見它。"},
        ).scalar_one()
    )
    ref = f"g-{story_id}"
    connection.execute(
        text("UPDATE companion_generated_story SET fragment_key = :ref WHERE id = :id"),
        {"ref": ref, "id": story_id},
    )
    conversation_id = int(
        connection.execute(
            text(
                "INSERT INTO agent_conversation (user_id, title, provider, model, "
                "provider_session_id, created_at, updated_at) VALUES "
                "(:user_id, 't', 'fake', 'fake', gen_random_uuid(), now(), now()) RETURNING id"
            ),
            {"user_id": user_id},
        ).scalar_one()
    )
    tool_text = (
        f'<self_memories><life_story id="{ref}" weight="past">門</life_story>'
        f'<memory kind="story" id="{ref}" weight="past">門</memory>'
        f'<agent_memory id="{ref}">not a life story tag</agent_memory>'
        f"Prose mentions {ref} and text-embedding-3-large and https://example.com/{ref}."
        '<life_story id="g-999999">unmapped</life_story></self_memories>'
    )
    # Raw JSON keeps a numeric scale (1.10) that a float round trip would lose.
    tool_data = (
        '{"tool": "search_knowledge", "price": 1.10, "life_stories": [{"id": "'
        + ref
        + '", "text": "門"}], "lore": [{"id": "'
        + ref
        + '"}, {"id": "vellum-103"}], "note": "such as '
        + ref
        + '"}'
    )
    entries = {
        "tool": _entry(
            connection,
            conversation_id,
            user_id,
            "pi.tool-result",
            model=[
                {
                    "name": "search_knowledge",
                    "role": "tool",
                    "tool_call_id": "c1",
                    "content": tool_text,
                }
            ],
            data=tool_data,
        ),
        "user": _entry(
            connection,
            conversation_id,
            user_id,
            "pi.user",
            model=[{"role": "user", "content": "Do you remember?"}],
            data=json.dumps(
                {
                    "companion_context_ids": [ref, "2795"],
                    "suffix": f'<librarian_memory id="{ref}" moment="self">門</librarian_memory>',
                }
            ),
        ),
        "system": _entry(
            connection,
            conversation_id,
            user_id,
            "pi.system",
            model=[{"role": "system", "content": f"Ids look like {ref}."}],
            data=json.dumps({"tools": f"(or the id of a life story, such as {ref})"}),
        ),
        "assistant": _entry(
            connection,
            conversation_id,
            user_id,
            "pi.assistant",
            model=[
                {
                    "role": "assistant",
                    "content": f'I quoted <life_story id="{ref}"> here.',
                    "tool_calls": [
                        {
                            "id": "c2",
                            "type": "function",
                            "function": {
                                "name": "read_memory",
                                "arguments": f'{{"memory_id":"{ref}", "scope":"self"}}',
                            },
                        },
                        {
                            "id": "c3",
                            "type": "function",
                            "function": {
                                "name": "read_memory",
                                "arguments": f'{{"memory_id":"{ref}","scope":"archive"}}',
                            },
                        },
                    ],
                }
            ],
        ),
    }
    return {"story_id": story_id, "ref": ref, "entries": entries}


def _documents(connection: Connection, entry_id: int) -> tuple[Any, Any, str]:
    row = connection.execute(
        text("SELECT model, data, coalesce(data::text, '') FROM agent_entry WHERE id = :id"),
        {"id": entry_id},
    ).one()
    return row[0], row[1], str(row[2])


def _check_moved(connection: Connection, world: dict[str, Any], user_id: int) -> int:
    ref, entries = world["ref"], world["entries"]
    memory_id = int(
        connection.execute(
            text("SELECT memory_id FROM companion_generated_story WHERE id = :id"),
            {"id": world["story_id"]},
        ).scalar_one()
    )
    memory = (
        connection.execute(
            text("SELECT user_id, subject, locale, content FROM memory WHERE id = :id"),
            {"id": memory_id},
        )
        .mappings()
        .one()
    )
    assert dict(memory) == {
        "user_id": user_id,
        "subject": "life_story",
        "locale": "zh-TW",
        "content": "門是在兩排書架之間出現的。\n\n我沒有聽見它。",
    }
    model, data, data_text = _documents(connection, entries["tool"])
    tool_text = model[0]["content"]
    assert f'<life_story id="{memory_id}" weight="past">' in tool_text
    assert f'<memory kind="story" id="{memory_id}"' in tool_text
    # Look-alikes keep their bytes: other tags, prose, URLs, unmapped refs.
    assert f'<agent_memory id="{ref}">' in tool_text
    assert f"Prose mentions {ref} and text-embedding-3-large" in tool_text
    assert f"https://example.com/{ref}." in tool_text
    assert '<life_story id="g-999999">' in tool_text
    assert data["life_stories"][0]["id"] == memory_id
    assert data["lore"] == [{"id": str(memory_id)}, {"id": "vellum-103"}]
    assert data["note"] == f"such as {ref}"
    assert '"price": 1.10' in data_text
    _, user_data, _ = _documents(connection, entries["user"])
    assert user_data["companion_context_ids"] == [str(memory_id), "2795"]
    assert f'<librarian_memory id="{memory_id}"' in user_data["suffix"]
    _, system_data, _ = _documents(connection, entries["system"])
    assert system_data == {"tools": f"(or the id of a life story, such as {ref})"}
    assistant, _, _ = _documents(connection, entries["assistant"])
    calls = assistant[0]["tool_calls"]
    # Only the id changes; the rest of the arguments string keeps its bytes.
    assert calls[0]["function"]["arguments"] == f'{{"memory_id":{memory_id}, "scope":"self"}}'
    # Scope archive: not a life story ref.
    assert calls[1]["function"]["arguments"] == f'{{"memory_id":"{ref}","scope":"archive"}}'
    assert assistant[0]["content"] == f'I quoted <life_story id="{ref}"> here.'
    system, _, _ = _documents(connection, entries["system"])
    assert system == [{"role": "system", "content": f"Ids look like {ref}."}]
    jobs = connection.execute(
        text("SELECT trigger, status FROM companion_story_job WHERE user_id = :id"),
        {"id": user_id},
    ).all()
    assert [tuple(job) for job in jobs] == [("sync", "queued")]
    return memory_id


def test_migration_moves_life_stories_rewrites_refs_and_downgrades_byte_for_byte(
    owner_engine: Engine,
    root_account: UserClient,
) -> None:
    module = _load_migration()
    assert module.down_revision == "b4e8d2a6c9f3"
    user_id = root_account.user_id
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                world = _old_world(connection, user_id)
                before = _fingerprint(connection)

                module.upgrade()
                first = _check_moved(connection, world, user_id)
                assert module.rewrite_refs(connection) == 0  # idempotent
                ledger = connection.execute(
                    text("SELECT count(*) FROM life_story_ref_rewrite")
                ).scalar_one()
                # tool model + data, user data, assistant model.
                assert ledger == 4
                mapping = connection.execute(
                    text("SELECT user_id, old_ref, memory_id FROM life_story_ref_map")
                ).all()
                assert [tuple(row) for row in mapping] == [(user_id, world["ref"], first)]

                module.downgrade()
                assert _fingerprint(connection) == before

                module.upgrade()
                second = _check_moved(connection, world, user_id)
                assert second != first  # a fresh row; the content is the same
        finally:
            transaction.rollback()


def _apply(document: Any, changes: list[tuple[list[str], Any]]) -> Any:
    for path, value in changes:
        node = document
        for key in path[:-1]:
            node = node[int(key)] if isinstance(node, list) else node[key]
        last = path[-1]
        if isinstance(node, list):
            node[int(last)] = value
        else:
            node[last] = value
    return document


def test_rewrite_plan_is_structural_and_idempotent() -> None:
    module = _load_migration()
    mapping = {"g-3": 2930}
    document = {
        "content": [
            {
                "type": "text",
                "text": '<life_story id="g-3">a</life_story><librarian_memory id="g-3" '
                'moment="self">b</librarian_memory><life_story id="g-31">c</life_story>'
                "plain g-3, `g-3`, granite-embedding-3m, https://h/g-3",
            }
        ],
        "life_stories": [{"id": "g-3"}, {"id": "g-4"}],
        "lore": [{"id": "g-3"}],
        "companion_context_ids": ["g-3", "g-4", "17"],
        "other": [{"id": "g-3"}],
        "price": Decimal("1.10"),
    }
    changes = module.plan_rewrite(document, mapping, kind="pi.tool-result")
    rewritten = _apply(json.loads(json.dumps(document, default=str)), changes)
    text_value = rewritten["content"][0]["text"]
    assert text_value.startswith('<life_story id="2930">a</life_story><librarian_memory id="2930"')
    assert '<life_story id="g-31">' in text_value  # g-31 is not g-3
    assert text_value.endswith("plain g-3, `g-3`, granite-embedding-3m, https://h/g-3")
    assert rewritten["life_stories"] == [{"id": 2930}, {"id": "g-4"}]
    assert rewritten["lore"] == [{"id": "2930"}]
    assert rewritten["companion_context_ids"] == ["2930", "g-4", "17"]
    assert rewritten["other"] == [{"id": "g-3"}]
    # A second pass finds nothing: every rule needs the g- prefix it removed.
    assert module.plan_rewrite(rewritten, mapping, kind="pi.tool-result") == []
    # Frozen system prompts and assistant prose are never rewritten.
    assert module.plan_rewrite(document, mapping, kind="pi.system") == []
    assistant = [
        {
            "content": '<life_story id="g-3">',
            "tool_calls": [{"function": {"arguments": '{"memory_id": "g-3", "scope": "self"}'}}],
        }
    ]
    assert module.plan_rewrite(assistant, mapping, kind="pi.assistant") == [
        (["0", "tool_calls", "0", "function", "arguments"], '{"memory_id": 2930, "scope": "self"}')
    ]
    broken = [{"tool_calls": [{"function": {"arguments": '{"memory_id": "g-3", '}}]}]
    assert module.plan_rewrite(broken, mapping, kind="pi.assistant") == []
