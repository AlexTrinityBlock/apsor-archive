"""Folder rename, move, copy, and recursive delete through the public API."""

import base64
import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.knowledge.service import file_service
from tests.conftest import UserClient
from tests.helpers import create_text

# A 1x1 blue PNG; the upload path must preserve these exact bytes in a copy.
BLUE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

# The existing router exposes the deleteLibrarySelection operation here.
DELETE_SELECTION_URL = "/api/v1/files/batch-delete"


def _create_folder(client: TestClient, path: str) -> None:
    response = client.post("/api/v1/folders", json={"path": path})
    assert response.status_code == 201, response.text


def _listing(client: TestClient, path: str, *, depth: int = 1) -> dict[str, Any]:
    response = client.get(
        "/api/v1/paths",
        params={"path": path, "path_depth": depth},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _file_ids(listing: dict[str, Any]) -> set[int]:
    return {int(item["file_id"]) for item in listing["files"]}


def _upload(
    client: TestClient,
    path: str,
    data: bytes,
    content_type: str,
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, content_type)},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _chunks(client: TestClient, file_id: int) -> list[dict[str, Any]]:
    detail = client.get(f"/api/v1/files/{file_id}")
    assert detail.status_code == 200, detail.text
    total = int(detail.json()["total_chunks"])
    by_number: dict[int, dict[str, Any]] = {}
    # One read returns at most 51 windows (chunk ± 25), so page through.
    for center in range(1, total + 1, 26):
        response = client.get(
            f"/api/v1/files/{file_id}/chunks/{center}",
            params={"chunk_range": 25},
        )
        assert response.status_code == 200, response.text
        by_number.update({int(item["chunk"]): item for item in response.json()["chunks"]})
    assert sorted(by_number) == list(range(1, total + 1))
    return [by_number[number] for number in sorted(by_number)]


def _content(client: TestClient, file_id: int) -> bytes:
    response = client.get(f"/api/v1/files/{file_id}/content")
    assert response.status_code == 200, response.text
    return response.content


def _search_file_ids(client: TestClient, query: str) -> set[int]:
    response = client.get(
        "/api/v1/search",
        params={"query": query, "result_number": 10},
    )
    assert response.status_code == 200, response.text
    return {int(item["file_id"]) for item in response.json()["file_results"]}


