"""Librarian file operations (archive-tools-v36; file ids from v38).

Covers ``move_file_directory`` (file and folder moves through the File
Library's own paths, recursive folder creation, merge with all-or-nothing
collision refusal, the refusals, shares following moved rows), ``trash``
delete by ``file_id`` or ``path``, the per-account Librarian access switches
(API, owner-only RLS), the approval flow they drive (dry-run previews, doomed
calls that never ask, approve, decline), and ``text_edit`` creating every
missing folder of a deep path end to end. Also: moves against the ingestion
queue (``move_busy``, the ``ingest_target_changed`` publish fence, a parallel
edit and move), moves that change who can see files (always asked, accounts
named), and stale approvals (``approval_stale``).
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
    tool_calls_result,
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
    assert TOOLS_VERSION == "archive-tools-v51"
    spec = next(spec for spec in TOOL_SPECS if spec.name == "move_file_directory")
    assert spec.requires_confirmation is False and not spec.retired
    for needle in ("Only paths change", "merges", "approval"):
        assert needle in spec.description, needle
    to_path = spec.parameters()["properties"]["to_path"]["description"]
    assert "complete new path" in to_path and "/Taxes/scan.pdf" in to_path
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
    by_id = MoveFileDirectoryArgs.model_validate({"from_file_id": 7, "to_path": "/b.md"})
    assert by_id.from_file_id == 7 and by_id.from_path is None
    for invalid_move in (
        {"to_path": "/b"},
        {"from_path": "/a", "from_file_id": 7, "to_path": "/b"},
        {"from_file_id": 0, "to_path": "/b"},
    ):
        with pytest.raises(ValidationError):
            MoveFileDirectoryArgs.model_validate(invalid_move)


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


def test_a_file_moves_by_its_id_and_an_older_id_names_the_current(
    client: TestClient,
) -> None:
    file_id = _text(client, "/Inbox/scan.md", "first draft")
    edited = client.put(
        f"/api/v1/files/{file_id}/content",
        json={"content": "second draft. A note kept for the move checks.", "expected_version": 1},
    )
    current_id = int(edited.json()["id"])
    body = _turn(
        client,
        [
            tool_call_result(
                "move_file_directory",
                {"from_file_id": file_id, "to_path": "/Archive/scan.md"},
                call_id="c_stale",
            ),
            tool_call_result(
                "move_file_directory",
                {"from_file_id": current_id, "to_path": "/Archive/scan.md"},
                call_id="c_move",
            ),
            text_result("Moved."),
        ],
    )
    stale, moved = _results(body, "move_file_directory")
    assert stale["error_code"] == "file_version_replaced_error", stale
    assert f"read {current_id} first" in stale["detail"]
    assert moved["status"] == "ok" and moved["file_id"] == current_id, moved
    assert f"file:{current_id} /Archive/scan.md" in str(body["entries"])
    assert client.get(f"/api/v1/files/{current_id}").json()["raw_file_path"] == ("/Archive/scan.md")


def test_read_path_names_every_file_and_folder_by_id(client: TestClient) -> None:
    file_id = _text(client, "/Desk/plan.md")
    folder = client.post("/api/v1/folders", json={"path": "/Desk/Old"})
    assert folder.status_code == 201, folder.text
    folder_id = int(folder.json()["id"])
    body = _turn(
        client,
        [
            tool_call_result("read_path", {"path": "/Desk", "path_depth": 1}),
            text_result("Listed."),
        ],
    )
    model = _model_text(body, "read_path")
    assert f'ref="file:{file_id} /Desk/plan.md"' in model
    assert f'ref="folder:{folder_id} /Desk/Old"' in model
    [listing] = _results(body, "read_path")
    directory = listing["directories"][0]
    assert directory["folder_id"] == folder_id and directory["path"] == "/Desk/Old"


def test_the_timeline_and_search_name_files_by_id(client: TestClient) -> None:
    created = create_text(
        client,
        "/Diary/harbour.md",
        "The harbour ledger closes at dusk. A note kept for the timeline.",
        occurred_at="2026-03-04T10:00:00+00:00",
    )
    file_id = int(created["id"])  # type: ignore[call-overload]
    body = _turn(
        client,
        [
            tool_call_result("read_timeline", {"year": 2026, "month": 3, "day": 4}),
            tool_call_result("search_knowledge", {"query": "harbour ledger"}),
            text_result("Found."),
        ],
    )
    ref = f'ref="file:{file_id} /Diary/harbour.md"'
    assert ref in _model_text(body, "read_timeline")
    assert ref in _model_text(body, "search_knowledge")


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


# --- system folders --------------------------------------------------------------------------


def _system_folder(client: TestClient) -> int:
    """The chat-upload system folder, made by a chat upload; returns the file id."""
    uploaded = client.post(
        "/api/v1/files/chat-uploads",
        files={"file": ("pasted.md", b"# Pasted\nFrom the chat.", "text/markdown")},
    )
    assert uploaded.status_code == 202, uploaded.text
    assert uploaded.json()["folder"]["system_role"] == "chat_upload"
    _drain(client)
    return int(uploaded.json()["file_id"])


def test_the_librarian_can_never_move_or_trash_a_system_folder(client: TestClient) -> None:
    file_id = _system_folder(client)
    _text(client, "/Desk/note.md")
    before = _paths(client)
    body = _turn(
        client,
        [
            tool_call_result(
                "move_file_directory",
                {"from_path": "/Chat uploads", "to_path": "/Desk/Chat uploads"},
                call_id="c1",
            ),
            tool_call_result(
                "move_file_directory",
                {"from_path": "/Chat uploads", "to_path": "/Desk"},
                call_id="c2",
            ),
            tool_call_result("trash", {"action": "delete", "path": "/Chat uploads"}, call_id="c3"),
            text_result("I could not."),
        ],
    )
    refused = [*_results(body, "move_file_directory"), *_results(body, "trash")]
    assert [item["error_code"] for item in refused] == ["system_folder_locked"] * 3, refused
    assert all("/Chat uploads" in item["detail"] for item in refused)
    assert _paths(client) == before

    # What is inside stays manageable, and anything may move into it.
    moved_in = _move(client, "/Desk/note.md", "/Chat uploads/note.md")
    assert moved_in["status"] == "ok", moved_in
    merged = _move(client, "/Desk", "/Chat uploads")
    assert merged["status"] == "ok" and merged["merge_into"] == "/Chat uploads", merged
    moved_out = _move(client, "/Chat uploads/pasted.md", "/Desk/pasted.md")
    assert moved_out["status"] == "ok", moved_out
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "delete", "file_id": file_id}, call_id="c4"),
            text_result("Set aside."),
        ],
    )
    [trashed] = _results(body, "trash")
    assert trashed["status"] == "ok", trashed
    assert "/Chat uploads" in _paths(client)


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
                {"file_id": file_id, "old_str": "alpha", "new_str": "beta\ngamma"},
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


# --- moves and the ingestion queue ------------------------------------------------------------


def _queue_text(client: TestClient, path: str, content: str = "queued text") -> int:
    queued = client.post("/api/v1/files/text/async", json={"path": path, "content": content})
    assert queued.status_code == 202, queued.text
    return int(queued.json()["id"])


def _job(client: TestClient, job_id: int) -> dict[str, Any]:
    response = client.get(f"/api/v1/files/ingest-jobs/{job_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _drain(client: TestClient) -> None:
    while client.portal.call(client.app.state.ingest_worker.run_once):  # type: ignore[attr-defined]
        pass


def test_a_move_onto_a_queued_path_is_busy_for_the_librarian_and_the_library(
    client: TestClient,
) -> None:
    file_id = _text(client, "/Old/b.md")
    job_id = _queue_text(client, "/New/b.md")
    before = _paths(client)
    result = _move(client, "/Old/b.md", "/New/b.md")
    assert result["status"] == "error" and result["error_code"] == "move_busy", result
    assert "/New/b.md" in result["detail"]
    # The File Library's own move refuses the same way.
    moved = client.post(f"/api/v1/files/{file_id}/move", json={"path": "/New/b.md"})
    assert moved.status_code == 409 and moved.json()["error"] == "move_busy"
    renamed = client.post(f"/api/v1/files/{file_id}/rename", json={"file_name": "b.md"})
    assert renamed.status_code == 200  # same path: nothing to refuse
    assert _paths(client) == before
    _drain(client)
    assert _job(client, job_id)["status"] == "ready"
    assert client.get(f"/api/v1/files/{file_id}").json()["raw_file_path"] == "/Old/b.md"


def test_a_folder_with_a_queued_edit_inside_cannot_move_away(client: TestClient) -> None:
    _text(client, "/Proj/a.md")
    job_id = _queue_text(client, "/Proj/a.md", "a newer text")
    before = _paths(client)
    result = _move(client, "/Proj", "/Done/Proj")
    assert result["error_code"] == "move_busy" and result["paths"] == ["/Proj/a.md"], result
    folder = client.post("/api/v1/folders/move", json={"path": "/Proj", "target_path": "/Done"})
    assert folder.status_code == 409 and folder.json()["error"] == "move_busy"
    renamed = client.post("/api/v1/folders/rename", json={"path": "/Proj", "new_name": "Other"})
    assert renamed.status_code == 409 and renamed.json()["error"] == "move_busy"
    assert _paths(client) == before
    _drain(client)
    assert _job(client, job_id)["status"] == "ready"
    # Once the job is done the folder moves.
    assert _move(client, "/Proj", "/Done/Proj")["status"] == "ok"


def test_a_job_never_publishes_over_a_moved_file(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The publish fence, with the move check switched off to stage the race."""
    from app.module.knowledge.service.file_service import FileService

    async def no_check(self: FileService, **_kwargs: Any) -> None:
        return None

    edited = _text(client, "/Proj/a.md")
    moved_onto = _text(client, "/Old/b.md")
    edit_job = _queue_text(client, "/Proj/a.md", "an edit of the old place")
    onto_job = _queue_text(client, "/New/b.md", "a new file at a free path")
    monkeypatch.setattr(FileService, "refuse_busy_move", no_check)
    assert _move(client, "/Proj", "/Done/Proj")["status"] == "ok"
    assert _move(client, "/Old/b.md", "/New/b.md")["status"] == "ok"
    _drain(client)
    for job_id in (edit_job, onto_job):
        job = _job(client, job_id)
        assert job["status"] == "failed" and job["error_code"] == "ingest_target_changed", job
    # Both moved files are still current at their new paths, and nothing
    # appeared at the old one.
    assert client.get(f"/api/v1/files/{edited}").json()["raw_file_path"] == "/Done/Proj/a.md"
    assert client.get(f"/api/v1/files/{edited}").json()["is_current"] is True
    assert client.get(f"/api/v1/files/{moved_onto}").json()["raw_file_path"] == "/New/b.md"
    assert client.get(f"/api/v1/files/{moved_onto}").json()["is_current"] is True
    assert "/Proj/a.md" not in _paths(client)


