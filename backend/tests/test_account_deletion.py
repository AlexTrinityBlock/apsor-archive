"""Root deletes a disabled account and its whole archive for good."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.auth.repository.account_deletion_repository import STORED_OBJECT_COLUMNS
from tests.conftest import OWNER_PASSWORD, UserClient
from tests.helpers import create_text

ACCOUNTS = "/api/v1/accounts"
SHARES = "/api/v1/shares"
SHARED = "/api/v1/shared-with-me"

# Keys to app_user that name root, which is never deleted.
ROOT_KEYS = {
    ("app_user", "created_by_user_id"),
    ("companion_admin_access_log", "actor_user_id"),
}


def _delete(client: TestClient, user: UserClient, *, password: str = OWNER_PASSWORD):  # type: ignore[no-untyped-def]
    return client.post(
        f"{ACCOUNTS}/{user.user_id}/delete",
        json={"username": user.username, "password": password},
    )


def _disable(client: TestClient, user: UserClient) -> None:
    response = client.post(f"{ACCOUNTS}/{user.user_id}/disable")
    assert response.status_code == 200, response.text


def _owner_columns(engine: Engine) -> list[tuple[str, str]]:
    """Every (table, column) whose foreign key names an account."""
    with engine.begin() as connection:
        rows = connection.execute(
            text(
                "SELECT conrelid::regclass::text, a.attname FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                "WHERE c.contype = 'f' AND c.confrelid = 'app_user'::regclass"
            )
        ).all()
    return [(str(table), str(column)) for table, column in rows]


def _rows_naming(engine: Engine, user_id: int) -> dict[str, int]:
    counts: dict[str, int] = {}
    with engine.begin() as connection:
        for table, column in _owner_columns(engine):
            found = connection.execute(
                text(f'SELECT count(*) FROM "{table}" WHERE "{column}" = :id'),
                {"id": user_id},
            ).scalar_one()
            if found:
                counts[f"{table}.{column}"] = int(found)
        if connection.execute(
            text("SELECT count(*) FROM app_user WHERE id = :id"), {"id": user_id}
        ).scalar_one():
            counts["app_user.id"] = 1
    return counts


def _add_life_story(engine: Engine, user_id: int) -> None:
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL app.life_story_writer = 'worker'"))
        connection.execute(
            text(
                "INSERT INTO memory (user_id, subject, locale, title, content, status, "
                "memory_time, source, created_at, updated_at) VALUES (:id, 'life_story', "
                "'en', 'A life story', 'Written by a librarian.', 'active', now(), 'ai', "
                "now(), now())"
            ),
            {"id": user_id},
        )


def _record_deletes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, engine: Engine, user_id: int
) -> list[tuple[str, bool]]:
    """Record each deleted object key and whether its account still existed then."""
    deleted: list[tuple[str, bool]] = []
    storage = client.app.state.storage  # type: ignore[attr-defined]
    original = storage.delete

    async def recording(key: str, *, backend: str | None = None) -> None:
        with engine.begin() as connection:
            alive = connection.execute(
                text("SELECT count(*) FROM app_user WHERE id = :id"), {"id": user_id}
            ).scalar_one()
        deleted.append((key, bool(alive)))
        await original(key, backend=backend)

    monkeypatch.setattr(storage, "delete", recording)
    return deleted


def test_every_account_key_cascades_and_every_stored_object_is_listed(
    owner_engine: Engine,
) -> None:
    with owner_engine.begin() as connection:
        actions = connection.execute(
            text(
                "SELECT conrelid::regclass::text, a.attname, c.confdeltype "
                "FROM pg_constraint c JOIN pg_attribute a "
                "ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                "WHERE c.contype = 'f' AND c.confrelid = 'app_user'::regclass"
            )
        ).all()
        key_columns = connection.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND column_name LIKE '%storage_key'"
            )
        ).all()
    for table, column, action in actions:
        if (table, column) in ROOT_KEYS:
            assert action == "r", (table, column)
        else:
            # CASCADE removes the row; SET NULL only clears who last edited
            # global configuration.
            assert action in {"c", "n"}, (table, column, action)
    listed = {(table, key) for table, key, _ in STORED_OBJECT_COLUMNS}
    assert {(str(table), str(column)) for table, column in key_columns} == listed


def test_a_disabled_account_is_deleted_with_its_archive_and_bytes(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = user_client_factory("gone.alice")
    bob = user_client_factory("kept.bob")
    note = create_text(alice.client, "/notes/plan.md", "# Plan\n\nAlice's private plan.")
    edited = alice.client.put(
        f"/api/v1/files/{note['id']}/content",
        json={"content": "# Plan\n\nA second version.", "expected_version": 1},
    )
    assert edited.status_code == 200, edited.text
    basket = create_text(alice.client, "/old.md", "# Old\n\nFor the paper basket.")
    trashed = alice.client.post("/api/v1/files/batch-delete", json={"file_ids": [basket["id"]]})
    assert trashed.status_code == 200, trashed.text
    shared_out = create_text(alice.client, "/shared-out.md", "# To Bob\n\nFrom Alice.")
    bob_note = create_text(bob.client, "/to-alice.md", "# To Alice\n\nFrom Bob.")
    for owner, recipient, item in (
        (alice, bob, shared_out),
        (bob, alice, bob_note),
    ):
        response = owner.client.post(
            SHARES, json={"file_id": item["id"], "recipient_user_id": recipient.user_id}
        )
        assert response.status_code == 201, response.text
    _add_life_story(owner_engine, alice.user_id)
    with owner_engine.begin() as connection:
        keys = {
            str(key)
            for key in connection.execute(
                text(
                    "SELECT storage_key FROM file "
                    "WHERE user_id = :id AND storage_key IS NOT NULL"
                ),
                {"id": alice.user_id},
            ).scalars()
        }
    assert keys
    bob_before = _rows_naming(owner_engine, bob.user_id)

    _disable(client, alice)
    deleted = _record_deletes(client, monkeypatch, owner_engine, alice.user_id)
    response = _delete(client, alice)
    assert response.status_code == 204, response.text

    assert _rows_naming(owner_engine, alice.user_id) == {}
    assert {key for key, _ in deleted} == keys
    # Bytes go only after the rows are committed away.
    assert not any(alive for _, alive in deleted)
    assert client.get(f"{ACCOUNTS}/{alice.user_id}").status_code in {404, 405}
    assert alice.user_id not in {
        account["user_id"] for account in client.get(ACCOUNTS).json()["items"]
    }
    # Bob keeps everything he owns; only the share to Alice went with her.
    bob_after = _rows_naming(owner_engine, bob.user_id)
    assert bob_after.pop("file_share.user_id", 0) == bob_before.pop("file_share.user_id") - 1
    bob_before.pop("file_share.recipient_user_id")
    assert bob_after == bob_before
    assert bob.client.get(SHARED).json()["items"] == []
    assert bob.client.get(f"/api/v1/files/{bob_note['id']}").status_code == 200

    # The username is free again.
    created = client.post(ACCOUNTS, json={"username": "gone.alice", "display_name": "New Alice"})
    assert created.status_code == 201, created.text


def test_deletion_is_refused_unless_every_condition_holds(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    carol = user_client_factory("still.carol")
    dave = user_client_factory("other.dave")
    create_text(carol.client, "/kept.md", "# Kept\n\nUntil the deletion goes through.")

    active = _delete(client, carol)
    assert (active.status_code, active.json()["error"]) == (409, "account_not_disabled")

    _disable(client, carol)
    wrong_name = client.post(
        f"{ACCOUNTS}/{carol.user_id}/delete",
        json={"username": "other.dave", "password": OWNER_PASSWORD},
    )
    assert (wrong_name.status_code, wrong_name.json()["error"]) == (
        422,
        "account_delete_confirmation",
    )
    wrong_password = _delete(client, carol, password="not-the-root-password")
    assert (wrong_password.status_code, wrong_password.json()["error"]) == (
        400,
        "admin_password_invalid",
    )
    root = _delete(client, root_account)
    assert (root.status_code, root.json()["error"]) == (409, "cannot_delete_root")
    missing = client.post(
        f"{ACCOUNTS}/999999/delete", json={"username": "nobody", "password": OWNER_PASSWORD}
    )
    assert missing.status_code == 404
    as_user = dave.client.post(
        f"{ACCOUNTS}/{carol.user_id}/delete",
        json={"username": carol.username, "password": OWNER_PASSWORD},
    )
    assert as_user.status_code == 403

    assert _rows_naming(owner_engine, carol.user_id)
    assert _delete(client, carol).status_code == 204
    assert _rows_naming(owner_engine, carol.user_id) == {}


def test_running_background_work_blocks_the_deletion(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    erin = user_client_factory("busy.erin")
    _disable(client, erin)
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO file_ingest_job (user_id, source_kind, path, mime_type, "
                "file_name, size_bytes, status, updated_at) VALUES (:id, 'text', "
                "'/busy.md', 'text/markdown', 'busy.md', 10, 'embedding', now())"
            ),
            {"id": erin.user_id},
        )
    busy = _delete(client, erin)
    assert (busy.status_code, busy.json()["error"]) == (409, "account_busy")
    assert "app_user.id" in _rows_naming(owner_engine, erin.user_id)

    # A job whose worker stopped long ago does not block it.
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE file_ingest_job SET updated_at = now() - interval '1 hour' "
                "WHERE user_id = :id"
            ),
            {"id": erin.user_id},
        )
    assert _delete(client, erin).status_code == 204
