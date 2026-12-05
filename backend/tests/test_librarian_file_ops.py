"""Librarian file operations (archive-tools-v36).

Covers ``move_file_directory`` (file and folder moves through the File
Library's own paths, recursive folder creation, merge with all-or-nothing
collision refusal, the refusals, shares following moved rows), ``trash``
delete by ``file_id`` or ``path``, the per-account Librarian access switches
(API, owner-only RLS), the approval flow they drive (dry-run previews, doomed
calls that never ask, approve, decline), and ``text_edit`` creating every
missing folder of a deep path end to end.
"""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.agent.domain.librarian_access_domain import (
    LibrarianAccess,
    file_change_capability,
)
from app.module.agent.domain.tool_args import MoveFileDirectoryArgs, TrashArgs
from app.module.agent.domain.tool_catalog import (
    TOOL_SPECS,
    TOOLS_VERSION,
    latest_tool_definitions,
    tool_definitions,
)
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import UserClient, rls_connection
from tests.helpers import create_text

CONVERSATIONS = "/api/v1/agent/conversations"
ACCESS = "/api/v1/agent/librarian-access"
APPROVALS = "/api/v1/agent/approvals"


def _text(client: TestClient, path: str, body: str = "note") -> int:
    created = create_text(client, path, f"{body}. A note kept for the move checks.")
    return int(created["id"])  # type: ignore[call-overload]