def test_parallel_text_edit_and_move_never_lose_the_edit(client: TestClient) -> None:
    state = client.app.state

    async def drain(_seconds: float) -> None:
        await state.ingest_worker.run_once()

    state.text_edit_sleep = drain
    file_id = _text(client, "/P/a.md", "original")
    body = _turn(
        client,
        [
            # One assistant message: the two calls run at the same time.
            tool_calls_result(
                [
                    (
                        "text_edit",
                        {"file_id": file_id, "old_str": "original", "new_str": "EDITED"},
                    ),
                    ("move_file_directory", {"from_path": "/P", "to_path": "/Q"}),
                ],
                call_ids=["c-edit", "c-move"],
            ),
            text_result("Done."),
        ],
    )
    [edit] = _results(body, "text_edit")
    [move] = _results(body, "move_file_directory")
    _drain(client)
    assert move["status"] == "ok" or move["error_code"] == "move_busy", move
    paths = _paths(client)
    assert ("/P/a.md" in paths) != ("/Q/a.md" in paths)
    folder = "/Q" if "/Q/a.md" in paths else "/P"
    listing = client.get("/api/v1/paths", params={"path": folder}).json()["files"]
    current_id = next(item["file_id"] for item in listing if item["file_name"] == "a.md")
    current = client.get(f"/api/v1/files/{current_id}").json()
    # The edit names the file by id, so it follows a move that came first:
    # either way it is published as a new version wherever the file is now.
    assert edit["status"] == "ok", edit
    assert current["version"] == 2 and current["id"] != file_id
    failed = client.get("/api/v1/files/ingest-jobs", params={"limit": 20}).json()["jobs"]
    assert all(job["status"] == "ready" for job in failed), failed


