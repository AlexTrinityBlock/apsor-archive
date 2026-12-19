"""The paper basket's table view, its "Date modified", and the batch routes."""

import base64
import importlib.util
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.knowledge.domain.trash_domain import (
    TRASH_SORT_KEYS,
    InvalidTrashCursorError,
    TrashTableCursor,
    decode_table_cursor,
    encode_table_cursor,
)
from app.module.knowledge.exception.domain_error import TrashEntryBusyError
from app.module.knowledge.service.trash_service import TrashService
from tests.conftest import UserClient, rls_connection
from tests.helpers import create_text

FILES = "/api/v1/files"
TRASH = "/api/v1/trash"
BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = BACKEND / "alembic/versions/f2a7c4e9b1d3_trash_entry_modified_at.py"
SORTS = list(TRASH_SORT_KEYS)


def _text(client: TestClient, path: str, body: str = "note") -> int:
    created = create_text(client, path, f"{body}. A note kept for the paper basket table.")
    return int(created["id"])  # type: ignore[call-overload]


def _delete(
    client: TestClient,
    *,
    file_ids: list[int] | None = None,
    folder_paths: list[str] | None = None,
) -> list[int]:
    response = client.post(
        f"{FILES}/batch-delete",
        json={"file_ids": file_ids or [], "folder_paths": folder_paths or []},
    )
    assert response.status_code == 200, response.text
    return [int(value) for value in response.json()["trash_entry_ids"]]


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _table(client: TestClient, sort: str, order: str, limit: int) -> list[dict[str, Any]]:
    """Every entry of the table view, page by page."""
    entries: list[dict[str, Any]] = []
    token: str | None = None
    for _ in range(100):
        params: dict[str, Any] = {"view": "table", "sort": sort, "order": order, "limit": limit}
        if token is not None:
            params["table_cursor"] = token
        response = client.get(TRASH, params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["view"] == "table" and body["sort"] == sort and body["order"] == order
        assert body["next_cursor"] is None and body["locations"] == []
        assert len(body["entries"]) <= limit
        entries.extend(body["entries"])
        token = body["next_table_cursor"]
        if token is None:
            return entries
    raise AssertionError("The table view never reached its last page.")


def _expected_key(sort: str, entry: dict[str, Any]) -> tuple[Any, ...]:
    """The documented order, for names whose collation cannot differ (ASCII letters)."""
    name = entry["name"].lower()
    if sort == "name":
        return (name, entry["id"])
    if sort == "original_location":
        return (entry["original_parent"].lower(), name, entry["id"])
    if sort == "size":
        return (entry["size_bytes"], entry["id"])
    if sort == "type":
        extension = name.rsplit(".", 1)[-1] if entry["kind"] == "file" else ""
        return (
            0 if entry["kind"] == "folder" else 1,
            (entry["mime_type"] or "").lower(),
            extension,
            name,
            entry["id"],
        )
    return (_time(entry[sort]), entry["id"])


@pytest.fixture
def basket(client: TestClient, owner_engine: Engine) -> list[int]:
    """Six entries with ties on every sort: deleted together, equal sizes and names."""
    files = [
        _text(client, "/x/Alpha.txt", "alpha"),
        _text(client, "/y/bravo.md", "bravo one"),
        _text(client, "/x/bravo.md", "bravo two"),
        _text(client, "/Charlie.csv", "charlie,1"),
    ]
    _text(client, "/Delta/inside.txt", "delta")
    assert client.post("/api/v1/folders", json={"path": "/echo"}).status_code == 201
    # One move: every entry shares one deleted_at.
    entries = _delete(client, file_ids=files, folder_paths=["/Delta", "/echo"])
    assert len(entries) == 6
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE trash_entry SET size_bytes = 10 WHERE id = ANY(:ids)"),
            {"ids": entries[:3]},
        )
        connection.execute(
            text(
                "UPDATE trash_entry SET modified_at = '2020-05-01T00:00:00Z' WHERE id = ANY(:ids)"
            ),
            {"ids": entries[2:5]},
        )
    return entries


@pytest.mark.parametrize("sort", SORTS)
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_every_sort_pages_without_duplicates_or_gaps(
    client: TestClient,
    basket: list[int],
    sort: str,
    order: str,
) -> None:
    whole = _table(client, sort, order, limit=200)
    assert sorted(entry["id"] for entry in whole) == sorted(basket)
    expected = sorted(whole, key=lambda entry: _expected_key(sort, entry))
    if order == "desc":
        expected.reverse()
    assert [entry["id"] for entry in whole] == [entry["id"] for entry in expected]
    for limit in (1, 2, 4):
        paged = _table(client, sort, order, limit=limit)
        assert [entry["id"] for entry in paged] == [entry["id"] for entry in whole]