def _paths(client: TestClient, path: str = "/") -> set[str]:
    response = client.get("/api/v1/paths", params={"path": path, "path_depth": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    found = {item["raw_file_path"] for item in body["files"]}
    for directory in body["directories"]:
        found.add(directory["path"])
        found |= _paths(client, directory["path"])
    return found


def _turn(client: TestClient, scripted: list[Any], prompt: str = "Tidy up.") -> dict[str, Any]:
    client.app.state.agent_chat_generator = FakeChatGenerator(scripted)  # type: ignore[attr-defined]
    conversation = client.post(CONVERSATIONS, json={"title": "Files"}).json()
    response = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": prompt},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _results(body: dict[str, Any], tool: str) -> list[dict[str, Any]]:
    return [
        entry["data"]
        for entry in body["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == tool
    ]


def _move(client: TestClient, from_path: str, to_path: str) -> dict[str, Any]:
    body = _turn(
        client,
        [
            tool_call_result(
                "move_file_directory",
                {"from_path": from_path, "to_path": to_path},
                call_id="call_move",
            ),
            text_result("Done."),
        ],
    )
    [result] = _results(body, "move_file_directory")
    return result


def _model_text(body: dict[str, Any], tool: str) -> str:
    entry = next(
        item
        for item in body["entries"]
        if item["kind"] == "pi.tool-result" and item["data"].get("tool") == tool
    )
    return str(entry["model"])


# --- catalog and arguments ------------------------------------------------------------------


def test_move_tool_is_in_the_catalog_and_always_the_latest() -> None:
    assert TOOLS_VERSION == "archive-tools-v36"
    spec = next(spec for spec in TOOL_SPECS if spec.name == "move_file_directory")
    assert spec.requires_confirmation is False and not spec.retired
    for needle in ("complete new path", "file:<id> <new path>", "merges", "approval"):
        assert needle in spec.description, needle
    names = [item["function"]["name"] for item in tool_definitions()]
    assert names.index("move_file_directory") == names.index("text_edit") + 1
    # A conversation frozen without the file tools is sent the current ones.
    frozen = [item for item in tool_definitions() if item["function"]["name"] != "trash"]
    sent = [item["function"]["name"] for item in latest_tool_definitions(frozen)]
    assert sent.count("trash") == 1 and sent.count("move_file_directory") == 1


def test_trash_delete_takes_exactly_one_of_file_id_or_path() -> None:
    assert TrashArgs.model_validate({"action": "delete", "file_id": 7}).file_id == 7
    assert TrashArgs.model_validate({"action": "delete", "path": "/a"}).path == "/a"
    for invalid in (
        {"action": "delete"},
        {"action": "delete", "file_id": 7, "path": "/a"},
        {"action": "delete", "file_id": True},
        {"action": "delete", "file_id": 0},
        {"action": "delete", "file_id": "seven"},
        {"action": "list", "file_id": 7},
        {"action": "restore", "id": "F1", "file_id": 7},
    ):
        with pytest.raises(ValidationError):
            TrashArgs.model_validate(invalid)
    with pytest.raises(ValidationError):
        MoveFileDirectoryArgs.model_validate({"from_path": "/a"})


def test_which_calls_a_switch_governs() -> None:
    assert file_change_capability("text_edit", {}) == "write"
    assert file_change_capability("move_file_directory", {}) == "move"
    assert file_change_capability("trash", {"action": "delete"}) == "trash"
    assert file_change_capability("trash", {"action": "restore"}) == "trash"
    assert file_change_capability("trash", {"action": "list"}) is None
    assert file_change_capability("trash", {"action": "search"}) is None
    assert file_change_capability("read_file", {}) is None


# --- moving files and folders ---------------------------------------------------------------


def test_a_file_moves_into_new_folders_and_keeps_its_id_and_history(
    client: TestClient,
) -> None:
    file_id = _text(client, "/Inbox/scan.md", "first draft")
    edited = client.put(
        f"/api/v1/files/{file_id}/content",
        json={"content": "second draft. A note kept for the move checks.", "expected_version": 1},
    )
    assert edited.status_code == 200, edited.text
    current_id = int(edited.json()["id"])
    assert edited.json()["version"] == 2
    result = _move(client, "/Inbox/scan.md", "/Family/2024/Taxes/scan.md")
    assert result["status"] == "ok", result
    assert result["kind"] == "file" and result["file_id"] == current_id
    assert result["created_folders"] == ["/Family", "/Family/2024", "/Family/2024/Taxes"]
    moved = client.get(f"/api/v1/files/{current_id}").json()
    assert moved["raw_file_path"] == "/Family/2024/Taxes/scan.md"
    assert moved["is_current"] is True and moved["version"] == 2
    # The earlier version is kept: moving never touches history.
    assert client.get(f"/api/v1/files/{file_id}").json()["is_current"] is False
    assert "/Inbox/scan.md" not in _paths(client)


def test_a_folder_moves_whole_and_the_result_lists_file_ids(client: TestClient) -> None:
    a = _text(client, "/Trip/day1.md")
    b = _text(client, "/Trip/raw/day2.md")
    body = _turn(
        client,
        [
            tool_call_result(
                "move_file_directory",
                {"from_path": "/Trip", "to_path": "/Photos/2024/Trip"},
            ),
            text_result("Moved."),
        ],
    )
    [result] = _results(body, "move_file_directory")
    assert result["status"] == "ok" and result["merged"] is False
    assert result["moved_files"] == 2 and result["moved_folders"] == 2
    model = _model_text(body, "move_file_directory")
    assert f"file:{a} /Photos/2024/Trip/day1.md" in model
    assert f"file:{b} /Photos/2024/Trip/raw/day2.md" in model
    paths = _paths(client)
    assert {"/Photos/2024/Trip/day1.md", "/Photos/2024/Trip/raw/day2.md"} <= paths
    assert not any(path.startswith("/Trip") for path in paths)
    # Search still finds the same ids.
    assert client.get(f"/api/v1/files/{a}").json()["raw_file_path"] == "/Photos/2024/Trip/day1.md"


def test_a_folder_merges_into_an_existing_folder(client: TestClient) -> None:
    _text(client, "/New/a.md")
    _text(client, "/New/sub/b.md")
    _text(client, "/Old/keep.md")
    _text(client, "/Old/sub/c.md")
    result = _move(client, "/New", "/Old")
    assert result["status"] == "ok", result
    assert result["merged"] is True and result["merge_into"] == "/Old"
    paths = _paths(client)
    assert {"/Old/a.md", "/Old/keep.md", "/Old/sub/b.md", "/Old/sub/c.md"} <= paths
    assert "/New" not in paths and "/New/sub" not in paths


def test_a_taken_name_refuses_the_whole_merge_and_lists_every_collision(
    client: TestClient,
) -> None:
    _text(client, "/New/a.md")
    _text(client, "/New/sub/b.md")
    _text(client, "/New/free.md")
    _text(client, "/Old/a.md")
    _text(client, "/Old/sub/b.md")
    before = _paths(client)
    result = _move(client, "/New", "/Old")
    assert result["status"] == "error" and result["error_code"] == "move_name_taken"
    assert result["collisions"] == ["/Old/a.md", "/Old/sub/b.md"]
    assert result["collision_count"] == 2
    # No partial move: free.md stayed where it was.
    assert _paths(client) == before


@pytest.mark.parametrize(
    ("from_path", "to_path", "code"),
    [
        ("/", "/Elsewhere", "move_root"),
        ("/Box", "/Box/inner", "move_into_itself"),
        ("/Box", "/Box", "move_same_path"),
        ("/Box/inner", "/Box", "move_onto_ancestor"),
        ("/Box/a.md", "/Shelf", "move_destination_is_folder"),
        ("/Box/a.md", "/Shelf/b.md", "move_name_taken"),
        ("/Box/a.md", "/Shelf/a.txt", "move_extension_change"),
        ("/Box", "/Shelf/b.md", "move_destination_is_file"),
        ("/Box/missing.md", "/Shelf/missing.md", "move_source_missing"),
    ],
)
def test_refusals_change_nothing(
    client: TestClient,
    from_path: str,
    to_path: str,
    code: str,
) -> None:
    _text(client, "/Box/a.md")
    _text(client, "/Box/inner/x.md")
    _text(client, "/Shelf/b.md")
    before = _paths(client)
    result = _move(client, from_path, to_path)
    assert result["status"] == "error" and result["error_code"] == code, result
    assert _paths(client) == before


def test_a_basket_item_cannot_be_moved(client: TestClient) -> None:
    file_id = _text(client, "/Old/gone.md")
    deleted = client.post("/api/v1/files/batch-delete", json={"file_ids": [file_id]})
    assert deleted.status_code == 200, deleted.text
    result = _move(client, "/Old/gone.md", "/New/gone.md")
    assert result["error_code"] == "move_source_missing"
    assert "paper basket" in result["detail"]


def test_a_too_large_tree_is_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.module.knowledge.service import file_move_service

    monkeypatch.setattr(file_move_service, "MOVE_MAX_FILES", 1)
    _text(client, "/Big/a.md")
    _text(client, "/Big/b.md")
    before = _paths(client)
    result = _move(client, "/Big", "/Huge")
    assert result["error_code"] == "move_too_large"
    assert _paths(client) == before


def test_shares_follow_moved_rows_and_a_shared_folder_never_merges_away(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    file_id = _text(alice.client, "/Docs/plan.md")
    _text(alice.client, "/Trip/day.md")
    for item in ({"file_id": file_id}, {"folder_path": "/Trip"}):
        shared = alice.client.post(
            "/api/v1/shares", json={**item, "recipient_user_id": bob.user_id}
        )
        assert shared.status_code == 201, shared.text
    assert _move(alice.client, "/Docs/plan.md", "/Archive/plan.md")["status"] == "ok"
    assert _move(alice.client, "/Trip", "/Travel/Trip")["status"] == "ok"
    received = bob.client.get("/api/v1/shared-with-me").json()["items"]
    assert {item["name"] for item in received} == {"plan.md", "Trip"}
    # Merging the shared folder into an existing one would end its share.
    _text(alice.client, "/Holiday/other.md")
    refused = _move(alice.client, "/Travel/Trip", "/Holiday")
    assert refused["error_code"] == "move_shared_folder_merge"
    assert len(bob.client.get("/api/v1/shared-with-me").json()["items"]) == 2


# --- trash by file id -------------------------------------------------------------------------


def test_trash_deletes_one_file_by_id_and_a_folder_by_path(client: TestClient) -> None:
    file_id = _text(client, "/Desk/one.md")
    _text(client, "/Desk/Folder/a.md")
    _text(client, "/Desk/Folder/deep/b.md")
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "delete", "file_id": file_id}, call_id="c1"),
            tool_call_result("trash", {"action": "delete", "path": "/Desk/Folder"}, call_id="c2"),
            text_result("Set aside."),
        ],
    )
    by_id, by_path = _results(body, "trash")
    assert by_id["status"] == "ok" and by_id["by"] == "file_id"
    assert by_id["entries"][0]["file_id"] == file_id and by_id["deleted_files"] == 1
    assert by_path["by"] == "path" and by_path["deleted_files"] == 2
    assert by_path["deleted_folders"] == 2 and len(by_path["entries"]) == 1
    assert not any(path.startswith("/Desk/") for path in _paths(client))