def test_a_merge_that_loses_a_name_race_is_name_taken(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import IntegrityError

    from app.module.knowledge.service.file_move_service import FileMoveService

    async def raced(self: FileMoveService, _plan: Any) -> None:
        raise IntegrityError("UPDATE file", {}, Exception("uq_file_current_path"))

    monkeypatch.setattr(FileMoveService, "_merge", raced)
    _text(client, "/New/a.md")
    _text(client, "/Old/keep.md")
    result = _move(client, "/New", "/Old")
    assert result["status"] == "error" and result["error_code"] == "move_name_taken"


def test_a_too_large_tree_is_counted_before_any_row_is_locked(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.module.knowledge.repository.file_repository import FileRepository
    from app.module.knowledge.service import file_move_service

    async def no_locks(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("rows were locked before counting")

    _text(client, "/Big/a.md")
    _text(client, "/Big/b.md")
    monkeypatch.setattr(file_move_service, "MOVE_MAX_FILES", 1)
    monkeypatch.setattr(FileRepository, "list_current_for_update", no_locks)
    assert _move(client, "/Big", "/Huge")["error_code"] == "move_too_large"


# --- moves that change who can see files -----------------------------------------------------


def test_a_move_that_changes_access_always_asks_and_names_the_accounts(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob", display_name="Bob Lee")
    _text(alice.client, "/Shared/inside.md")
    _text(alice.client, "/Inbox/a.md")
    _text(alice.client, "/Trip/day.md")
    for folder in ("/Shared", "/Trip"):
        shared = alice.client.post(
            "/api/v1/shares", json={"folder_path": folder, "recipient_user_id": bob.user_id}
        )
        assert shared.status_code == 201, shared.text
    # Every switch is off, yet a move into a shared folder asks.
    body = _turn(
        alice.client,
        [
            tool_call_result(
                "move_file_directory", {"from_path": "/Inbox/a.md", "to_path": "/Shared/a.md"}
            ),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    preview = approval["preview"]
    assert preview["changes_access"] is True and preview["access_gained"] == ["Bob Lee"]
    assert preview["access_lost"] == [] and "who can see" in preview["risk"]
    assert "bob@" not in str(preview)
    assert "/Inbox/a.md" in _paths(alice.client)
    approved = alice.client.post(
        f"{APPROVALS}/{approval['id']}/approve", headers={"Accept": "application/json"}
    )
    result = approved.json()["tool_results"][0]["data"]
    assert result["status"] == "ok" and result["access_gained"] == ["Bob Lee"]
    # Moving out of the shared folder asks too, naming who loses access.
    body = _turn(
        alice.client,
        [
            tool_call_result(
                "move_file_directory", {"from_path": "/Shared/inside.md", "to_path": "/Mine/x.md"}
            ),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    assert approval["preview"]["access_lost"] == ["Bob Lee"]
    # A shared folder that moves whole keeps its share: no question.
    moved = _move(alice.client, "/Trip", "/Travel/Trip")
    assert moved["status"] == "ok" and moved["access_gained"] == [] == moved["access_lost"]


def test_an_unapproved_move_that_changes_access_is_refused() -> None:
    planned = SimpleNamespace(access_gained=["Bob"], access_lost=[], fingerprint="x")
    calls: list[str] = []

    class _Mover:
        async def preview(self, from_path: str, to_path: str) -> Any:
            return planned

        async def move(self, from_path: str, to_path: str) -> Any:
            calls.append(from_path)
            raise AssertionError("must not run")

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(mover=_Mover())

    registry = AgentToolRegistry(scope)
    arguments = {"from_path": "/a.md", "to_path": "/Shared/a.md"}
    assert asyncio.run(registry.call_needs_approval("move_file_directory", arguments)) is True
    outcome = asyncio.run(
        registry.execute("move_file_directory", arguments, call_id="c", max_chars=12_000)
    )
    assert outcome.error_code == "approval_required" and calls == []


# --- stale approvals --------------------------------------------------------------------------


def _approve(client: TestClient, approval_id: int) -> dict[str, Any]:
    response = client.post(
        f"{APPROVALS}/{approval_id}/approve", headers={"Accept": "application/json"}
    )
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["tool_results"][0]["data"]
    return data


def test_an_approval_is_stale_when_the_moved_folder_changed(client: TestClient) -> None:
    _text(client, "/Inbox/a.md")
    _ask(client, ask_before_move=True)
    body = _turn(
        client,
        [
            tool_call_result("move_file_directory", {"from_path": "/Inbox", "to_path": "/Box"}),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    assert approval["preview"]["fingerprint"]
    _text(client, "/Inbox/late.md")
    result = _approve(client, approval["id"])
    assert result["status"] == "error" and result["error_code"] == "approval_stale", result
    assert {"/Inbox/a.md", "/Inbox/late.md"} <= _paths(client)
    assert "/Box" not in _paths(client)


def test_a_write_approval_is_stale_when_the_file_got_a_new_version(client: TestClient) -> None:
    file_id = _text(client, "/Notes/plan.md", "alpha")
    _ask(client, ask_before_write=True)
    body = _turn(
        client,
        [
            tool_call_result(
                "text_edit", {"file_id": file_id, "old_str": "alpha", "new_str": "beta"}
            ),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    newer = client.put(
        f"/api/v1/files/{file_id}/content",
        json={"content": "alpha, edited by hand. A note kept.", "expected_version": 1},
    )
    assert newer.status_code == 200, newer.text
    result = _approve(client, approval["id"])
    # The approved id is an older version now: refused with the current id.
    new_id = newer.json()["id"]
    assert result["error_code"] == "file_version_replaced_error", result
    assert f"read {new_id} first" in result["detail"], result
    assert client.get(f"/api/v1/files/{new_id}").json()["version"] == 2


def test_a_trash_approval_by_id_is_refused_when_the_file_got_a_new_version(
    client: TestClient,
) -> None:
    """A v38 card is never a legacy approval: the stale id names the current one."""
    file_id = _text(client, "/Notes/bin.md", "alpha")
    _ask(client, ask_before_trash=True)
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "delete", "file_id": file_id}),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    assert approval["preview"]["tools_version"] == TOOLS_VERSION
    newer = client.put(
        f"/api/v1/files/{file_id}/content",
        json={"content": "alpha, edited by hand.", "expected_version": 1},
    )
    assert newer.status_code == 200, newer.text
    result = _approve(client, approval["id"])
    new_id = newer.json()["id"]
    assert result["error_code"] == "file_version_replaced_error", result
    assert f"read {new_id} first" in result["detail"], result
    assert client.get("/api/v1/trash").json()["entries"] == []


def test_a_basket_approval_is_stale_when_the_folder_changed(client: TestClient) -> None:
    _text(client, "/Desk/a.md")
    _ask(client, ask_before_trash=True)
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "delete", "path": "/Desk"}),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    _text(client, "/Desk/b.md")
    result = _approve(client, approval["id"])
    assert result["error_code"] == "approval_stale", result
    assert {"/Desk/a.md", "/Desk/b.md"} <= _paths(client)
    assert client.get("/api/v1/trash").json()["entries"] == []


# --- previews that would fail fail first --------------------------------------------------------


def test_a_busy_write_fails_before_asking(client: TestClient) -> None:
    file_id = _text(client, "/Notes/plan.md", "alpha")
    _queue_text(client, "/Notes/plan.md", "alpha, queued")
    _ask(client, ask_before_write=True)
    body = _turn(
        client,
        [
            tool_call_result(
                "text_edit", {"file_id": file_id, "old_str": "alpha", "new_str": "beta"}
            ),
            text_result("Busy."),
        ],
    )
    assert body.get("pending_approvals", []) == []
    [result] = _results(body, "text_edit")
    assert result["status"] == "error" and "busy" in result["error_code"], result


def test_a_basket_dry_run_keeps_the_search_cache(
    client: TestClient,
    root_account: UserClient,
) -> None:
    from app.module.knowledge.service.cache_keys import user_version_scope

    _text(client, "/Desk/a.md")
    _ask(client, ask_before_trash=True)
    cache = client.app.state.cache  # type: ignore[attr-defined]
    scope = user_version_scope(root_account.user_id)
    before = client.portal.call(cache.get_version, scope)
    body = _turn(
        client,
        [
            tool_call_result("trash", {"action": "delete", "path": "/Desk"}),
            text_result("Waiting."),
        ],
    )
    assert len(body["pending_approvals"]) == 1
    assert client.portal.call(cache.get_version, scope) == before


# --- re-review: lock order, bounded waits, fail closed ---------------------------------------


def test_an_approved_move_takes_the_tree_lock_before_any_row_lock(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.module.knowledge.repository.file_repository import FileRepository
    from app.module.knowledge.repository.folder_repository import FolderRepository
    from app.module.knowledge.repository.ingest_job_repository import IngestJobRepository

    events: list[str] = []
    tree = IngestJobRepository.try_lock_tree_exclusive
    files = FileRepository.list_current_for_update
    folders = FolderRepository.list_for_update

    async def tree_lock(self: IngestJobRepository, **kwargs: Any) -> bool:
        events.append("tree")
        return await tree(self, **kwargs)

    async def file_rows(self: FileRepository, **kwargs: Any) -> Any:
        events.append("rows")
        return await files(self, **kwargs)

    async def folder_rows(self: FolderRepository, paths: Any) -> Any:
        events.append("rows")
        return await folders(self, paths)

    monkeypatch.setattr(IngestJobRepository, "try_lock_tree_exclusive", tree_lock)
    monkeypatch.setattr(FileRepository, "list_current_for_update", file_rows)
    monkeypatch.setattr(FolderRepository, "list_for_update", folder_rows)
    _text(client, "/Inbox/a.md")
    _ask(client, ask_before_move=True)
    body = _turn(
        client,
        [
            tool_call_result("move_file_directory", {"from_path": "/Inbox", "to_path": "/Box"}),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    events.clear()
    assert _approve(client, approval["id"])["status"] == "ok"
    assert "rows" in events and events[0] == "tree", events


def test_a_move_reports_busy_instead_of_waiting_for_a_long_enqueue(
    client: TestClient,
    owner_engine: Engine,
    root_account: UserClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.module.knowledge.service import file_service

    monkeypatch.setattr(file_service, "MOVE_TREE_LOCK_TIMEOUT_SECONDS", 0.3)
    file_id = _text(client, "/Old/b.md")
    with owner_engine.connect() as holder:
        # A long copy into the archive holds the tree lock shared.
        holder.execute(
            text("SELECT pg_advisory_xact_lock_shared(hashtext(:scope), hashtext(:key))"),
            {"scope": "apsor.file_tree_move", "key": str(root_account.user_id)},
        )
        moved = client.post(f"/api/v1/files/{file_id}/move", json={"path": "/New/b.md"})
        assert moved.status_code == 409 and moved.json()["error"] == "move_busy"
        assert _move(client, "/Old", "/New")["error_code"] == "move_busy"
        # Other enqueues are not stuck behind the refused move.
        _queue_text(client, "/Else/c.md")
        holder.rollback()
    assert (
        client.post(f"/api/v1/files/{file_id}/move", json={"path": "/New/b.md"}).status_code == 200
    )


def test_a_job_fenced_by_a_move_is_not_retryable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.module.knowledge.service.file_service import FileService

    async def no_check(self: FileService, **_kwargs: Any) -> None:
        return None

    _text(client, "/Old/b.md")
    job_id = _queue_text(client, "/New/b.md")
    monkeypatch.setattr(FileService, "refuse_busy_move", no_check)
    assert _move(client, "/Old/b.md", "/New/b.md")["status"] == "ok"
    _drain(client)
    assert _job(client, job_id)["error_code"] == "ingest_target_changed"
    retried = client.post(f"/api/v1/files/ingest-jobs/{job_id}/retry")
    assert retried.status_code == 409 and retried.json()["error"] == "ingest_job_not_retryable"
    assert "moved" in retried.json()["detail"]


def test_the_access_check_fails_closed() -> None:
    from app.module.knowledge.exception.domain_error import FileMoveRefusedError

    class _Mover:
        def __init__(self, error: Exception) -> None:
            self.error = error

        async def preview(self, from_path: str, to_path: str, **_kwargs: Any) -> Any:
            raise self.error

    def registry(error: Exception) -> AgentToolRegistry:
        @asynccontextmanager
        async def scope() -> Any:
            yield SimpleNamespace(mover=_Mover(error))

        return AgentToolRegistry(scope)

    arguments = {"from_path": "/a.md", "to_path": "/b.md"}
    unexpected = registry(RuntimeError("database went away"))
    assert asyncio.run(unexpected.call_needs_approval("move_file_directory", arguments)) is True
    refused = registry(FileMoveRefusedError("move_source_missing", "Nothing is at /a.md."))
    assert asyncio.run(refused.call_needs_approval("move_file_directory", arguments)) is False