def test_the_table_defaults_to_newest_deleted_first(client: TestClient) -> None:
    first = _delete(client, file_ids=[_text(client, "/first.txt")])
    second = _delete(client, file_ids=[_text(client, "/second.txt")])
    body = client.get(TRASH, params={"view": "table"}).json()
    assert body["sort"] == "deleted_at" and body["order"] == "desc"
    assert [entry["id"] for entry in body["entries"]] == [*second, *first]
    # The location and recent views keep their own int cursor and no table fields.
    recent = client.get(TRASH, params={"view": "recent", "limit": 1}).json()
    assert recent["next_cursor"] == second[0] and recent["next_table_cursor"] is None
    assert recent["sort"] is None
    older = client.get(TRASH, params={"view": "recent", "cursor": recent["next_cursor"]}).json()
    assert [entry["id"] for entry in older["entries"]] == first


def test_table_cursors_are_checked(client: TestClient) -> None:
    for name in ("a.txt", "b.txt"):
        _delete(client, file_ids=[_text(client, f"/{name}")])
    page = client.get(TRASH, params={"view": "table", "sort": "name", "limit": 1}).json()
    token = page["next_table_cursor"]
    assert token

    other_sort = client.get(
        TRASH, params={"view": "table", "sort": "size", "limit": 1, "table_cursor": token}
    )
    assert other_sort.status_code == 422
    assert other_sort.json()["error"] == "invalid_trash_request"
    for params in (
        {"view": "table", "table_cursor": "not-a-cursor"},
        {"view": "table", "cursor": 5},
        {"view": "recent", "table_cursor": token},
    ):
        response = client.get(TRASH, params=params)
        assert response.status_code == 422, params
        assert response.json()["error"] == "invalid_trash_request"
    bad_sort = client.get(TRASH, params={"view": "table", "sort": "owner"})
    assert bad_sort.status_code == 400 and bad_sort.json()["error"] == "invalid_request"


def test_table_cursor_round_trip_and_tampering() -> None:
    moment = datetime(2026, 12, 19, 8, 30, 1, 123456, tzinfo=UTC)
    cursor = TrashTableCursor(sort="type", order="asc", values=(1, "text/plain", "txt", "ä"), id=7)
    assert decode_table_cursor(encode_table_cursor(cursor), sort="type", order="asc") == cursor
    timed = TrashTableCursor(sort="deleted_at", order="desc", values=(moment,), id=3)
    token = encode_table_cursor(timed)
    assert decode_table_cursor(token, sort="deleted_at", order="desc") == timed
    with pytest.raises(InvalidTrashCursorError):
        decode_table_cursor(token, sort="deleted_at", order="asc")
    with pytest.raises(InvalidTrashCursorError):
        decode_table_cursor(token, sort="modified_at", order="desc")
    for payload in (
        {"s": "size", "o": "desc", "k": ["5"], "i": 3},
        {"s": "size", "o": "desc", "k": [5, 6], "i": 3},
        {"s": "size", "o": "desc", "k": [5], "i": 0},
        {"s": "deleted_at", "o": "desc", "k": ["2026-12-19T08:30:01"], "i": 3},
        ["size"],
    ):
        raw = json.dumps(payload).encode()
        forged = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        sort = payload["s"] if isinstance(payload, dict) else "size"
        with pytest.raises(InvalidTrashCursorError):
            decode_table_cursor(forged, sort=str(sort), order="desc")
    with pytest.raises(InvalidTrashCursorError):
        decode_table_cursor("%%%", sort="size", order="desc")


# --- Date modified ---------------------------------------------------------------------