# --- Librarian access settings ----------------------------------------------------------------


def test_librarian_access_defaults_saves_and_stays_personal(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    default = {"ask_before_write": False, "ask_before_move": False, "ask_before_trash": False}
    assert client.get(ACCESS).json() == default
    wanted = {"ask_before_write": True, "ask_before_move": False, "ask_before_trash": True}
    saved = client.put(ACCESS, json=wanted)
    assert saved.status_code == 200, saved.text
    assert saved.json() == wanted and client.get(ACCESS).json() == wanted
    invalid = client.put(ACCESS, json={"ask_before_write": True})
    assert invalid.status_code == 400
    # Another account keeps its own defaults and never sees root's row.
    other = user_client_factory()
    assert other.client.get(ACCESS).json() == default
    with rls_connection(owner_engine, user_id=other.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM librarian_access")).scalar_one() == 0
    assert client.get(ACCESS).json() == wanted


def _ask(client: TestClient, **switches: bool) -> None:
    payload = {"ask_before_write": False, "ask_before_move": False, "ask_before_trash": False}
    payload.update(switches)
    assert client.put(ACCESS, json=payload).status_code == 200


def test_a_move_waits_for_approval_and_runs_when_approved(client: TestClient) -> None:
    file_id = _text(client, "/Inbox/a.md")
    _text(client, "/Inbox/b.md")
    _ask(client, ask_before_move=True)
    body = _turn(
        client,
        [
            tool_call_result(
                "move_file_directory", {"from_path": "/Inbox", "to_path": "/Sorted/Inbox"}
            ),
            text_result("Moved."),
        ],
    )
    assert body["run"]["status"] == "waiting"
    [approval] = body["pending_approvals"]
    preview = approval["preview"]
    assert approval["tool_name"] == "move_file_directory" and preview["mode"] == "file_move"
    assert preview["from_path"] == "/Inbox" and preview["to_path"] == "/Sorted/Inbox"
    assert preview["files"] == 2 and preview["folders_to_create"] == ["/Sorted"]
    assert {item["file_id"] for item in preview["moved"]} >= {file_id}
    # Nothing moved yet, and the dry run left no folder behind.
    assert "/Sorted" not in _paths(client) and "/Inbox/a.md" in _paths(client)
    approved = client.post(
        f"{APPROVALS}/{approval['id']}/approve", headers={"Accept": "application/json"}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["run"]["status"] == "completed"
    assert "/Sorted/Inbox/a.md" in _paths(client)


def test_a_declined_change_tells_the_librarian_and_the_run_continues(
    client: TestClient,
) -> None:
    file_id = _text(client, "/Keep/a.md")
    _ask(client, ask_before_trash=True)
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "delete", "file_id": file_id}),
            text_result("Understood, I left it."),
        ],
    )
    [approval] = body["pending_approvals"]
    preview = approval["preview"]
    assert preview["mode"] == "file_trash" and preview["action"] == "delete"
    assert preview["files"] == 1 and preview["items"][0]["original_path"] == "/Keep/a.md"
    assert preview["item_count"] == 1
    # The rolled-back dry run left nothing in the basket.
    assert client.get("/api/v1/trash").json()["entries"] == []
    rejected = client.post(
        f"{APPROVALS}/{approval['id']}/reject", headers={"Accept": "application/json"}
    )
    assert rejected.status_code == 200, rejected.text
    result = rejected.json()["tool_results"][0]["data"]
    assert result["error_code"] == "declined_by_user"
    assert "declined" in result["detail"]
    assert rejected.json()["run"]["status"] == "completed"
    assert "/Keep/a.md" in _paths(client)


