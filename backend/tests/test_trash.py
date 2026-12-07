"""The paper basket: soft-deleted files and folders, restore, and permanent deletion."""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.agent.domain.tool_args import TrashArgs
from app.module.agent.domain.tool_catalog import (
    TOOL_SPECS,
    TOOLS_VERSION,
    tool_catalog,
)
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.domain.path_domain import MAX_PATH_LENGTH
from app.module.knowledge.domain.trash_domain import (
    child_segment,
    parse_trash_ref,
    rebase,
    restore_candidates,
    restored_name,
)
from app.module.knowledge.schema.trash_schema import TrashSearchSchema
from app.module.knowledge.service import trash_service
from app.module.knowledge.service.trash_service import TrashService
from tests.conftest import UserClient, rls_connection
from tests.helpers import create_text

FILES = "/api/v1/files"
TRASH = "/api/v1/trash"
CONVERSATIONS = "/api/v1/agent/conversations"


def _delete_file(client: TestClient, file_id: int) -> int:
    """Move one file through the batch route and return its entry id."""
    response = client.post(f"{FILES}/batch-delete", json={"file_ids": [file_id]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted_file_ids"] == [file_id]
    [entry_id] = body["trash_entry_ids"]
    return int(entry_id)


def _delete_folder(client: TestClient, path: str) -> int:
    response = client.post(f"{FILES}/batch-delete", json={"folder_paths": [path]})
    assert response.status_code == 200, response.text
    [entry_id] = response.json()["trash_entry_ids"]
    return int(entry_id)


def _paths(client: TestClient, path: str = "/") -> set[str]:
    """Every folder and current file below ``path``, walked one level at a time."""
    response = client.get("/api/v1/paths", params={"path": path, "path_depth": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    found = {item["raw_file_path"] for item in body["files"]}
    for directory in body["directories"]:
        found.add(directory["path"])
        found |= _paths(client, directory["path"])
    return found


def _text(client: TestClient, path: str, body: str) -> dict[str, object]:
    """Create a text file with enough words to be indexed."""
    return create_text(client, path, f"{body}. A note kept for the paper basket checks.")


def _file_id(created: dict[str, object]) -> int:
    return int(created["id"])  # type: ignore[call-overload]


# --- pure rules ---------------------------------------------------------------------


def test_restored_names_keep_the_extension_and_count_up() -> None:
    assert restored_name("report.pdf", 1, suffix=".pdf") == "report (restored).pdf"
    assert restored_name("report.pdf", 2, suffix=".pdf") == "report (restored 2).pdf"
    assert restored_name("Photos", 1) == "Photos (restored)"
    assert restored_name(".env", 1, suffix=".env") == ".env (restored)"
    candidates = restore_candidates("/a/b.txt", suffix=".txt")
    assert [next(candidates) for _ in range(3)] == [
        "/a/b.txt",
        "/a/b (restored).txt",
        "/a/b (restored 2).txt",
    ]


def test_restored_names_are_shortened_to_fit_the_path_limit() -> None:
    parent = "/" + "p" * 900
    name = "n" * (MAX_PATH_LENGTH - len(parent) - 1 - len(".txt")) + ".txt"
    path = f"{parent}/{name}"
    assert len(path) == MAX_PATH_LENGTH
    candidates = list(restore_candidates(path, suffix=".txt"))
    assert candidates[0] == path
    assert all(len(candidate) <= MAX_PATH_LENGTH for candidate in candidates)
    assert candidates[1].endswith(" (restored).txt") and candidates[1].startswith(parent + "/n")
    assert candidates[2].endswith(" (restored 2).txt")
    # No room left for even one character of the stem: only the original path.
    # The folder leaves 14 characters: " (restored)" and ".txt" alone need 15.
    crowded = "/" + "q" * (MAX_PATH_LENGTH - 16) + "/abc.txt"
    assert list(restore_candidates(crowded, suffix=".txt")) == [crowded]


def test_basket_references_and_path_math() -> None:
    assert parse_trash_ref("F7").kind == "folder" and parse_trash_ref("F7").id == 7
    assert parse_trash_ref("123").kind == "file" and parse_trash_ref(123).id == 123
    with pytest.raises(ValueError):
        parse_trash_ref("F0")
    with pytest.raises(ValueError):
        parse_trash_ref("x9")
    assert rebase("/A/B/c.txt", "/A/B", "/A/B (restored)") == "/A/B (restored)/c.txt"
    assert child_segment("/", "/a/b") == "a"
    assert child_segment("/a", "/a") is None


# --- move, list, search ---------------------------------------------------------------


def test_delete_creates_entries_and_hides_the_file_everywhere(client: TestClient) -> None:
    created = _text(client, "/Notes/lighthouse.md", "The lighthouse keeper's teapot.")
    file_id = _file_id(created)
    assert client.get("/api/v1/search", params={"query": "lighthouse teapot"}).json()[
        "file_results"
    ]

    entry_id = _delete_file(client, file_id)

    assert "/Notes/lighthouse.md" not in _paths(client)
    search = client.get("/api/v1/search", params={"query": "lighthouse teapot"})
    assert search.status_code == 200
    assert all(int(item["file_id"]) != file_id for item in search.json()["file_results"])
    timeline = client.get(
        "/api/v1/timeline",
        params={"start": "2000-01-01T00:00:00Z", "end": "2100-01-01T00:00:00Z"},
    )
    if timeline.status_code == 200:
        assert str(file_id) not in {
            str(event.get("resource_id")) for event in timeline.json().get("events", [])
        }

    listing = client.get(TRASH, params={"location": "/Notes"})
    assert listing.status_code == 200, listing.text
    body = listing.json()
    [entry] = body["entries"]
    assert entry["id"] == entry_id and entry["kind"] == "file"
    assert entry["ref"] == str(file_id) and entry["file_id"] == file_id
    assert entry["original_path"] == "/Notes/lighthouse.md"
    assert entry["deleted_by"] == "user" and entry["conversation_id"] is None
    assert body["totals"]["entries"] == 1 and body["totals"]["files"] == 1

    root = client.get(TRASH).json()
    assert root["entries"] == []
    assert root["locations"] == [{"path": "/Notes", "name": "Notes", "entry_count": 1}]


def test_the_same_path_deleted_twice_is_two_entries(client: TestClient) -> None:
    first = _delete_file(client, _file_id(_text(client, "/a.txt", "first")))
    second = _delete_file(client, _file_id(_text(client, "/a.txt", "second")))
    assert first != second
    body = client.get(TRASH, params={"view": "recent"}).json()
    assert [entry["id"] for entry in body["entries"]] == [second, first]
    assert {entry["original_path"] for entry in body["entries"]} == {"/a.txt"}


def test_a_deleted_folder_is_one_browsable_entry(client: TestClient) -> None:
    _text(client, "/Photos/Beach/a.txt", "a")
    _text(client, "/Photos/Beach/raw/b.txt", "b")
    created = client.post("/api/v1/folders", json={"path": "/Photos/Beach/empty"})
    assert created.status_code == 201
    entry_id = _delete_folder(client, "/Photos/Beach")
    assert not {p for p in _paths(client) if p.startswith("/Photos/Beach")}

    listing = client.get(TRASH, params={"location": "/Photos"}).json()
    [entry] = listing["entries"]
    assert entry["kind"] == "folder" and entry["ref"] == f"F{entry_id}"
    assert entry["file_count"] == 2 and entry["folder_count"] == 2

    detail = client.get(f"{TRASH}/entries/{entry_id}").json()
    assert [folder["name"] for folder in detail["folders"]] == ["empty", "raw"]
    assert [file["name"] for file in detail["files"]] == ["a.txt"]
    inner = client.get(f"{TRASH}/entries/{entry_id}", params={"path": "/raw"}).json()
    assert [file["path"] for file in inner["files"]] == ["/raw/b.txt"]
    missing = client.get(f"{TRASH}/entries/{entry_id}", params={"path": "/nope"})
    assert missing.status_code == 404


def test_folder_delete_treats_like_wildcards_literally(client: TestClient) -> None:
    _text(client, "/my_docs/a.txt", "a")
    _text(client, "/my-docs/sub/b.txt", "b")
    _text(client, "/100%/c.txt", "c")
    _text(client, "/1000/sub/d.txt", "d")

    first = _delete_folder(client, "/my_docs")
    second = _delete_folder(client, "/100%")

    paths = _paths(client)
    assert {"/my-docs", "/my-docs/sub", "/my-docs/sub/b.txt"} <= paths
    assert {"/1000", "/1000/sub", "/1000/sub/d.txt"} <= paths
    assert not {p for p in paths if p.startswith(("/my_docs", "/100%"))}
    for entry_id in (first, second):
        entry = client.get(f"{TRASH}/entries/{entry_id}").json()["entry"]
        assert entry["file_count"] == 1 and entry["folder_count"] == 0


def test_search_matches_names_only_case_insensitively(client: TestClient) -> None:
    _text(client, "/Trip/Invoice-March.txt", "nothing about the name")
    _text(client, "/Trip/notes/plan.txt", "invoice inside the content only")
    _text(client, "/Loose INVOICE.md", "x")
    _delete_folder(client, "/Trip")
    _delete_file(client, _file_id(_text(client, "/Other/100%_done.txt", "y")))
    loose = client.get("/api/v1/paths", params={"path": "/"}).json()
    loose_id = next(
        item["file_id"] for item in loose["files"] if item["raw_file_path"] == "/Loose INVOICE.md"
    )
    _delete_file(client, int(loose_id))

    body = client.get(f"{TRASH}/search", params={"q": "invoice"}).json()
    names = sorted((hit["kind"], hit["name"]) for hit in body["hits"])
    assert names == [("entry", "Loose INVOICE.md"), ("file", "Invoice-March.txt")]
    folder = client.get(f"{TRASH}/search", params={"q": "NOTES"}).json()
    assert [(hit["kind"], hit["original_path"]) for hit in folder["hits"]] == [
        ("folder", "/Trip/notes")
    ]
    # LIKE wildcards match literally.
    literal = client.get(f"{TRASH}/search", params={"q": "%_"}).json()
    assert [hit["name"] for hit in literal["hits"]] == ["100%_done.txt"]
    scoped = client.get(f"{TRASH}/search", params={"q": "invoice", "path": "/Trip"}).json()
    assert [hit["name"] for hit in scoped["hits"]] == ["Invoice-March.txt"]
    # A subfolder match obeys the path filter too.
    inside = client.get(f"{TRASH}/search", params={"q": "notes", "path": "/Trip"}).json()
    assert [hit["original_path"] for hit in inside["hits"]] == ["/Trip/notes"]
    outside = client.get(f"{TRASH}/search", params={"q": "notes", "path": "/Other"}).json()
    assert outside["hits"] == [] and outside["truncated"] is False


def test_subfolder_search_filters_before_the_limit_and_reports_truncation(
    client: TestClient,
) -> None:
    for index in range(101):
        assert (
            client.post("/api/v1/folders", json={"path": f"/Many/dir-{index}"}).status_code == 201
        )
    client.post("/api/v1/folders", json={"path": "/Few/dir-only"})
    _delete_folder(client, "/Many")
    _delete_folder(client, "/Few")

    everything = client.get(f"{TRASH}/search", params={"q": "dir"}).json()
    assert len(everything["hits"]) == 100 and everything["truncated"] is True
    # The newer entry's 101 rows no longer crowd out the older one's match.
    few = client.get(f"{TRASH}/search", params={"q": "dir", "path": "/Few"}).json()
    assert [hit["original_path"] for hit in few["hits"]] == ["/Few/dir-only"]
    assert few["truncated"] is False


# --- restore -----------------------------------------------------------------------


def test_restore_brings_a_file_back_into_search(client: TestClient) -> None:
    file_id = _file_id(_text(client, "/Deep/Er/kettle.md", "A copper kettle whistles."))
    entry_id = _delete_file(client, file_id)
    # Its folders are still there for a file delete; remove them to check recreation.
    _delete_folder(client, "/Deep")

    restored = client.post(f"{TRASH}/entries/{entry_id}/restore")
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["restored_path"] == "/Deep/Er/kettle.md" and body["renamed"] is False
    assert body["folders_recreated"] is True and body["file_id"] == file_id
    assert "/Deep/Er/kettle.md" in _paths(client)
    current = client.get(f"{FILES}/{file_id}").json()
    assert current["deleted_at"] is None
    found = client.get("/api/v1/search", params={"query": "copper kettle"}).json()
    assert any(int(item["file_id"]) == file_id for item in found["file_results"])
    assert client.get(f"{TRASH}/entries/{entry_id}").status_code == 404


def test_restore_into_a_taken_path_uses_a_restored_name(client: TestClient) -> None:
    old_id = _file_id(_text(client, "/a.txt", "old"))
    first = _delete_file(client, old_id)
    _text(client, "/a.txt", "new")
    body = client.post(f"{TRASH}/entries/{first}/restore").json()
    assert body["restored_path"] == "/a (restored).txt" and body["renamed"] is True
    again = _delete_file(client, _file_id(_text(client, "/b.txt", "b1")))
    _text(client, "/b.txt", "b2")
    _text(client, "/b (restored).txt", "b3")
    second = client.post(f"{TRASH}/entries/{again}/restore").json()
    assert second["restored_path"] == "/b (restored 2).txt"
    assert {"/a.txt", "/a (restored).txt", "/b (restored 2).txt"} <= _paths(client)


def test_folder_restore_merges_into_an_existing_folder(client: TestClient) -> None:
    _text(client, "/Box/one.txt", "1")
    _text(client, "/Box/sub/two.txt", "2")
    client.post("/api/v1/folders", json={"path": "/Box/empty"})
    entry_id = _delete_folder(client, "/Box")
    _text(client, "/Box/one.txt", "a new one")
    _text(client, "/Box/three.txt", "3")

    body = client.post(f"{TRASH}/entries/{entry_id}/restore").json()
    assert body["kind"] == "folder" and body["restored_path"] == "/Box"
    assert body["restored_files"] == 2 and body["renamed_files"] == 1
    assert body["renamed"] is True
    paths = _paths(client)
    assert {
        "/Box/one.txt",
        "/Box/one (restored).txt",
        "/Box/three.txt",
        "/Box/sub/two.txt",
        "/Box/empty",
    } <= paths
    assert not {p for p in paths if p.startswith("/Box (restored)")}


def test_folder_restore_renames_only_when_a_file_holds_its_path(client: TestClient) -> None:
    _text(client, "/Crate/one.txt", "1")
    entry_id = _delete_folder(client, "/Crate")
    _text(client, "/Crate", "a file named like the folder")

    body = client.post(f"{TRASH}/entries/{entry_id}/restore").json()
    assert body["restored_path"] == "/Crate (restored)" and body["renamed"] is True
    assert "/Crate (restored)/one.txt" in _paths(client)


def test_a_long_restored_name_is_shortened_to_fit(client: TestClient) -> None:
    parent = "/" + "L" * 900
    name = "n" * (MAX_PATH_LENGTH - len(parent) - 1 - len(".txt")) + ".txt"
    path = f"{parent}/{name}"
    entry_id = _delete_file(client, _file_id(_text(client, path, "long")))
    _text(client, path, "the path is taken again")

    response = client.post(f"{TRASH}/entries/{entry_id}/restore")
    assert response.status_code == 200, response.text
    restored = response.json()["restored_path"]
    assert len(restored) <= MAX_PATH_LENGTH and restored.endswith(" (restored).txt")
    assert restored in _paths(client, parent)


def test_a_path_taken_concurrently_moves_on_to_the_next_name(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry_id = _delete_file(client, _file_id(_text(client, "/race.txt", "first")))
    _text(client, "/race.txt", "second")

    async def never_occupied(self: TrashService, path: str) -> bool:
        return False

    # The pre-check misses the taken path, as if an upload committed after it.
    monkeypatch.setattr(TrashService, "_is_occupied", never_occupied)
    response = client.post(f"{TRASH}/entries/{entry_id}/restore")
    assert response.status_code == 200, response.text
    assert response.json()["restored_path"] == "/race (restored).txt"
    assert {"/race.txt", "/race (restored).txt"} <= _paths(client)


def test_a_deleted_folder_level_reports_more_files_than_listed(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _text(client, "/Heap/a.txt", "a")
    _text(client, "/Heap/b.txt", "b")
    entry_id = _delete_folder(client, "/Heap")
    monkeypatch.setattr(trash_service, "INSIDE_FILE_LIMIT", 1)
    detail = client.get(f"{TRASH}/entries/{entry_id}").json()
    assert len(detail["files"]) == 1 and detail["files_truncated"] is True


def test_one_file_comes_back_out_of_a_deleted_folder(client: TestClient) -> None:
    keep = _file_id(_text(client, "/Album/keep.txt", "keep"))
    _text(client, "/Album/other.txt", "other")
    entry_id = _delete_folder(client, "/Album")

    body = client.post(f"{TRASH}/files/{keep}/restore").json()
    assert body["restored_path"] == "/Album/keep.txt" and body["folders_recreated"] is True
    assert body["entry_removed"] is False
    entry = client.get(f"{TRASH}/entries/{entry_id}").json()
    assert entry["entry"]["file_count"] == 1
    assert [file["name"] for file in entry["files"]] == ["other.txt"]
    # A file that is back cannot be restored again.
    assert client.post(f"{TRASH}/files/{keep}/restore").status_code == 404

    other = entry["files"][0]["file_id"]
    last = client.post(f"{TRASH}/files/{other}/restore").json()
    assert last["entry_removed"] is True
    assert client.get(f"{TRASH}/entries/{entry_id}").status_code == 404


def test_one_file_then_the_rest_of_the_folder_land_together(client: TestClient) -> None:
    keep = _file_id(_text(client, "/Album/keep.txt", "keep"))
    _text(client, "/Album/other.txt", "other")
    _text(client, "/Album/deep/third.txt", "third")
    entry_id = _delete_folder(client, "/Album")

    assert client.post(f"{TRASH}/files/{keep}/restore").status_code == 200
    rest = client.post(f"{TRASH}/entries/{entry_id}/restore").json()
    assert rest["restored_path"] == "/Album" and rest["renamed"] is False
    assert rest["renamed_files"] == 0 and rest["restored_files"] == 2
    assert {"/Album/keep.txt", "/Album/other.txt", "/Album/deep/third.txt"} <= _paths(client)


# --- permanent deletion ------------------------------------------------------------------


def _storage_keys(engine: Engine, file_ids: list[int]) -> set[str]:
    with engine.begin() as connection:
        rows = connection.execute(
            text("SELECT storage_key FROM file WHERE id = ANY(:ids)"),
            {"ids": file_ids},
        ).scalars()
        return {str(value) for value in rows if value}


def test_delete_forever_removes_every_version_and_its_bytes(
    client: TestClient,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _file_id(_text(client, "/v.md", "# version one"))
    update = client.put(
        f"{FILES}/{first}/content",
        json={"content": "# version two", "expected_version": 1},
    )
    assert update.status_code == 200, update.text
    second = int(update.json()["id"])
    keys = _storage_keys(owner_engine, [first, second])
    assert len(keys) == 2

    deleted: list[str] = []
    storage = client.app.state.storage
    original_delete = storage.delete

    async def recording_delete(key: str, *, backend: str | None = None) -> None:
        deleted.append(key)
        await original_delete(key, backend=backend)

    monkeypatch.setattr(storage, "delete", recording_delete)
    entry_id = _delete_file(client, second)
    response = client.delete(f"{TRASH}/entries/{entry_id}")
    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_entries": 1, "deleted_files": 2, "remaining_entries": 0}
    assert set(deleted) == keys

    with owner_engine.begin() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM file WHERE id IN (:a, :b)"),
                {"a": first, "b": second},
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM chunk WHERE source_kind = 'file' "
                    "AND source_id IN (:a, :b)"
                ),
                {"a": first, "b": second},
            ).scalar_one()
            == 0
        )
    assert client.get(f"{FILES}/{first}").status_code == 404
    assert client.get(f"{TRASH}/entries/{entry_id}").status_code == 404


def test_delete_forever_keeps_history_a_live_file_still_needs(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    first = _file_id(_text(client, "/h.md", "# history one"))
    update = client.put(
        f"{FILES}/{first}/content",
        json={"content": "# history two", "expected_version": 1},
    )
    assert update.status_code == 200, update.text
    second = int(update.json()["id"])
    live = _file_id(_text(client, "/branch.md", "# a live branch"))
    with owner_engine.begin() as connection:
        # A live file whose history runs through the first version.
        connection.execute(
            text("UPDATE file SET supersedes_file_id = :first WHERE id = :live"),
            {"first": first, "live": live},
        )

    entry_id = _delete_file(client, second)
    response = client.delete(f"{TRASH}/entries/{entry_id}")
    assert response.status_code == 200, response.text
    assert response.json()["deleted_files"] == 1
    with owner_engine.begin() as connection:
        remaining = set(
            connection.execute(
                text("SELECT id FROM file WHERE id = ANY(:ids)"),
                {"ids": [first, second, live]},
            ).scalars()
        )
    assert remaining == {first, live}


def test_a_failed_byte_delete_is_quiet(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry_id = _delete_file(client, _file_id(_text(client, "/x.txt", "x")))

    async def failing_delete(key: str, *, backend: str | None = None) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(client.app.state.storage, "delete", failing_delete)
    response = client.delete(f"{TRASH}/entries/{entry_id}")
    assert response.status_code == 200, response.text
    assert client.get(TRASH).json()["totals"]["entries"] == 0


def _empty(client: TestClient, deleted_through: str, expected: int) -> Any:
    return client.post(
        f"{TRASH}/empty",
        json={"deleted_through": deleted_through, "expected_entries": expected},
    )


def test_empty_basket_keeps_entries_that_arrived_later(client: TestClient) -> None:
    first = _delete_file(client, _file_id(_text(client, "/one.txt", "1")))
    _text(client, "/Two/two.txt", "2")
    _delete_folder(client, "/Two")
    totals = client.get(f"{TRASH}/totals").json()
    assert totals["entries"] == 2 and totals["newest_deleted_at"]
    late = _delete_file(client, _file_id(_text(client, "/late.txt", "late")))

    emptied = _empty(client, totals["newest_deleted_at"], totals["entries"])
    assert emptied.status_code == 200, emptied.text
    assert emptied.json() == {"deleted_entries": 2, "deleted_files": 2, "remaining_entries": 1}
    remaining = client.get(TRASH, params={"view": "recent"}).json()["entries"]
    assert [entry["id"] for entry in remaining] == [late]
    assert first < late
    none = _empty(client, "2000-01-01T00:00:00Z", 0).json()
    assert none["deleted_entries"] == 0 and none["remaining_entries"] == 1


def test_empty_basket_refuses_entries_the_person_did_not_see(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    seen = _delete_file(client, _file_id(_text(client, "/seen.txt", "seen")))
    totals = client.get(f"{TRASH}/totals").json()
    unseen = _delete_file(client, _file_id(_text(client, "/unseen.txt", "unseen")))
    with owner_engine.begin() as connection:
        # A deletion that committed late but carries an earlier timestamp.
        connection.execute(
            text(
                "UPDATE trash_entry SET deleted_at = "
                "(SELECT deleted_at FROM trash_entry WHERE id = :seen) WHERE id = :unseen"
            ),
            {"seen": seen, "unseen": unseen},
        )

    refused = _empty(client, totals["newest_deleted_at"], totals["entries"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "trash_changed"
    assert client.get(f"{TRASH}/totals").json()["entries"] == 2


# --- account isolation --------------------------------------------------------------------


def test_the_basket_is_private_to_its_account(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("trash.alice")
    bob = user_client_factory("trash.bob")
    alice_file = _file_id(_text(alice.client, "/secret.txt", "alice only"))
    entry_id = _delete_file(alice.client, alice_file)

    assert bob.client.get(TRASH).json()["totals"]["entries"] == 0
    assert bob.client.get(f"{TRASH}/entries/{entry_id}").status_code == 404
    assert bob.client.post(f"{TRASH}/entries/{entry_id}/restore").status_code == 404
    assert bob.client.post(f"{TRASH}/files/{alice_file}/restore").status_code == 404
    assert bob.client.delete(f"{TRASH}/entries/{entry_id}").status_code == 404
    assert bob.client.get(f"{TRASH}/search", params={"q": "secret"}).json()["hits"] == []
    assert _empty(bob.client, "2100-01-01T00:00:00Z", 0).json()["deleted_entries"] == 0
    assert alice.client.get(f"{TRASH}/entries/{entry_id}").status_code == 200
    assert client.get(TRASH).json()["totals"]["entries"] == 0

    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM trash_entry")).scalar_one() == 0
        assert (
            connection.execute(
                text("UPDATE trash_entry SET name = 'stolen' WHERE id = :id"),
                {"id": entry_id},
            ).rowcount
            == 0
        )
    with rls_connection(owner_engine, user_id=alice.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM trash_entry")).scalar_one() == 1


# --- the agent's trash tool ------------------------------------------------------------------


def test_trash_tool_is_offered_without_approval() -> None:
    assert TOOLS_VERSION == "archive-tools-v41"
    spec = next(spec for spec in TOOL_SPECS if spec.name == "trash")
    assert spec.requires_confirmation is False and not spec.retired
    assert AgentToolRegistry.requires_confirmation("trash", {"action": "delete"}) is False
    catalog = next(item for item in tool_catalog() if item["name"] == "trash")
    assert catalog["parameters"]["required"] == ["action"]
    assert "delete it forever" in spec.description and "nothing is erased" in spec.description
    with pytest.raises(ValueError):
        TrashArgs.model_validate({"action": "restore"})
    with pytest.raises(ValueError):
        TrashArgs.model_validate({"action": "delete", "path": "/a", "id": "F1"})
    assert TrashArgs.model_validate({"action": "restore", "id": 12}).id == "12"


class _FakeBasket:
    def __init__(self) -> None:
        self.searches: list[tuple[str, str]] = []

    async def search(self, query: str, path: str) -> TrashSearchSchema:
        self.searches.append((query, path))
        return TrashSearchSchema(query=query, path=path, hits=[], truncated=False)


@pytest.mark.parametrize("tools_version", ["archive-tools-v20", "archive-tools-v33", None])
def test_trash_is_offered_to_conversations_on_any_tools_version(
    tools_version: str | None,
) -> None:
    """Tools are always the latest: an older frozen conversation still gets trash."""
    basket = _FakeBasket()

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(trash=basket)

    outcome = asyncio.run(
        AgentToolRegistry(scope).execute(
            "trash",
            {"action": "search", "query": "invoice"},
            call_id="call-1",
            max_chars=12_000,
        )
    )
    assert outcome.status == "ok", outcome
    assert basket.searches == [("invoice", "/")]


def _tool_results(response: Any) -> list[dict[str, Any]]:
    return [
        entry["data"]
        for entry in response.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "trash"
    ]


def test_agent_deletes_lists_searches_and_restores(client: TestClient) -> None:
    _text(client, "/Summer/Beach/sunset.txt", "orange sky")
    _text(client, "/Summer/Beach/raw/wave.txt", "blue")
    _text(client, "/Summer/notes.md", "notes")
    state = client.app.state
    state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "trash",
                {"action": "delete", "path": "/Summer/Beach"},
                call_id="call_delete",
            ),
            tool_call_result("trash", {"action": "list", "path": "/Summer"}, call_id="call_list"),
            tool_call_result(
                "trash",
                {"action": "list", "path": "/Summer/Beach"},
                call_id="call_inside",
            ),
            tool_call_result(
                "trash",
                {"action": "search", "query": "WAVE"},
                call_id="call_search",
            ),
            text_result("Done."),
        ]
    )
    created = client.post(CONVERSATIONS, json={"title": "Sorting summer"})
    assert created.status_code == 201, created.text
    conversation_id = int(created.json()["id"])
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Put the beach folder away."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    deleted, listed, inside, searched = _tool_results(response)

    assert deleted["status"] == "ok" and deleted["action"] == "delete"
    [entry] = deleted["entries"]
    assert entry["kind"] == "folder" and entry["ref"] == f"F{entry['entry_id']}"
    assert entry["deleted_by"] == "agent" and entry["file_count"] == 2
    assert listed["count"] == 1 and listed["entries"][0]["ref"] == entry["ref"]
    assert inside["count"] == 2  # sunset.txt and the raw folder
    assert searched["count"] == 1 and searched["hits"][0]["name"] == "wave.txt"

    basket = client.get(TRASH, params={"location": "/Summer"}).json()["entries"]
    assert basket[0]["deleted_by"] == "agent"
    assert basket[0]["conversation_id"] == conversation_id
    assert basket[0]["conversation_title"] == "Sorting summer"

    # The model-facing result names the folder id and says how to undo.
    tool_entry = next(
        item
        for item in response.json()["entries"]
        if item["kind"] == "pi.tool-result" and item["data"].get("tool") == "trash"
    )
    assert f'id="{entry["ref"]}"' in str(tool_entry["model"])

    wave_id = searched["hits"][0]["ref"]
    state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result("trash", {"action": "restore", "id": wave_id}, call_id="call_one"),
            tool_call_result(
                "trash",
                {"action": "restore", "id": entry["ref"]},
                call_id="call_folder",
            ),
            text_result("Restored."),
        ]
    )
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Bring it back."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    one, folder = _tool_results(response)
    assert one["action"] == "restore" and one["restored_path"] == "/Summer/Beach/raw/wave.txt"
    # The folder merges into /Summer/Beach, which the first restore recreated.
    assert folder["kind"] == "folder" and folder["restored_path"] == "/Summer/Beach"
    assert folder["renamed"] is False and folder["renamed_files"] == 0
    assert {"/Summer/Beach/raw/wave.txt", "/Summer/Beach/sunset.txt"} <= _paths(client)


def _model_text(response: Any, call_id: str) -> str:
    return next(
        str(entry["model"][0]["content"])
        for entry in response.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["model"][0].get("tool_call_id") == call_id
    )


def test_agent_deletes_one_file_by_id_and_names_files_by_ref(client: TestClient) -> None:
    """archive-tools-v38: path is for folders; a file is deleted by its file_id."""
    old = _file_id(_text(client, "/Desk/memo.md", "first draft"))
    replaced = client.put(
        f"/api/v1/files/{old}/content",
        json={"content": "second draft. A note kept for the basket.", "expected_version": 1},
    )
    assert replaced.status_code == 200, replaced.text
    current = int(replaced.json()["id"])
    state = client.app.state
    state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result("trash", {"action": "delete", "path": "/Desk/memo.md"}, call_id="c1"),
            tool_call_result("trash", {"action": "delete", "file_id": old}, call_id="c2"),
            tool_call_result("trash", {"action": "delete", "file_id": current}, call_id="c3"),
            tool_call_result("trash", {"action": "list", "path": "/Desk"}, call_id="c4"),
            tool_call_result("trash", {"action": "search", "query": "memo"}, call_id="c5"),
            text_result("Done."),
        ]
    )
    created = client.post(CONVERSATIONS, json={"title": "Desk"})
    response = client.post(
        f"{CONVERSATIONS}/{created.json()['id']}/messages",
        json={"content": "Throw the memo away."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    by_path, stale, deleted, listed, searched = _tool_results(response)
    # A path naming a file is refused with the file's id; nothing moved.
    assert by_path["error_code"] == "trash_path_is_file_error", by_path
    assert f"use file_id={current}" in by_path["detail"]
    # An older version's id is refused with the current one.
    assert stale["error_code"] == "file_version_replaced_error", stale
    assert f"read {current} first" in stale["detail"]
    assert deleted["status"] == "ok" and deleted["by"] == "file_id"
    assert listed["count"] == 1 and searched["count"] == 1
    ref = f'ref="file:{current} /Desk/memo.md"'
    assert ref in _model_text(response, "c3")
    assert ref in _model_text(response, "c4")
    assert ref in _model_text(response, "c5")
    assert "/Desk/memo.md" not in _paths(client)


def test_agent_tool_errors_are_tool_results(client: TestClient) -> None:
    state = client.app.state
    state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result("trash", {"action": "delete", "path": "/missing.txt"}),
            tool_call_result("trash", {"action": "restore", "id": "F999"}, call_id="call_2"),
            tool_call_result("trash", {"action": "delete", "path": "/"}, call_id="call_3"),
            text_result("Could not."),
        ]
    )
    created = client.post(CONVERSATIONS, json={"title": "Errors"})
    response = client.post(
        f"{CONVERSATIONS}/{created.json()['id']}/messages",
        json={"content": "Delete it."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    codes = [data["error_code"] for data in _tool_results(response)]
    assert codes == [
        "path_not_found_error",
        "trash_entry_not_found_error",
        "invalid_path_error",
    ]
