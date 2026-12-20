"""Read-only file/folder sharing, the account directory, and folder ZIP downloads."""

import io
import zipfile
from collections.abc import Callable

from sqlalchemy import Engine, text

from tests.conftest import UserClient, rls_connection
from tests.helpers import create_text

SHARES = "/api/v1/shares"
SHARED = "/api/v1/shared-with-me"


def _share(owner: UserClient, recipient: UserClient, **item: object) -> dict[str, object]:
    response = owner.client.post(
        SHARES,
        json={**item, "recipient_user_id": recipient.user_id},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _folder(client_: UserClient, path: str) -> None:
    response = client_.client.post("/api/v1/folders", json={"path": path})
    assert response.status_code == 201, response.text


def test_user_search_is_minimal_excludes_self_and_disabled(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice", display_name="Alice A")
    bob = user_client_factory("bobby", display_name="Bob Builder")
    carol = user_client_factory("bobcat", display_name="Carol")

    found = alice.client.get("/api/v1/users/search", params={"q": "bob"})
    assert found.status_code == 200, found.text
    body = found.json()
    usernames = [entry["username"] for entry in body["accounts"]]
    assert usernames == ["bobby", "bobcat"]
    for entry in body["accounts"]:
        assert set(entry) == {"user_id", "username", "display_name"}

    # The caller never finds themselves.
    me = alice.client.get("/api/v1/users/search", params={"q": "alice"})
    assert me.json()["accounts"] == []

    # Wildcards are literal, and short queries are rejected.
    assert alice.client.get("/api/v1/users/search", params={"q": "%%"}).json()["accounts"] == []
    short = alice.client.get("/api/v1/users/search", params={"q": "b"})
    assert short.status_code == 422
    assert short.json()["error"] == "invalid_directory_query"

    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE app_user SET is_active = false, disabled_at = now() WHERE id = :id"),
            {"id": carol.user_id},
        )
    after = alice.client.get("/api/v1/users/search", params={"q": "bob"})
    assert [entry["user_id"] for entry in after.json()["accounts"]] == [bob.user_id]


def test_file_share_is_read_only_scoped_and_revocable(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    carol = user_client_factory("carol")
    shared = create_text(alice.client, "/private/shared.md", "sharing-marker shared body")
    hidden = create_text(alice.client, "/private/hidden.md", "sharing-marker hidden body")

    share = _share(alice, bob, file_id=shared["id"])
    assert share["permission"] == "read"
    assert share["recipient"]["username"] == "bob"
    # Granting again is idempotent.
    again = _share(alice, bob, file_id=shared["id"])
    assert again["id"] == share["id"]

    # Self-shares and unknown recipients are rejected.
    self_share = alice.client.post(
        SHARES, json={"file_id": shared["id"], "recipient_user_id": alice.user_id}
    )
    assert self_share.status_code == 422
    assert self_share.json()["error"] == "share_recipient_invalid"
    # Bob cannot share Alice's file onward.
    onward = bob.client.post(
        SHARES, json={"file_id": shared["id"], "recipient_user_id": carol.user_id}
    )
    assert onward.status_code == 404

    items = bob.client.get(SHARED).json()["items"]
    assert len(items) == 1
    assert items[0]["name"] == "shared.md"
    assert items[0]["owner"] == {
        "user_id": alice.user_id,
        "username": "alice",
        "display_name": "Member 1",
    }
    share_id = items[0]["share_id"]

    listing = bob.client.get(f"{SHARED}/{share_id}/paths").json()
    assert [entry["file_name"] for entry in listing["files"]] == ["shared.md"]
    assert listing["files"][0]["path"] == "/shared.md"

    download = bob.client.get(f"{SHARED}/{share_id}/files/{shared['id']}/download")
    assert download.status_code == 200
    assert download.content == b"sharing-marker shared body"

    # Another file of the owner is never reachable through the share.
    other = bob.client.get(f"{SHARED}/{share_id}/files/{hidden['id']}/download")
    assert other.status_code == 404
    # Ordinary archive routes stay owner-only for the recipient.
    assert bob.client.get(f"/api/v1/files/{shared['id']}").status_code == 404
    assert bob.client.get(f"/api/v1/files/{shared['id']}/download").status_code == 404
    rename = bob.client.post(
        f"/api/v1/files/{shared['id']}/rename", json={"file_name": "stolen.md"}
    )
    assert rename.status_code == 404
    assert bob.client.delete(f"/api/v1/files/{shared['id']}").status_code == 404
    assert bob.client.get("/api/v1/paths", params={"path": "/"}).json()["files"] == []
    search = bob.client.get(
        "/api/v1/search", params={"query": "sharing-marker", "result_number": 10}
    )
    # Search finds the shared file (marked shared), never the owner's other file.
    hits = search.json()["file_results"]
    assert [hit["file_id"] for hit in hits] == [shared["id"]]
    assert hits[0]["shared"]["owner"]["username"] == "alice"

    # A non-recipient sees nothing and cannot use the share id.
    assert carol.client.get(SHARED).json()["items"] == []
    assert carol.client.get(f"{SHARED}/{share_id}/paths").status_code == 404
    denied = carol.client.get(f"{SHARED}/{share_id}/files/{shared['id']}/download")
    assert denied.status_code == 404

    # The recipient cannot revoke; the owner can, and access ends at once.
    assert bob.client.delete(f"{SHARES}/{share_id}").status_code == 404
    owner_list = alice.client.get(SHARES, params={"file_id": shared["id"]}).json()
    assert [entry["id"] for entry in owner_list["shares"]] == [share_id]
    assert alice.client.delete(f"{SHARES}/{share_id}").status_code == 204
    assert bob.client.get(SHARED).json()["items"] == []
    revoked = bob.client.get(f"{SHARED}/{share_id}/files/{shared['id']}/download")
    assert revoked.status_code == 404


def test_file_share_follows_new_versions_and_hides_deleted_files(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    original = create_text(alice.client, "/notes/plan.md", "version one")
    _share(alice, bob, file_id=original["id"])

    updated = alice.client.put(
        f"/api/v1/files/{original['id']}/content",
        json={"content": "version two", "expected_version": 1},
    )
    assert updated.status_code == 200, updated.text
    new_id = updated.json()["id"]
    assert new_id != original["id"]

    items = bob.client.get(SHARED).json()["items"]
    assert items[0]["file"]["file_id"] == new_id
    share_id = items[0]["share_id"]
    body = bob.client.get(f"{SHARED}/{share_id}/files/{new_id}/download").content
    assert body == b"version two"
    stale = bob.client.get(f"{SHARED}/{share_id}/files/{original['id']}/download")
    assert stale.status_code == 404

    assert alice.client.delete(f"/api/v1/files/{new_id}").status_code == 204
    assert bob.client.get(SHARED).json()["items"] == []


def test_folder_share_uses_relative_paths_and_follows_renames(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    inside = create_text(alice.client, "/Private/trip/day1/notes.md", "day one")
    top = create_text(alice.client, "/Private/trip/summary.md", "summary")
    outside = create_text(alice.client, "/Private/secret.md", "not shared")
    _folder(alice, "/Private/trip/empty")
    # A sibling whose name shares the prefix must stay hidden.
    sibling = create_text(alice.client, "/Private/trip-2/other.md", "sibling")

    _share(alice, bob, folder_path="/Private/trip")
    items = bob.client.get(SHARED).json()["items"]
    assert [(item["item_kind"], item["name"]) for item in items] == [("folder", "trip")]
    share_id = items[0]["share_id"]

    root = bob.client.get(f"{SHARED}/{share_id}/paths", params={"path": "/"}).json()
    assert root["path"] == "/"
    assert [entry["path"] for entry in root["directories"]] == ["/day1", "/empty"]
    assert [entry["path"] for entry in root["files"]] == ["/summary.md"]
    # The owner's parent folder names never reach the recipient.
    assert "Private" not in str(root)

    day1 = bob.client.get(f"{SHARED}/{share_id}/paths", params={"path": "/day1"}).json()
    assert [entry["file_id"] for entry in day1["files"]] == [inside["id"]]
    escape = bob.client.get(f"{SHARED}/{share_id}/paths", params={"path": "/../"})
    assert escape.status_code == 422

    for file_id in (outside["id"], sibling["id"]):
        response = bob.client.get(f"{SHARED}/{share_id}/files/{file_id}/download")
        assert response.status_code == 404

    archive = bob.client.get(f"{SHARED}/{share_id}/download", params={"path": "/"})
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/zip"
    members = zipfile.ZipFile(io.BytesIO(archive.content))
    assert sorted(members.namelist()) == [
        "trip/",
        "trip/day1/",
        "trip/day1/notes.md",
        "trip/empty/",
        "trip/summary.md",
    ]
    assert members.read("trip/summary.md") == b"summary"

    # Renaming the folder keeps the share attached through the trigger.
    renamed = alice.client.post(
        "/api/v1/folders/rename", json={"path": "/Private/trip", "new_name": "journey"}
    )
    assert renamed.status_code == 200, renamed.text
    after = bob.client.get(f"{SHARED}/{share_id}/paths").json()
    assert after["name"] == "journey"
    assert [entry["file_id"] for entry in after["files"]] == [top["id"]]

    # Deleting the folder removes the share.
    deleted = alice.client.post(
        "/api/v1/files/batch-delete", json={"folder_paths": ["/Private/journey"]}
    )
    assert deleted.status_code == 200, deleted.text
    assert bob.client.get(SHARED).json()["items"] == []


def test_share_policies_need_the_scope_and_never_allow_writes(
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/a/shared.md", "shared")
    create_text(alice.client, "/a/private.md", "private")
    _share(alice, bob, file_id=shared["id"])

    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        unscoped = connection.execute(
            text("SELECT count(*) FROM file WHERE user_id = :owner"), {"owner": alice.user_id}
        ).scalar_one()
        assert unscoped == 0
        connection.execute(text("SELECT set_config('app.share_scope', 'recipient', true)"))
        visible = (
            connection.execute(
                text("SELECT id FROM file WHERE user_id = :owner"), {"owner": alice.user_id}
            )
            .scalars()
            .all()
        )
        assert visible == [shared["id"]]
        # Only the shared file's chunks are readable (shared search).
        chunk_sources = (
            connection.execute(
                text("SELECT DISTINCT source_id FROM chunk WHERE user_id = :owner"),
                {"owner": alice.user_id},
            )
            .scalars()
            .all()
        )
        assert chunk_sources == [shared["id"]]
        changed = connection.execute(
            text("UPDATE file SET file_name = 'x.md' WHERE id = :id"), {"id": shared["id"]}
        ).rowcount
        assert changed == 0
        removed = connection.execute(
            text("DELETE FROM file_share WHERE user_id = :owner"), {"owner": alice.user_id}
        ).rowcount
        assert removed == 0

    # A third account with the scope marker still sees nothing.
    carol = user_client_factory("carol")
    with rls_connection(owner_engine, user_id=carol.user_id, role="user") as connection:
        connection.execute(text("SELECT set_config('app.share_scope', 'recipient', true)"))
        assert connection.execute(text("SELECT count(*) FROM file")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM file_share")).scalar_one() == 0


def test_copy_shared_items_into_own_archive_queues_jobs(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    single = create_text(alice.client, "/docs/readme.md", "readme")
    create_text(alice.client, "/docs/sub/deep.md", "deep")
    file_share = _share(alice, bob, file_id=single["id"])
    folder_share = _share(alice, bob, folder_path="/docs")

    copied = bob.client.post(
        f"{SHARED}/{file_share['id']}/copy",
        json={"file_id": single["id"], "target_path": "/mine/readme (copy).md"},
    )
    assert copied.status_code == 202, copied.text
    assert len(copied.json()["job_ids"]) == 1

    wrong_ext = bob.client.post(
        f"{SHARED}/{file_share['id']}/copy",
        json={"file_id": single["id"], "target_path": "/mine/readme.txt"},
    )
    assert wrong_ext.status_code == 422

    tree = bob.client.post(
        f"{SHARED}/{folder_share['id']}/copy",
        json={"path": "/", "target_path": "/mine/docs"},
    )
    assert tree.status_code == 202, tree.text
    assert tree.json()["folders_created"] == 2
    assert len(tree.json()["job_ids"]) == 2

    jobs = bob.client.get("/api/v1/files/ingest-jobs").json()["jobs"]
    assert sorted(job["path"] for job in jobs) == [
        "/mine/docs/readme.md",
        "/mine/docs/sub/deep.md",
        "/mine/readme (copy).md",
    ]
    # The copy lands only in Bob's archive; Alice's jobs are untouched.
    assert alice.client.get("/api/v1/files/ingest-jobs").json()["jobs"] == []
    occupied = bob.client.post(
        f"{SHARED}/{folder_share['id']}/copy",
        json={"path": "/", "target_path": "/mine/docs"},
    )
    assert occupied.status_code == 409


def test_owner_folder_zip_and_own_copy_and_rename(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    note = create_text(alice.client, "/box/a.md", "alpha")
    create_text(alice.client, "/box/inner/b.md", "beta")

    archive = alice.client.get("/api/v1/folders/download", params={"path": "/box"})
    assert archive.status_code == 200
    assert "box.zip" in archive.headers["content-disposition"]
    members = zipfile.ZipFile(io.BytesIO(archive.content))
    assert members.read("box/inner/b.md") == b"beta"
    missing = alice.client.get("/api/v1/folders/download", params={"path": "/nope"})
    assert missing.status_code == 404

    copy = alice.client.post(f"/api/v1/files/{note['id']}/copy", json={"path": "/box/a (copy).md"})
    assert copy.status_code == 201, copy.text
    renamed = alice.client.post(
        f"/api/v1/files/{note['id']}/rename", json={"file_name": "renamed.md"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["raw_file_path"] == "/box/renamed.md"
    folder_copy = alice.client.post(
        "/api/v1/folders/copy", json={"path": "/box", "target_path": "/box (copy)"}
    )
    assert folder_copy.status_code == 201, folder_copy.text
