"""Search over files shared with an account (Search page, agent, RLS, cache)."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError

from tests.conftest import UserClient, rls_connection
from tests.helpers import create_memory, create_text

SHARES = "/api/v1/shares"
SEARCH = "/api/v1/search"
MARKER = "zebrafinch"


def _share(owner: UserClient, recipient: UserClient, **item: object) -> int:
    response = owner.client.post(SHARES, json={**item, "recipient_user_id": recipient.user_id})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _search(user: UserClient, query: str = MARKER) -> dict[str, Any]:
    response = user.client.get(SEARCH, params={"query": query, "result_number": 20})
    assert response.status_code == 200, response.text
    return dict(response.json())


def _file_ids(body: dict[str, Any]) -> set[int]:
    return {int(item["file_id"]) for item in body["file_results"]}


def _registry(user: UserClient) -> Any:
    from app.module.agent.dependencies import _ToolServiceScope
    from app.module.agent.service.tool_registry import AgentToolRegistry

    class _Request:
        def __init__(self, app: Any) -> None:
            self.app = app
            self.path_params: dict[str, str] = {}

    request = _Request(user.client.app)
    return AgentToolRegistry(
        _ToolServiceScope(request, user_id=user.user_id, role="user"),  # type: ignore[arg-type]
    )


def _tool(user: UserClient, name: str, arguments: dict[str, Any]) -> Any:
    registry = _registry(user)

    async def run() -> Any:
        return await registry.execute(
            name, arguments, call_id="c", max_chars=40_000, vision_enabled=False
        )

    return user.client.portal.call(run)


def _owner_archive(alice: UserClient) -> dict[str, dict[str, Any]]:
    """A shared folder, a sibling outside it, an unshared file, and a memory."""
    return {
        "inside": create_text(
            alice.client, "/Private/Recipes/soup.md", f"{MARKER} soup with leeks"
        ),
        "deep": create_text(
            alice.client, "/Private/Recipes/winter/stew.md", f"{MARKER} winter stew"
        ),
        "sibling": create_text(
            alice.client, "/Private/Recipes-old/pie.md", f"{MARKER} old pie recipe"
        ),
        "unshared": create_text(alice.client, "/Private/diary.md", f"{MARKER} private diary"),
        "memory": create_memory(alice.client, f"{MARKER} a private memory", "2026-01-02T10:00:00Z"),
    }


def test_recipient_finds_shared_folder_files_marked_shared(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice", display_name="Alice A")
    bob = user_client_factory("bob")
    files = _owner_archive(alice)
    share_id = _share(alice, bob, folder_path="/Private/Recipes")

    body = _search(bob)
    assert _file_ids(body) == {files["inside"]["id"], files["deep"]["id"]}
    assert body["memory_results"] == []
    assert body["summary_results"] == []
    assert body["history_results"] == []
    by_id = {item["file_id"]: item for item in body["file_results"]}
    soup = by_id[files["inside"]["id"]]
    assert soup["shared"] == {
        "share_id": share_id,
        "item_kind": "folder",
        "share_name": "Recipes",
        "path": "/soup.md",
        "owner": {"user_id": alice.user_id, "username": "alice", "display_name": "Alice A"},
    }
    assert soup["raw_file_path"] == "/Recipes/soup.md"
    assert by_id[files["deep"]["id"]]["shared"]["path"] == "/winter/stew.md"
    # The owner's folders above the shared root never reach the recipient.
    assert "Private" not in str(body)
    # The recipient's own files rank in the same pool, unmarked.
    own = create_text(bob.client, "/mine.md", f"{MARKER} my own note")
    mixed = _search(bob, f"{MARKER} note")
    assert own["id"] in _file_ids(mixed)
    assert next(i for i in mixed["file_results"] if i["file_id"] == own["id"])["shared"] is None


def test_file_share_is_searchable_and_revocation_is_immediate(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    carol = user_client_factory("carol")
    shared = create_text(alice.client, "/Private/plan.md", f"{MARKER} the shared plan")
    create_text(alice.client, "/Private/other.md", f"{MARKER} another private plan")
    share_id = _share(alice, bob, file_id=shared["id"])

    first = _search(bob)
    assert _file_ids(first) == {shared["id"]}
    hit = first["file_results"][0]
    assert hit["shared"]["item_kind"] == "file"
    assert hit["shared"]["path"] == "/plan.md"
    assert hit["raw_file_path"] == "/plan.md"
    # A second, identical search is served from the cache.
    assert _search(bob)["file_results"] == first["file_results"]

    # A third account sees nothing of it.
    assert _file_ids(_search(carol)) == set()

    assert alice.client.delete(f"{SHARES}/{share_id}").status_code == 204
    # The same query right after revocation: no cached shared hit survives.
    assert _file_ids(_search(bob)) == set()


def test_owner_changes_reach_the_cached_shared_search(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    # Production runs one cache for every request; the test apps each have
    # their own, so share alice's with bob as the deployment would.
    bob.client.app.state.cache = alice.client.app.state.cache
    shared = create_text(alice.client, "/Box/a.md", f"{MARKER} box note")
    _share(alice, bob, folder_path="/Box")
    assert _file_ids(_search(bob)) == {shared["id"]}

    # Moving the file to the paper basket hides it at once.
    assert alice.client.delete(f"/api/v1/files/{shared['id']}").status_code == 204
    assert _file_ids(_search(bob)) == set()


def test_owner_search_is_unchanged_by_sharing(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    files = _owner_archive(alice)
    query = f"{MARKER} recipe"

    def search(result_number: int) -> dict[str, Any]:
        response = alice.client.get(SEARCH, params={"query": query, "result_number": result_number})
        assert response.status_code == 200, response.text
        body = dict(response.json())
        body.pop("elapsed_ms")
        body.pop("result_number")
        return body

    before = search(20)
    # Sharing out changes nothing in the owner's own search. A different
    # result_number is a different cache key, so this is a fresh search.
    _share(alice, bob, folder_path="/Private/Recipes")
    after = search(21)
    assert after == before
    assert all(item["shared"] is None for item in after["file_results"])
    assert files["memory"]["memory"]["memory_id"] in {
        item["memory_id"] for item in after["memory_results"]
    }

    # Receiving a share adds the shared file to the one file pool, marked
    # shared; every own hit is still there and memories are untouched.
    bob_file = create_text(bob.client, "/bob.md", f"{MARKER} bob's recipe")
    _share(bob, alice, file_id=bob_file["id"])
    received = search(22)
    assert {i["file_id"] for i in received["file_results"] if i["shared"]} == {bob_file["id"]}
    assert {i["file_id"] for i in received["file_results"] if not i["shared"]} == {
        i["file_id"] for i in before["file_results"]
    }
    assert received["memory_results"] == before["memory_results"]


def test_agent_search_and_read_of_a_shared_file(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice", display_name="Alice A")
    bob = user_client_factory("bob")
    files = _owner_archive(alice)
    share_id = _share(alice, bob, folder_path="/Private/Recipes")

    found = _tool(bob, "search_knowledge", {"query": MARKER, "result_number": 10})
    assert found.status == "ok", found.content
    ids = {item["file_id"] for item in found.data["file_results"]}
    assert ids == {files["inside"]["id"], files["deep"]["id"]}
    assert 'shared="read-only"' in found.content
    assert 'owner="Alice A"' in found.content
    assert "Private" not in found.content
    assert "private diary" not in found.content
    assert "private memory" not in found.content
    item = next(i for i in found.data["file_results"] if i["file_id"] == files["inside"]["id"])
    assert item["shared"]["share_id"] == share_id
    assert item["viewer_url"] == f"/library/shared/{share_id}"

    read = _tool(bob, "read_file", {"file_id": files["deep"]["id"], "chunk": 1})
    assert read.status == "ok", read.content
    assert "winter stew" in read.content
    assert 'shared="read-only"' in read.content
    assert read.data["raw_file_path"] == "/Recipes/winter/stew.md"
    assert read.data["viewer_url"] == f"/library/shared/{share_id}?path=/winter"

    # Files outside the share stay unreadable; grep reads the shared text,
    # and read_image is refused (no picture crosses accounts).
    for file_id in (files["sibling"]["id"], files["unshared"]["id"]):
        denied = _tool(bob, "read_file", {"file_id": file_id, "chunk": 1})
        assert denied.status != "ok"
        assert denied.error_code == "file_record_not_found_error", denied.error_code
    grep = _tool(bob, "read_file", {"file_id": files["deep"]["id"], "grep": "stew"})
    assert grep.status == "ok", grep.content
    assert grep.content.startswith("<file_grep ")
    assert 'shared="read-only"' in grep.content
    assert [match["chunk"] for match in grep.data["matches"]] == [1]
    assert grep.data["viewer_url"] == f"/library/shared/{share_id}?path=/winter"
    picture = _tool(bob, "read_file", {"file_id": files["deep"]["id"], "read_image": True})
    assert picture.error_code == "invalid_chunk_window_error", picture.error_code

    # After revocation the agent finds and reads nothing.
    assert alice.client.delete(f"{SHARES}/{share_id}").status_code == 204
    gone = _tool(bob, "search_knowledge", {"query": MARKER, "result_number": 10})
    assert gone.data["file_results"] == []
    unread = _tool(bob, "read_file", {"file_id": files["deep"]["id"], "chunk": 1})
    assert unread.status != "ok"


def test_search_without_shared_pool_never_sees_shares(
    user_client_factory: Callable[..., UserClient],
) -> None:
    """Every caller but Search and the agent (e.g. companions) stays own-only."""
    from app.module.knowledge.dependencies import build_search_service

    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/Box/a.md", f"{MARKER} box note")
    _share(alice, bob, file_id=shared["id"])
    database = bob.client.app.state.db

    async def run() -> tuple[list[int], str | None]:
        async with database.user_session(bob.user_id, "user") as session:
            service = build_search_service(bob.client.app.state, session, user_id=bob.user_id)
            response = await service.search(MARKER, result_number=10, include_history=False)
            scope = (
                await session.execute(text("SELECT current_setting('app.share_scope', true)"))
            ).scalar_one_or_none()
        return [item.file_id for item in response.file_results], scope

    ids, scope = bob.client.portal.call(run)
    assert ids == []
    assert not scope

    async def shared_run() -> str | None:
        async with database.user_session(bob.user_id, "user") as session:
            service = build_search_service(
                bob.client.app.state, session, user_id=bob.user_id, include_shared=True
            )
            response = await service.search(MARKER, result_number=10, include_history=False)
            assert [item.file_id for item in response.file_results] == [shared["id"]]
            # The scope was cleared again after the shared statements.
            return (
                await session.execute(text("SELECT current_setting('app.share_scope', true)"))
            ).scalar_one_or_none()

    assert not bob.client.portal.call(shared_run)


def test_chunk_share_policy_is_scoped_file_only_and_read_only(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    carol = user_client_factory("carol")
    files = _owner_archive(alice)
    _share(alice, bob, folder_path="/Private/Recipes")
    shared_ids = {files["inside"]["id"], files["deep"]["id"]}
    # Give alice summary and history chunks that copy a shared chunk exactly,
    # so only the source kind tells them apart.
    with owner_engine.begin() as connection:
        for kind in ("summary", "history"):
            connection.execute(
                text(
                    "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content,"
                    " char_count, token_count, embedding, embedding_model, is_current,"
                    " created_at, updated_at)"
                    " SELECT user_id, :kind, 999999, chunk_index, content, char_count,"
                    " token_count, embedding, embedding_model, true, now(), now()"
                    " FROM chunk WHERE source_kind = 'file' AND source_id = :file"
                ),
                {"kind": kind, "file": files["inside"]["id"]},
            )

    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        # Without the scope the policy can never match.
        unscoped = connection.execute(
            text("SELECT count(*) FROM chunk WHERE user_id = :owner"), {"owner": alice.user_id}
        ).scalar_one()
        assert unscoped == 0
        connection.execute(text("SELECT set_config('app.share_scope', 'recipient', true)"))
        rows = connection.execute(
            text("SELECT source_kind, source_id FROM chunk WHERE user_id = :owner"),
            {"owner": alice.user_id},
        ).all()
        assert rows
        assert {kind for kind, _ in rows} == {"file"}
        assert {source for _, source in rows} == shared_ids
        # The recipient scope never writes.
        updated = connection.execute(
            text("UPDATE chunk SET content = 'x' WHERE user_id = :owner"),
            {"owner": alice.user_id},
        ).rowcount
        assert updated == 0
        deleted = connection.execute(
            text("DELETE FROM chunk WHERE user_id = :owner"), {"owner": alice.user_id}
        ).rowcount
        assert deleted == 0
        with pytest.raises(ProgrammingError):
            with connection.begin_nested():
                connection.execute(
                    text(
                        "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index,"
                        " content, char_count, token_count, created_at, updated_at)"
                        " VALUES (:owner, 'file', :file, 99, 'x', 1, 1, now(), now())"
                    ),
                    {"owner": alice.user_id, "file": files["inside"]["id"]},
                )

    # A third account, even with the scope marker, sees no chunk of alice's.
    with rls_connection(owner_engine, user_id=carol.user_id, role="user") as connection:
        connection.execute(text("SELECT set_config('app.share_scope', 'recipient', true)"))
        count = connection.execute(
            text("SELECT count(*) FROM chunk WHERE user_id = :owner"), {"owner": alice.user_id}
        ).scalar_one()
        assert count == 0


def test_disabled_owner_hides_shared_hits(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/Box/a.md", f"{MARKER} box note")
    _share(alice, bob, folder_path="/Box")
    assert _file_ids(_search(bob)) == {shared["id"]}

    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE app_user SET is_active = false, disabled_at = now() WHERE id = :id"),
            {"id": alice.user_id},
        )
    # The same query, so the cached response would answer if the key allowed it.
    assert _file_ids(_search(bob)) == set()
    gone = _tool(bob, "search_knowledge", {"query": MARKER, "result_number": 10})
    assert gone.data["file_results"] == []


def test_file_moved_out_of_a_shared_folder_leaves_the_warm_cache(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    bob.client.app.state.cache = alice.client.app.state.cache
    stays = create_text(alice.client, "/Box/stays.md", f"{MARKER} stays inside")
    leaves = create_text(alice.client, "/Box/leaves.md", f"{MARKER} moves away")
    _share(alice, bob, folder_path="/Box")
    assert _file_ids(_search(bob)) == {stays["id"], leaves["id"]}
    # Warm: the second identical search is a cache hit.
    assert _file_ids(_search(bob)) == {stays["id"], leaves["id"]}

    moved = alice.client.post(
        f"/api/v1/files/{leaves['id']}/move", json={"path": "/Elsewhere/leaves.md"}
    )
    assert moved.status_code == 200, moved.text
    assert _file_ids(_search(bob)) == {stays["id"]}
    unread = _tool(bob, "read_file", {"file_id": leaves["id"], "chunk": 1})
    assert unread.error_code == "file_record_not_found_error", unread.error_code


def test_new_version_of_a_shared_file_shows_only_the_new_text(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    bob.client.app.state.cache = alice.client.app.state.cache
    original = create_text(alice.client, "/notes/plan.md", f"{MARKER} version one heron")
    _share(alice, bob, file_id=original["id"])
    first = _search(bob)
    assert _file_ids(first) == {original["id"]}
    assert "heron" in first["file_results"][0]["content"]

    updated = alice.client.put(
        f"/api/v1/files/{original['id']}/content",
        json={"content": f"{MARKER} version two osprey", "expected_version": 1},
    )
    assert updated.status_code == 200, updated.text
    new_id = int(updated.json()["id"])

    after = _search(bob)
    assert _file_ids(after) == {new_id}
    assert "osprey" in after["file_results"][0]["content"]
    assert "heron" not in str(after)
    stale = _tool(bob, "read_file", {"file_id": original["id"], "chunk": 1})
    assert stale.status != "ok"
    fresh = _tool(bob, "read_file", {"file_id": new_id, "chunk": 1})
    assert "osprey" in fresh.content
    assert "heron" not in fresh.content


def test_read_file_says_a_shared_file_is_not_shown(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/Box/a.md", f"{MARKER} box note")
    _share(alice, bob, file_id=shared["id"])
    read = _tool(bob, "read_file", {"file_id": shared["id"], "chunk": 1, "show_user_file": True})
    assert read.status == "ok", read.content
    assert '<not_shown_to_user reason="shared"/>' in read.content
    assert read.resource is None


def test_history_only_searches_never_read_shared_files(
    user_client_factory: Callable[..., UserClient],
) -> None:
    """A search that keeps no file results skips the shared recall entirely."""
    from app.module.knowledge.dependencies import build_search_service

    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/Box/a.md", f"{MARKER} box note")
    _share(alice, bob, file_id=shared["id"])
    database = bob.client.app.state.db
    calls: list[str] = []

    async def run() -> list[int]:
        async with database.user_session(bob.user_id, "user") as session:
            service = build_search_service(
                bob.client.app.state, session, user_id=bob.user_id, include_shared=True
            )
            assert service.shared is not None
            source = service.shared
            real_recall, real_fingerprint = source.recall, source.cache_fingerprint

            async def recall(*args: Any, **kwargs: Any) -> Any:
                calls.append("recall")
                return await real_recall(*args, **kwargs)

            async def fingerprint() -> str:
                calls.append("fingerprint")
                return await real_fingerprint()

            source.recall = recall  # type: ignore[method-assign]
            source.cache_fingerprint = fingerprint  # type: ignore[method-assign]
            response = await service.search(
                MARKER, result_number=10, include_history=True, file_result_number=0
            )
        return [item.file_id for item in response.file_results]

    assert bob.client.portal.call(run) == []
    assert calls == []


def test_shared_read_uses_the_same_coordinates_as_the_owner(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    body = " ".join(f"line {index:04d} of the long shared ledger." for index in range(120))
    created = create_text(alice.client, "/Box/ledger.md", f"{MARKER} {body}")
    assert int(created["total_chunks"]) >= 3
    _share(alice, bob, folder_path="/Box")

    def read(user: UserClient, arguments: dict[str, Any]) -> Any:
        return _tool(user, "read_file", {"file_id": created["id"], **arguments})

    for arguments in (
        {"offset": 0, "show_char_length": 900},
        {"offset": 900, "show_char_length": 700},
        {"chunk": 3, "show_char_length": 400},
    ):
        own, shared = read(alice, arguments), read(bob, arguments)
        assert own.status == shared.status == "ok", shared.content
        for key in (
            "total_chars",
            "offset_start",
            "offset_end",
            "next_offset",
            "truncated",
            "seam_offsets",
            "overlap_prev_chars",
            "overlap_next_chars",
            "chunk_start",
            "chunk_end",
            "chunk_span",
        ):
            assert shared.data[key] == own.data[key], key
        assert shared.data["content"] == own.data["content"]
        # Rebuilt from the index: never verbatim, so never CDATA.
        assert shared.data["verbatim"] is False
        assert 'shared="read-only"' in shared.content
        assert "<shared_note>" in shared.content
    # Continuing with next_offset walks the same text.
    first = read(bob, {"offset": 0, "show_char_length": 500})
    second = read(bob, {"offset": first.data["next_offset"], "show_char_length": 500})
    assert second.data["offset_start"] == first.data["offset_end"]

    # The same conflict codes as an own read.
    for arguments, code in (
        ({"offset": 0, "chunk": 1}, "offset_chunk_conflict"),
        ({"page": 1, "offset": 0}, "page_offset_conflict"),
        ({"page": 1, "chunk": 1}, "page_chunk_conflict"),
        ({"grep": "ledger", "show_char_length": 100}, "grep_show_char_length_conflict"),
    ):
        refused = read(bob, arguments)
        assert refused.error_code == code, (arguments, refused.error_code)
    # A text file has no pages: the same empty answer, marked shared.
    paged = read(bob, {"page": 2, "show_user_file": True})
    assert paged.status == "ok", paged.content
    assert paged.data["page_status"] == "no_pages"
    assert 'reason="no_pages"' in paged.content
    assert 'shared="read-only"' in paged.content
    assert '<not_shown_to_user reason="shared"/>' in paged.content


def test_tool_facade_reads_a_shared_file_like_the_agent(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice", display_name="Alice A")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/Box/a.md", f"{MARKER} box note")
    private = create_text(alice.client, "/Private/b.md", f"{MARKER} private note")
    share_id = _share(alice, bob, folder_path="/Box")

    response = bob.client.get("/api/v1/tools/read_file", params={"file_id": shared["id"]})
    assert response.status_code == 200, response.text
    assert 'shared="read-only"' in response.text
    assert 'owner="Alice A"' in response.text
    assert "box note" in response.text
    assert 'raw_file_path="/Box/a.md"' in response.text
    missing = bob.client.get("/api/v1/tools/read_file", params={"file_id": private["id"]})
    assert missing.status_code == 404
    assert missing.json()["error"] == "file_not_found"

    assert alice.client.delete(f"{SHARES}/{share_id}").status_code == 204
    gone = bob.client.get("/api/v1/tools/read_file", params={"file_id": shared["id"]})
    assert gone.status_code == 404


@pytest.mark.parametrize("gone", ["old_version", "basket"])
def test_shared_read_of_an_old_or_basketed_id_is_not_found(
    user_client_factory: Callable[..., UserClient], gone: str
) -> None:
    """An id the share no longer covers reads exactly like an id that never existed."""
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    created = create_text(alice.client, "/Box/a.md", f"{MARKER} first heron note")
    _share(alice, bob, folder_path="/Box")
    file_id = int(created["id"])
    assert _tool(bob, "read_file", {"file_id": file_id}).status == "ok"

    if gone == "old_version":
        updated = alice.client.put(
            f"/api/v1/files/{file_id}/content",
            json={"content": f"{MARKER} second osprey note", "expected_version": 1},
        )
        assert updated.status_code == 200, updated.text
    else:
        deleted = alice.client.post("/api/v1/files/batch-delete", json={"file_ids": [file_id]})
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_file_ids"] == [file_id]

    nonexistent = 10**9
    for arguments in ({}, {"offset": 0}, {"grep": "heron"}):
        missing = _tool(bob, "read_file", {"file_id": nonexistent, **arguments})
        read = _tool(bob, "read_file", {"file_id": file_id, **arguments})
        assert missing.status == read.status == "error"
        assert read.error_code == missing.error_code == "file_record_not_found_error"
        assert "heron" not in read.content

    for file in (nonexistent, file_id):
        response = bob.client.get("/api/v1/tools/read_file", params={"file_id": file})
        assert response.status_code == 404, response.text
        assert response.json()["error"] == "file_not_found"
        assert "heron" not in response.text


def test_shared_chunks_of_another_embedding_space_are_left_out(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    same = create_text(alice.client, "/Private/Notes/same.md", f"{MARKER} same space")
    other_model = create_text(alice.client, "/Private/Notes/model.md", f"{MARKER} old model")
    other_dim = create_text(alice.client, "/Private/Notes/dim.md", f"{MARKER} old dimension")
    _share(alice, bob, folder_path="/Private/Notes")
    with owner_engine.begin() as connection:
        # A re-embed still in progress: one file keeps another model's vectors,
        # another a vector of another dimension under the active model's name.
        connection.execute(
            text(
                "UPDATE chunk SET embedding_model = 'retired-model' "
                "WHERE source_kind = 'file' AND source_id = :id"
            ),
            {"id": other_model["id"]},
        )
        connection.execute(
            text(
                "UPDATE chunk SET embedding = '[0.6, 0.8]'::halfvec "
                "WHERE source_kind = 'file' AND source_id = :id"
            ),
            {"id": other_dim["id"]},
        )

    body = _search(bob)
    assert _file_ids(body) == {same["id"]}