def test_modified_at_is_the_library_date_before_the_delete(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file_id = _text(client, "/m/one.txt")
    older = _text(client, "/Folder/a.txt")
    newer = _text(client, "/Folder/sub/b.txt")
    assert client.post("/api/v1/folders", json={"path": "/Empty"}).status_code == 201
    stamps = {
        file_id: "2021-03-04T05:06:07.123456+00:00",
        older: "2019-01-01T00:00:00+00:00",
        newer: "2022-02-02T02:02:02+00:00",
    }
    with owner_engine.begin() as connection:
        for row_id, stamp in stamps.items():
            connection.execute(
                text("UPDATE file SET updated_at = :stamp WHERE id = :id"),
                {"stamp": stamp, "id": row_id},
            )
        connection.execute(
            text("UPDATE folder SET updated_at = '2018-08-08T08:08:08+00:00' WHERE path = '/Empty'")
        )
    library = client.get(f"{FILES}/{file_id}")
    assert library.status_code == 200
    assert _time(library.json()["updated_at"]) == _time(stamps[file_id])

    file_entry = _delete(client, file_ids=[file_id])[0]
    folder_entry = _delete(client, folder_paths=["/Folder"])[0]
    empty_entry = _delete(client, folder_paths=["/Empty"])[0]
    entries = {
        entry["id"]: entry
        for entry in client.get(TRASH, params={"view": "table"}).json()["entries"]
    }
    assert _time(entries[file_entry]["modified_at"]) == _time(stamps[file_id])
    assert _time(entries[folder_entry]["modified_at"]) == _time(stamps[newer])
    assert _time(entries[empty_entry]["modified_at"]) == _time("2018-08-08T08:08:08+00:00")
    assert entries[file_entry]["mime_type"] and entries[folder_entry]["mime_type"] is None
    # The delete itself moved updated_at; the entry kept the Library's value.
    assert _time(entries[file_entry]["deleted_at"]) > _time(stamps[file_id])


def test_the_backfill_uses_the_best_value_left(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file_id = _text(client, "/b/file.txt")
    inner_old = _text(client, "/Old/a.txt")
    inner_new = _text(client, "/Old/b.txt")
    assert client.post("/api/v1/folders", json={"path": "/Hollow"}).status_code == 201
    file_entry = _delete(client, file_ids=[file_id])[0]
    folder_entry = _delete(client, folder_paths=["/Old"])[0]
    hollow_entry = _delete(client, folder_paths=["/Hollow"])[0]
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE file SET created_at = :stamp WHERE id = :id"),
            {"stamp": "2020-01-01T00:00:00+00:00", "id": file_id},
        )
        connection.execute(
            text("UPDATE file SET created_at = :stamp WHERE id = :id"),
            {"stamp": "2019-01-01T00:00:00+00:00", "id": inner_old},
        )
        connection.execute(
            text("UPDATE file SET created_at = :stamp WHERE id = :id"),
            {"stamp": "2023-01-01T00:00:00+00:00", "id": inner_new},
        )

    spec = importlib.util.spec_from_file_location("trash_modified_at_migration", MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            # As before the migration: the column exists but holds nothing.
            connection.execute(
                text("ALTER TABLE trash_entry ALTER COLUMN modified_at DROP NOT NULL")
            )
            connection.execute(text("UPDATE trash_entry SET modified_at = NULL"))
            connection.execute(text(migration.BACKFILL_SQL))
            rows = dict(connection.execute(text("SELECT id, modified_at FROM trash_entry")).all())
            deleted = dict(connection.execute(text("SELECT id, deleted_at FROM trash_entry")).all())
        finally:
            transaction.rollback()
    assert rows[file_entry] == _time("2020-01-01T00:00:00+00:00")
    assert rows[folder_entry] == _time("2023-01-01T00:00:00+00:00")
    assert rows[hollow_entry] == deleted[hollow_entry]
    assert all(value is not None for value in rows.values())


# --- batch restore and delete forever ------------------------------------------------------


def test_batch_restore_reports_each_entry(client: TestClient) -> None:
    taken = _text(client, "/r/taken.txt", "first")
    plain = _text(client, "/r/plain.txt", "plain")
    _text(client, "/Box/in.txt", "box")
    _delete(client, file_ids=[taken, plain], folder_paths=["/Box"])
    _text(client, "/r/taken.txt", "a newer file at the same path")
    by_name = {
        entry["name"]: entry["id"]
        for entry in client.get(TRASH, params={"view": "table"}).json()["entries"]
    }
    taken_entry, plain_entry, box_entry = (
        by_name[name] for name in ("taken.txt", "plain.txt", "Box")
    )

    response = client.post(
        f"{TRASH}/entries/restore",
        json={"entry_ids": [taken_entry, plain_entry, 987654, box_entry, plain_entry]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["restored"] == 3
    results = {item["id"]: item for item in body["results"]}
    assert [item["id"] for item in body["results"]] == [
        taken_entry,
        plain_entry,
        987654,
        box_entry,
    ]
    assert results[taken_entry]["status"] == "renamed"
    assert results[taken_entry]["path"] == "/r/taken (restored).txt"
    assert results[taken_entry]["renamed_count"] == 1
    assert results[plain_entry] == {
        "id": plain_entry,
        "status": "restored",
        "path": "/r/plain.txt",
        "renamed_count": 0,
        "error": None,
    }
    assert results[987654]["status"] == "missing"
    assert results[987654]["error"] == "trash_entry_not_found"
    assert results[box_entry]["status"] == "restored" and results[box_entry]["path"] == "/Box"
    assert client.get(f"{TRASH}/totals").json()["entries"] == 0
    again = client.post(f"{TRASH}/entries/restore", json={"entry_ids": [plain_entry]}).json()
    assert again["results"][0]["status"] == "missing" and again["restored"] == 0


def test_batch_restore_removes_a_file_entry_whose_file_is_gone(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    hollow, kept = _delete(
        client, file_ids=[_text(client, "/g/hollow.txt"), _text(client, "/g/kept.txt")]
    )
    with owner_engine.begin() as connection:
        # A file entry left with no file row (the row was detached from it).
        connection.execute(
            text("UPDATE file SET trash_entry_id = NULL WHERE trash_entry_id = :id"),
            {"id": hollow},
        )
    response = client.post(f"{TRASH}/entries/restore", json={"entry_ids": [hollow, kept]})
    assert response.status_code == 200, response.text
    statuses = {item["id"]: item["status"] for item in response.json()["results"]}
    assert statuses == {hollow: "missing", kept: "restored"}
    assert client.get(TRASH, params={"view": "table"}).json()["entries"] == []
    with owner_engine.begin() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM trash_entry WHERE id = :id"), {"id": hollow}
            ).scalar_one()
            == 0
        )


def test_batch_delete_forever_reports_each_entry_and_removes_bytes(
    client: TestClient,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _text(client, "/d/one.txt", "one")
    second = _text(client, "/d/two.txt", "two")
    busy = _text(client, "/d/busy.txt", "busy")
    with owner_engine.begin() as connection:
        keys = set(
            connection.execute(
                text("SELECT storage_key FROM file WHERE id = ANY(:ids)"),
                {"ids": [first, second]},
            ).scalars()
        )
    entries = _delete(client, file_ids=[first, second, busy])
    one, two, held = entries

    deleted: list[str] = []
    storage = client.app.state.storage
    original_delete = storage.delete

    async def recording_delete(key: str, *, backend: str | None = None) -> None:
        deleted.append(key)
        await original_delete(key, backend=backend)

    original_purge = TrashService.purge_entries

    async def purge_or_busy(self: TrashService, entry_ids: Any) -> Any:
        if list(entry_ids) == [held]:
            raise TrashEntryBusyError()
        return await original_purge(self, entry_ids)

    monkeypatch.setattr(storage, "delete", recording_delete)
    monkeypatch.setattr(TrashService, "purge_entries", purge_or_busy)
    response = client.post(
        f"{TRASH}/entries/delete-forever",
        json={"entry_ids": [one, held, 424242, two]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted_entries"] == 2 and body["deleted_files"] == 2
    assert body["remaining_entries"] == 1
    assert body["results"] == [
        {"id": one, "status": "deleted", "deleted_files": 1, "error": None},
        {"id": held, "status": "failed", "deleted_files": None, "error": "trash_entry_busy"},
        {
            "id": 424242,
            "status": "missing",
            "deleted_files": None,
            "error": "trash_entry_not_found",
        },
        {"id": two, "status": "deleted", "deleted_files": 1, "error": None},
    ]
    assert set(deleted) == keys
    remaining = client.get(TRASH, params={"view": "table"}).json()["entries"]
    assert [entry["id"] for entry in remaining] == [held]
    with owner_engine.begin() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM file WHERE id = ANY(:ids)"),
                {"ids": [first, second]},
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize("route", ["restore", "delete-forever"])
def test_batches_hold_one_to_two_hundred_ids(client: TestClient, route: str) -> None:
    too_many = client.post(f"{TRASH}/entries/{route}", json={"entry_ids": list(range(1, 202))})
    assert too_many.status_code == 400
    assert too_many.json()["error"] == "invalid_request"
    empty = client.post(f"{TRASH}/entries/{route}", json={"entry_ids": []})
    assert empty.status_code == 400 and empty.json()["error"] == "invalid_request"
    zero = client.post(f"{TRASH}/entries/{route}", json={"entry_ids": [0]})
    assert zero.status_code == 400
    limit = client.post(f"{TRASH}/entries/{route}", json={"entry_ids": list(range(1, 201))})
    assert limit.status_code == 200, limit.text
    assert {item["status"] for item in limit.json()["results"]} == {"missing"}


def test_table_and_batches_stay_inside_the_account(
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("trash.table.alice")
    bob = user_client_factory("trash.table.bob")
    alice_file = _text(alice.client, "/private.txt", "alice only")
    [entry_id] = _delete(alice.client, file_ids=[alice_file])

    assert bob.client.get(TRASH, params={"view": "table"}).json()["entries"] == []
    restore = bob.client.post(f"{TRASH}/entries/restore", json={"entry_ids": [entry_id]})
    assert restore.json()["results"][0]["status"] == "missing"
    purge = bob.client.post(f"{TRASH}/entries/delete-forever", json={"entry_ids": [entry_id]})
    assert purge.json()["results"][0]["status"] == "missing"
    assert purge.json()["remaining_entries"] == 0

    alice_rows = alice.client.get(TRASH, params={"view": "table"}).json()["entries"]
    assert [entry["id"] for entry in alice_rows] == [entry_id]
    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM trash_entry WHERE id = :id"), {"id": entry_id}
            ).scalar_one()
            == 0
        )