def test_list_and_search_never_ask_and_a_doomed_call_fails_without_asking(
    client: TestClient,
) -> None:
    _ask(client, ask_before_trash=True, ask_before_move=True, ask_before_write=True)
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "list"}, call_id="c1"),
            tool_call_result(
                "move_file_directory",
                {"from_path": "/Nowhere", "to_path": "/Else"},
                call_id="c2",
            ),
            tool_call_result(
                "text_edit",
                {"path": "/Missing.md", "old_str": "x", "new_str": "y"},
                call_id="c3",
            ),
            text_result("Nothing to do."),
        ],
    )
    assert body["run"]["status"] == "completed"
    assert body.get("pending_approvals", []) == []
    assert _results(body, "trash")[0]["status"] == "ok"
    assert _results(body, "move_file_directory")[0]["error_code"] == "move_source_missing"
    assert _results(body, "text_edit")[0]["error_code"] == "text_edit_file_not_found_error"


def test_a_write_approval_shows_the_file_and_the_change(client: TestClient) -> None:
    file_id = _text(client, "/Notes/plan.md", "alpha")
    _ask(client, ask_before_write=True)
    body = _turn(
        client,
        [
            tool_call_result(
                "text_edit",
                {"path": "/Notes/plan.md", "old_str": "alpha", "new_str": "beta\ngamma"},
            ),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    preview = approval["preview"]
    assert preview["mode"] == "file_write" and preview["action"] == "edit"
    assert preview["file_id"] == file_id and preview["path"] == "/Notes/plan.md"
    assert preview["old_str"] == "alpha" and preview["new_str"] == "beta\ngamma"
    assert preview["lines_removed"] == 1 and preview["lines_added"] == 2
    assert preview["next_version"] == 2


def test_an_unapproved_call_that_arrives_anyway_is_refused() -> None:
    class _Reader:
        async def current(self) -> LibrarianAccess:
            return LibrarianAccess(ask_before_move=True)

    calls: list[str] = []

    class _Mover:
        async def move(self, from_path: str, to_path: str) -> Any:
            calls.append(from_path)
            raise AssertionError("must not run")

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(mover=_Mover())

    registry = AgentToolRegistry(scope, librarian_access=_Reader())
    outcome = asyncio.run(
        registry.execute(
            "move_file_directory",
            {"from_path": "/a", "to_path": "/b"},
            call_id="call-1",
            max_chars=12_000,
        )
    )
    assert outcome.status == "error" and outcome.error_code == "approval_required"
    assert "Ask before moving files" in outcome.data["detail"]
    assert calls == []
    assert asyncio.run(registry.call_needs_approval("move_file_directory", {})) is True
    assert asyncio.run(registry.call_needs_approval("trash", {"action": "list"})) is False


# --- text_edit creates every missing folder ---------------------------------------------------


def test_text_edit_creates_every_missing_folder_of_a_deep_path(client: TestClient) -> None:
    state = client.app.state

    async def drain(_seconds: float) -> None:
        await state.ingest_worker.run_once()

    state.text_edit_sleep = drain
    body = _turn(
        client,
        [
            tool_call_result(
                "text_edit",
                {"path": "/A/B/C/D/note.md", "old_str": "", "new_str": "# Deep note\n"},
            ),
            text_result("Written."),
        ],
    )
    [result] = _results(body, "text_edit")
    assert result["status"] == "ok" and result["action"] == "created", result
    assert {"/A", "/A/B", "/A/B/C", "/A/B/C/D", "/A/B/C/D/note.md"} <= _paths(client)