def test_folder_rename_updates_subtree_files_and_conflicts(client: TestClient) -> None:
    """Rename moves the whole subtree and its current leaves, preserving file identity."""
    _create_folder(client, "/projects/alpha")
    _create_folder(client, "/projects/alpha/child")
    _create_folder(client, "/projects/alpha/empty")
    first = create_text(client, "/projects/alpha/plan.md", "Alpha plan. " * 40)
    second = create_text(
        client,
        "/projects/alpha/child/notes.md",
        "Alpha child notes. " * 40,
    )
    first_id = int(first["id"])
    second_id = int(second["id"])
    first_chunks = _chunks(client, first_id)

    response = client.post(
        "/api/v1/folders/rename",
        json={"path": "/projects/alpha", "new_name": "beta"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["folder"].pop("id"), int)
    assert body["folder"] == {
        "path": "/projects/beta",
        "name": "beta",
        "depth": 2,
        "system_role": None,
    }
    assert body["affected_folders"] == 3
    assert body["affected_files"] == 2

    projects = _listing(client, "/projects")
    assert {item["path"] for item in projects["directories"]} == {"/projects/beta"}
    assert projects["files"] == []

    beta = _listing(client, "/projects/beta")
    assert {item["path"] for item in beta["directories"]} == {
        "/projects/beta/child",
        "/projects/beta/empty",
    }
    assert _file_ids(beta) == {first_id}

    child = _listing(client, "/projects/beta/child")
    assert _file_ids(child) == {second_id}

    # Identity, version, chunks, and the final file name survive the rename.
    first_detail = client.get(f"/api/v1/files/{first_id}")
    assert first_detail.status_code == 200
    first_body = first_detail.json()
    assert first_body["raw_file_path"] == "/projects/beta/plan.md"
    assert first_body["file_name"] == "plan.md"
    assert first_body["version"] == first["version"]
    assert first_body["total_chunks"] == first["total_chunks"]
    assert _chunks(client, first_id) == first_chunks

    second_detail = client.get(f"/api/v1/files/{second_id}")
    assert second_detail.status_code == 200
    assert second_detail.json()["raw_file_path"] == "/projects/beta/child/notes.md"

    # The old paths are gone from the tree, including the former child path.
    assert client.get("/api/v1/paths", params={"path": "/projects/alpha"}).status_code == 404
    assert (
        client.get("/api/v1/paths", params={"path": "/projects/alpha/child"}).status_code
        == 404
    )

    # Renaming onto an existing sibling folder is a stable conflict.
    _create_folder(client, "/projects/gamma")
    conflict = client.post(
        "/api/v1/folders/rename",
        json={"path": "/projects/beta", "new_name": "gamma"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "tree_path_conflict"

    # The root itself can never be renamed.
    root = client.post(
        "/api/v1/folders/rename",
        json={"path": "/", "new_name": "root"},
    )
    assert root.status_code == 422
    assert root.json()["error"] == "invalid_path"

    # Failed operations leave the successful rename untouched.
    assert _file_ids(_listing(client, "/projects/beta")) == {first_id}
    assert _file_ids(_listing(client, "/projects/beta/child")) == {second_id}


def test_folder_move_rejects_descendant_and_keeps_file_identity(client: TestClient) -> None:
    """Move relocates the subtree and leaves file rows, versions, and chunks untouched."""
    _create_folder(client, "/projects/beta")
    _create_folder(client, "/projects/beta/child")
    _create_folder(client, "/projects/beta/empty")
    first = create_text(client, "/projects/beta/plan.md", "Move plan. " * 60)
    second = create_text(client, "/projects/beta/child/notes.md", "Move child. " * 60)
    first_id = int(first["id"])
    second_id = int(second["id"])
    first_chunks = _chunks(client, first_id)
    second_chunks = _chunks(client, second_id)

    response = client.post(
        "/api/v1/folders/move",
        json={"path": "/projects/beta", "target_path": "/archive/2026/beta"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["folder"].pop("id"), int)
    assert body["folder"] == {
        "path": "/archive/2026/beta",
        "name": "beta",
        "depth": 3,
        "system_role": None,
    }
    assert body["affected_folders"] == 3
    assert body["affected_files"] == 2

    # Missing destination ancestors are created as real folder rows.
    archive = _listing(client, "/archive")
    assert {item["path"] for item in archive["directories"]} == {"/archive/2026"}
    year = _listing(client, "/archive/2026")
    assert {item["path"] for item in year["directories"]} == {"/archive/2026/beta"}

    moved = _listing(client, "/archive/2026/beta")
    assert {item["path"] for item in moved["directories"]} == {
        "/archive/2026/beta/child",
        "/archive/2026/beta/empty",
    }
    assert _file_ids(moved) == {first_id}
    assert _file_ids(_listing(client, "/archive/2026/beta/child")) == {second_id}
    empty = next(
        item for item in moved["directories"] if item["path"] == "/archive/2026/beta/empty"
    )
    assert empty["depth"] == 4

    first_detail = client.get(f"/api/v1/files/{first_id}")
    assert first_detail.status_code == 200
    first_body = first_detail.json()
    assert first_body["raw_file_path"] == "/archive/2026/beta/plan.md"
    assert first_body["version"] == first["version"]
    assert first_body["total_chunks"] == first["total_chunks"]
    assert _chunks(client, first_id) == first_chunks

    second_detail = client.get(f"/api/v1/files/{second_id}")
    assert second_detail.status_code == 200
    assert second_detail.json()["raw_file_path"] == "/archive/2026/beta/child/notes.md"
    assert second_detail.json()["version"] == second["version"]
    assert _chunks(client, second_id) == second_chunks

    # Moving a folder onto its own current path is an explicit no-op.
    no_op = client.post(
        "/api/v1/folders/move",
        json={"path": "/archive/2026/beta", "target_path": "/archive/2026/beta"},
    )
    assert no_op.status_code == 200
    assert no_op.json()["affected_folders"] == 0
    assert no_op.json()["affected_files"] == 0

    # A destination inside the moved subtree would make the tree its own parent.
    inside = client.post(
        "/api/v1/folders/move",
        json={
            "path": "/archive/2026/beta",
            "target_path": "/archive/2026/beta/child/moved",
        },
    )
    assert inside.status_code == 422
    assert inside.json()["error"] == "invalid_path"

    # An existing destination folder is a conflict, not an overwrite.
    _create_folder(client, "/archive/2026/occupied")
    conflict = client.post(
        "/api/v1/folders/move",
        json={"path": "/archive/2026/beta", "target_path": "/archive/2026/occupied"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "tree_path_conflict"

    # The rejected operations leave the original move intact.
    assert _file_ids(_listing(client, "/archive/2026/beta")) == {first_id}
    assert _file_ids(_listing(client, "/archive/2026/beta/child")) == {second_id}


def test_folder_copy_clones_tree_originals_and_chunks(client: TestClient) -> None:
    """Copy recreates folders, empty folders, originals, and chunk rows at new ids."""
    _create_folder(client, "/projects/beta")
    _create_folder(client, "/projects/beta/nested")
    _create_folder(client, "/projects/beta/empty")
    text_content = "Cloned retrieval notes. " * 400
    source_text = create_text(client, "/projects/beta/notes.md", text_content)
    source_binary = _upload(
        client,
        "/projects/beta/nested/pixel.png",
        BLUE_PNG,
        "image/png",
    )
    source_text_id = int(source_text["id"])
    source_binary_id = int(source_binary["id"])
    source_ids = {source_text_id, source_binary_id}
    assert int(source_text["total_chunks"]) >= 2

    source_chunks = {file_id: _chunks(client, file_id) for file_id in source_ids}
    source_bytes = {file_id: _content(client, file_id) for file_id in source_ids}

    response = client.post(
        "/api/v1/folders/copy",
        json={"path": "/projects/beta", "target_path": "/backup/beta-copy"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body["folder"].pop("id"), int)
    assert body["folder"] == {
        "path": "/backup/beta-copy",
        "name": "beta-copy",
        "depth": 2,
        "system_role": None,
    }
    assert body["affected_folders"] == 3
    assert body["affected_files"] == 2

    backup = _listing(client, "/backup")
    assert {item["path"] for item in backup["directories"]} == {"/backup/beta-copy"}
    copy_root = _listing(client, "/backup/beta-copy")
    assert {item["path"] for item in copy_root["directories"]} == {
        "/backup/beta-copy/nested",
        "/backup/beta-copy/empty",
    }
    assert {item["file_name"] for item in copy_root["files"]} == {"notes.md"}
    copy_nested = _listing(client, "/backup/beta-copy/nested")
    assert {item["file_name"] for item in copy_nested["files"]} == {"pixel.png"}

    # The empty source folder is a real folder row in the copied tree.
    copied_empty = _listing(client, "/backup/beta-copy/empty")
    assert copied_empty["directories"] == []
    assert copied_empty["files"] == []

    copied_ids: dict[str, int] = {}
    for item in [*copy_root["files"], *copy_nested["files"]]:
        copied_ids[str(item["file_name"])] = int(item["file_id"])
    assert set(copied_ids) == {"notes.md", "pixel.png"}
    assert set(copied_ids.values()).isdisjoint(source_ids)

    source_by_name = {"notes.md": source_text_id, "pixel.png": source_binary_id}
    expected_paths = {
        "notes.md": "/backup/beta-copy/notes.md",
        "pixel.png": "/backup/beta-copy/nested/pixel.png",
    }
    for name, copied_id in copied_ids.items():
        source_id = source_by_name[name]
        copied_detail = client.get(f"/api/v1/files/{copied_id}")
        assert copied_detail.status_code == 200, copied_detail.text
        copied_body = copied_detail.json()
        assert copied_body["raw_file_path"] == expected_paths[name]
        assert copied_body["version"] == 1
        assert copied_body["supersedes_file_id"] is None
        assert copied_body["has_original"] is True
        assert copied_body["total_chunks"] == len(source_chunks[source_id])
        assert _content(client, copied_id) == source_bytes[source_id]
        assert _chunks(client, copied_id) == source_chunks[source_id]

    # Copying never mutates the source tree, its ids, bytes, or chunks.
    assert _file_ids(_listing(client, "/projects/beta")) == {source_text_id}
    assert _file_ids(_listing(client, "/projects/beta/nested")) == {source_binary_id}
    for source_id in source_ids:
        assert _content(client, source_id) == source_bytes[source_id]
        assert _chunks(client, source_id) == source_chunks[source_id]


def test_folder_copy_rejects_collision_inside_self_and_oversize(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copy fails closed on occupied targets, self-nesting, and the size guard."""
    _create_folder(client, "/copy-source/report")
    _create_folder(client, "/copy-source/report/child")
    first = create_text(client, "/copy-source/report/one.md", "Copy guard one. " * 30)
    second = create_text(
        client,
        "/copy-source/report/child/two.md",
        "Copy guard two. " * 30,
    )
    first_id = int(first["id"])
    second_id = int(second["id"])

    # An existing folder at the destination is a conflict.
    _create_folder(client, "/copy-target/report")
    collision = client.post(
        "/api/v1/folders/copy",
        json={"path": "/copy-source/report", "target_path": "/copy-target/report"},
    )
    assert collision.status_code == 409
    assert collision.json()["error"] == "tree_path_conflict"
    assert client.get("/api/v1/paths", params={"path": "/copy-target/report"}).status_code == 200

    # A current file occupying the destination folder path is also a conflict.
    create_text(client, "/copy-target/reserved.md", "Reserved copy target.")
    file_collision = client.post(
        "/api/v1/folders/copy",
        json={"path": "/copy-source/report", "target_path": "/copy-target/reserved.md"},
    )
    assert file_collision.status_code == 409
    assert file_collision.json()["error"] == "tree_path_conflict"

    # A copy destination below the source would recursively contain itself.
    inside = client.post(
        "/api/v1/folders/copy",
        json={
            "path": "/copy-source/report",
            "target_path": "/copy-source/report/child/inside",
        },
    )
    assert inside.status_code == 422
    assert inside.json()["error"] == "invalid_path"

    # The file-count guard rejects before creating any folder or file row.
    monkeypatch.setattr(file_service, "FOLDER_COPY_MAX_FILES", 1)
    oversize = client.post(
        "/api/v1/folders/copy",
        json={"path": "/copy-source/report", "target_path": "/copy-target/too-large"},
    )
    assert oversize.status_code == 422
    assert oversize.json()["error"] == "folder_copy_too_large"
    assert client.get("/api/v1/paths", params={"path": "/copy-target/too-large"}).status_code == 404
    target = _listing(client, "/copy-target")
    assert {item["path"] for item in target["directories"]} == {"/copy-target/report"}
    assert {item["file_name"] for item in target["files"]} == {"reserved.md"}

    # The source remains complete after every rejected operation.
    assert _file_ids(_listing(client, "/copy-source/report")) == {first_id}
    assert _file_ids(_listing(client, "/copy-source/report/child")) == {second_id}


def test_folder_copy_promotes_legacy_text_only_original(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    """A copied legacy chunk-only file gains a readable stored original."""
    _create_folder(client, "/legacy/source")
    content = "Windmill brake maintenance notes for the legacy archive."
    created = create_text(client, "/legacy/source/legacy-note.md", content)
    file_id = int(created["id"])
    chunks = _chunks(client, file_id)
    assert _content(client, file_id) == content.encode("utf-8")

    # Simulate a legacy row written before originals were mandatory.
    with owner_engine.begin() as connection:
        updated = connection.execute(
            text(
                "UPDATE file SET storage_key = NULL, storage_backend = NULL "
                "WHERE id = :file_id"
            ),
            {"file_id": file_id},
        )
        assert updated.rowcount == 1

    legacy = client.get(f"/api/v1/files/{file_id}")
    assert legacy.status_code == 200
    assert legacy.json()["has_original"] is False
    unavailable = client.get(f"/api/v1/files/{file_id}/content")
    assert unavailable.status_code == 404
    assert unavailable.json()["error"] == "file_content_unavailable"

    response = client.post(
        "/api/v1/folders/copy",
        json={"path": "/legacy/source", "target_path": "/legacy/copied"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["affected_folders"] == 1
    assert body["affected_files"] == 1

    copied_listing = _listing(client, "/legacy/copied")
    assert len(copied_listing["files"]) == 1
    copied_id = int(copied_listing["files"][0]["file_id"])
    assert copied_id != file_id

    copied = client.get(f"/api/v1/files/{copied_id}")
    assert copied.status_code == 200
    copied_body = copied.json()
    assert copied_body["has_original"] is True
    assert copied_body["total_chunks"] == len(chunks)
    assert _content(client, copied_id).decode("utf-8") == content
    assert _chunks(client, copied_id) == chunks

    # Promotion is confined to the copy; the source row stays legacy.
    assert client.get(f"/api/v1/files/{file_id}").json()["has_original"] is False
    assert client.get(f"/api/v1/files/{file_id}/content").status_code == 404


def test_folder_delete_recurses_soft_deletes_and_retains_originals(
    client: TestClient,
) -> None:
    """Selecting a folder soft-deletes its current files, removes its rows, and hides hits."""
    _create_folder(client, "/trash/target")
    _create_folder(client, "/trash/target/child")
    first_content = "Airship maintenance log. " * 40
    second_content = "Airship archive record. " * 40
    first = create_text(client, "/trash/target/one.md", first_content)
    second = create_text(client, "/trash/target/child/two.md", second_content)
    keep_content = "Lighthouse keeper notes. " * 40
    keep = create_text(client, "/trash/keep.md", keep_content)
    first_id = int(first["id"])
    second_id = int(second["id"])
    keep_id = int(keep["id"])
    deleted_ids = {first_id, second_id}

    assert deleted_ids <= _search_file_ids(client, "airship")

    response = client.post(
        DELETE_SELECTION_URL,
        json={"folder_paths": ["/trash/target"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted_folder_paths"] == ["/trash/target"]
    assert body["deleted_folders"] == 2
    assert body["deleted_files"] == 2
    assert set(body["deleted_file_ids"]) == deleted_ids

    # Folder rows are hard-deleted for the selected subtree.
    assert client.get("/api/v1/paths", params={"path": "/trash/target"}).status_code == 404
    assert (
        client.get("/api/v1/paths", params={"path": "/trash/target/child"}).status_code
        == 404
    )
    trash = _listing(client, "/trash")
    assert trash["directories"] == []
    assert _file_ids(trash) == {keep_id}

    # File rows stay as non-current history, and their original bytes remain readable.
    for file_id, expected_content in (
        (first_id, first_content),
        (second_id, second_content),
    ):
        detail = client.get(f"/api/v1/files/{file_id}")
        assert detail.status_code == 200
        detail_body = detail.json()
        assert detail_body["is_current"] is False
        assert detail_body["deleted_at"] is not None
        assert _content(client, file_id) == expected_content.encode("utf-8")
        window = client.get(
            f"/api/v1/files/{file_id}/chunks/1",
            params={"chunk_range": 1},
        )
        assert window.status_code == 200
        assert window.json()["chunks"]
        assert all(chunk["is_current"] is False for chunk in window.json()["chunks"])

    # Deleted files disappear from default search; another branch is unaffected.
    assert _search_file_ids(client, "airship").isdisjoint(deleted_ids)
    assert keep_id in _search_file_ids(client, "lighthouse")
    keep_detail = client.get(f"/api/v1/files/{keep_id}")
    assert keep_detail.status_code == 200
    assert keep_detail.json()["is_current"] is True
    assert _content(client, keep_id) == keep_content.encode("utf-8")


def test_move_and_copy_never_cross_accounts(
    user_client_factory: Callable[..., UserClient],
) -> None:
    """The Library's drag, cut, and paste operations stay inside one account.

    Another account can neither move nor copy someone else's file or folder,
    and a destination path in its own tree never reaches the owner's folder of
    the same name.
    """
    alice = user_client_factory("alice")
    bob = user_client_factory("bobby")
    _create_folder(alice.client, "/box/inner")
    note = create_text(alice.client, "/box/note.md", "Alice keeps this note. " * 40)
    note_id = int(note["id"])
    own = create_text(bob.client, "/desk/mine.md", "Bob writes his own note. " * 40)
    own_id = int(own["id"])

    # Moving or copying a file owned by another account is not found, never done.
    for operation in ("move", "copy"):
        response = bob.client.post(
            f"/api/v1/files/{note_id}/{operation}",
            json={"path": "/desk/taken.md"},
        )
        assert response.status_code == 404, response.text

    # The same holds for a folder subtree addressed by path.
    for operation in ("move", "copy"):
        response = bob.client.post(
            f"/api/v1/folders/{operation}",
            json={"path": "/box", "target_path": "/desk/box"},
        )
        assert response.status_code == 404, response.text
        assert response.json()["error"] == "path_not_found"

    # Bob's moves and copies into a path named like Alice's folder land in
    # Bob's own tree; Alice's folder of the same name is untouched.
    moved = bob.client.post(f"/api/v1/files/{own_id}/move", json={"path": "/box/mine.md"})
    assert moved.status_code == 200, moved.text
    assert int(moved.json()["id"]) == own_id
    copied = bob.client.post(
        "/api/v1/folders/copy",
        json={"path": "/box", "target_path": "/desk/box (copy)"},
    )
    assert copied.status_code == 201, copied.text
    folder_move = bob.client.post(
        "/api/v1/folders/move",
        json={"path": "/desk", "target_path": "/box/desk"},
    )
    assert folder_move.status_code == 200, folder_move.text

    alice_box = _listing(alice.client, "/box")
    assert _file_ids(alice_box) == {note_id}
    assert {item["path"] for item in alice_box["directories"]} == {"/box/inner"}
    bob_box = _listing(bob.client, "/box")
    assert _file_ids(bob_box) == {own_id}
    assert {item["path"] for item in bob_box["directories"]} == {"/box/desk"}

    # Alice's file kept its id and path; Bob still cannot read it.
    detail = alice.client.get(f"/api/v1/files/{note_id}")
    assert detail.status_code == 200
    assert detail.json()["raw_file_path"] == "/box/note.md"
    assert bob.client.get(f"/api/v1/files/{note_id}").status_code == 404

    # Alice can still move her own folder after Bob's attempts, and Bob's
    # folder of the same name stays where it is.
    relocated = alice.client.post(
        "/api/v1/folders/move",
        json={"path": "/box", "target_path": "/archive/box"},
    )
    assert relocated.status_code == 200, relocated.text
    assert relocated.json()["affected_files"] == 1
    assert _file_ids(_listing(bob.client, "/box")) == {own_id}


# --- system folders ---------------------------------------------------------------------------

SYSTEM_FOLDERS_MIGRATION = "alembic/versions/a4d8f2c6e1b3_system_folders.py"


def _chat_upload(client: TestClient, name: str = "pasted.md") -> dict[str, Any]:
    """One chat upload; the first creates the chat-upload system folder."""
    response = client.post(
        "/api/v1/files/chat-uploads",
        files={"file": (name, b"# Pasted\nFrom the chat.", "text/markdown")},
    )
    assert response.status_code == 202, response.text
    body: dict[str, Any] = response.json()
    return body


def _locked(response: Any, path: str) -> None:
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["status"] == 409 and body["error"] == "system_folder_locked"
    assert path in body["detail"]


def test_a_system_folder_is_never_renamed_moved_or_deleted(client: TestClient) -> None:
    upload = _chat_upload(client)
    client.portal.call(client.app.state.ingest_worker.process_job, upload["job_id"])  # type: ignore[attr-defined]
    _create_folder(client, "/Desk/inner")
    note = create_text(client, "/Desk/note.md", "A desk note.")
    root = _listing(client, "/")
    roles = {item["path"]: item["system_role"] for item in root["directories"]}
    assert roles == {"/Chat uploads": "chat_upload", "/Desk": None}

    _locked(
        client.post(
            "/api/v1/folders/rename", json={"path": "/Chat uploads", "new_name": "Mine"}
        ),
        "/Chat uploads",
    )
    for target in ("/Desk/Chat uploads", "/Desk", "/Elsewhere"):
        _locked(
            client.post(
                "/api/v1/folders/move",
                json={"path": "/Chat uploads", "target_path": target},
            ),
            "/Chat uploads",
        )
    # A selection that holds a system folder is refused whole: nothing moves.
    _locked(
        client.post(
            DELETE_SELECTION_URL,
            json={"folder_paths": ["/Desk", "/Chat uploads"], "file_ids": [note["id"]]},
        ),
        "/Chat uploads",
    )
    _locked(
        client.post(DELETE_SELECTION_URL, json={"folder_paths": ["/Chat uploads/"]}),
        "/Chat uploads",
    )
    assert _listing(client, "/") == root
    assert _file_ids(_listing(client, "/Chat uploads")) == {upload["file_id"]}

    # Moving into it is allowed, and what is inside stays manageable.
    into = client.post(
        "/api/v1/folders/move",
        json={"path": "/Desk/inner", "target_path": "/Chat uploads/inner"},
    )
    assert into.status_code == 200, into.text
    assert into.json()["folder"]["system_role"] is None
    moved = client.post(
        f"/api/v1/files/{note['id']}/move", json={"path": "/Chat uploads/note.md"}
    )
    assert moved.status_code == 200, moved.text
    renamed = client.post(
        "/api/v1/folders/rename", json={"path": "/Chat uploads/inner", "new_name": "kept"}
    )
    assert renamed.status_code == 200, renamed.text
    removed = client.post(
        DELETE_SELECTION_URL,
        json={"folder_paths": ["/Chat uploads/kept"], "file_ids": [upload["file_id"]]},
    )
    assert removed.status_code == 200, removed.text
    # A copy of a system folder is an ordinary folder.
    copied = client.post(
        "/api/v1/folders/copy",
        json={"path": "/Chat uploads", "target_path": "/Desk/Copy"},
    )
    assert copied.status_code == 201, copied.text
    assert copied.json()["folder"]["system_role"] is None
    chat = client.get("/api/v1/files/chat-uploads/folder").json()["folder"]
    assert chat["path"] == "/Chat uploads" and chat["system_role"] == "chat_upload"


def test_system_folders_stay_inside_their_account(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bobby")
    mine = _chat_upload(alice.client)
    _create_folder(bob.client, "/Chat uploads")
    # Bob's ordinary folder of the same name is his own and stays unlocked.
    renamed = bob.client.post(
        "/api/v1/folders/rename", json={"path": "/Chat uploads", "new_name": "Notes"}
    )
    assert renamed.status_code == 200, renamed.text
    assert bob.client.get("/api/v1/files/chat-uploads/folder").json() == {"folder": None}
    theirs = _chat_upload(bob.client)
    assert theirs["folder"]["id"] != mine["folder"]["id"]
    assert theirs["folder"]["path"] == "/Chat uploads"
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT user_id, path FROM folder WHERE system_role = 'chat_upload' "
                "ORDER BY user_id"
            )
        ).all()
    assert rows == [(alice.user_id, "/Chat uploads"), (bob.user_id, "/Chat uploads")]


def _load_system_folders_migration() -> Any:
    path = Path(__file__).resolve().parents[1] / SYSTEM_FOLDERS_MIGRATION
    spec = importlib.util.spec_from_file_location("system_folders_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(connection: Any, user_id: int) -> dict[str, Any]:
    folders = {
        row.path: (row.name, row.depth, row.parent_path, row.system_role)
        for row in connection.execute(
            text(
                "SELECT f.path, f.name, f.depth, p.path AS parent_path, f.system_role "
                "FROM folder f LEFT JOIN folder p ON p.id = f.parent_id "
                "WHERE f.user_id = :user_id"
            ),
            {"user_id": user_id},
        )
    }
    files = dict(
        connection.execute(
            text(
                "SELECT id, raw_file_path FROM file WHERE user_id = :user_id "
                "AND is_current AND deleted_at IS NULL"
            ),
            {"user_id": user_id},
        ).all()
    )
    return {"folders": folders, "files": files}


def test_the_migration_moves_chat_upload_folders_to_their_canonical_path(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bobby")
    # Alice: a localized chat-upload folder that was moved, an ordinary folder
    # at the canonical path (and one at its first numbered name), and an
    # ordinary root Downloads folder.
    a = create_text(alice.client, "/Old/聊天上傳/a.md", "Alpha.")
    b = create_text(alice.client, "/Old/聊天上傳/sub/b.md", "Beta.")
    x = create_text(alice.client, "/Chat uploads/x.md", "Ordinary.")
    _create_folder(alice.client, "/Chat uploads (1)")
    d = create_text(alice.client, "/Downloads/d.md", "Downloaded.")
    _create_folder(alice.client, "/Old/Downloads")
    queued = alice.client.post(
        "/api/v1/files/text/async", json={"path": "/Old/聊天上傳/q.md", "content": "Queued."}
    )
    assert queued.status_code == 202, queued.text
    shared = alice.client.post(
        "/api/v1/shares",
        json={"folder_path": "/Old/聊天上傳", "recipient_user_id": bob.user_id},
    )
    assert shared.status_code == 201, shared.text
    # Bob: his chat-upload folder sits inside an ordinary "/Chat uploads".
    c = create_text(bob.client, "/Chat uploads/聊天上传/c.md", "Gamma.")
    y = create_text(bob.client, "/Chat uploads/y.md", "Ordinary too.")

    module = _load_system_folders_migration()
    assert module.down_revision == "f2a7c4e9b1d3"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                connection.execute(
                    text(
                        "UPDATE folder SET system_role = 'chat_upload' WHERE path IN "
                        "('/Old/聊天上傳', '/Chat uploads/聊天上传')"
                    )
                )
                module.upgrade()

                mine = _tree(connection, alice.user_id)
                assert mine["files"] == {
                    a["id"]: "/Chat uploads/a.md",
                    b["id"]: "/Chat uploads/sub/b.md",
                    x["id"]: "/Chat uploads (2)/x.md",
                    d["id"]: "/Downloads/d.md",
                }
                assert mine["folders"]["/Chat uploads"] == (
                    "Chat uploads",
                    1,
                    None,
                    "chat_upload",
                )
                assert mine["folders"]["/Chat uploads/sub"] == (
                    "sub",
                    2,
                    "/Chat uploads",
                    None,
                )
                assert mine["folders"]["/Chat uploads (2)"][3] is None
                assert mine["folders"]["/Chat uploads (1)"][3] is None
                assert mine["folders"]["/Old"] == ("Old", 1, None, None)
                assert "/Old/聊天上傳" not in mine["folders"]
                # Only the root Downloads folder gains the role.
                assert mine["folders"]["/Downloads"][3] == "downloads"
                assert mine["folders"]["/Old/Downloads"][3] is None
                # A queued job and a folder share follow the moved folder.
                job_path = connection.execute(
                    text("SELECT path FROM file_ingest_job WHERE id = :id"),
                    {"id": queued.json()["id"]},
                ).scalar_one()
                assert job_path == "/Chat uploads/q.md"
                share_path = connection.execute(
                    text("SELECT folder_path FROM file_share WHERE user_id = :user_id"),
                    {"user_id": alice.user_id},
                ).scalar_one()
                assert share_path == "/Chat uploads"

                theirs = _tree(connection, bob.user_id)
                assert theirs["files"] == {
                    c["id"]: "/Chat uploads/c.md",
                    y["id"]: "/Chat uploads (1)/y.md",
                }
                assert theirs["folders"]["/Chat uploads"][3] == "chat_upload"
                assert theirs["folders"]["/Chat uploads (1)"] == (
                    "Chat uploads (1)",
                    1,
                    None,
                    None,
                )

                # Down keeps the paths and drops only the downloads role; up
                # again changes nothing more.
                module.downgrade()
                after_down = _tree(connection, alice.user_id)
                assert after_down["files"] == mine["files"]
                assert after_down["folders"]["/Downloads"][3] is None
                assert after_down["folders"]["/Chat uploads"][3] == "chat_upload"
                module.upgrade()
                assert _tree(connection, alice.user_id) == mine
                assert _tree(connection, bob.user_id) == theirs
        finally:
            transaction.rollback()
