"""Root storage cleanup: usage, preview, runs, audit, owner notices, and isolation."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.knowledge.dependencies import build_storage_cleanup_worker
from app.module.knowledge.domain.storage_cleanup_domain import (
    CleanupCounts,
    InvalidCleanupOptionsError,
    build_options,
    cutoff_for,
)
from app.shared.time import utcnow
from tests.conftest import OWNER_PASSWORD, UserClient, rls_connection
from tests.helpers import create_text

FILES = "/api/v1/files"
TRASH = "/api/v1/trash"
ADMIN = "/api/v1/admin/storage-cleanup"


# --- helpers -----------------------------------------------------------------------


def _versions(client: TestClient, path: str, count: int, marker: str) -> list[int]:
    """Create a Markdown file with ``count`` versions; return ids oldest first."""
    created = create_text(client, path, f"# {marker} version 1\n\nA note for cleanup checks.")
    ids = [int(cast(int, created["id"]))]
    for version in range(2, count + 1):
        response = client.put(
            f"{FILES}/{ids[-1]}/content",
            json={
                "content": f"# {marker} version {version}\n\nA note for cleanup checks.",
                "expected_version": version - 1,
            },
        )
        assert response.status_code == 200, response.text
        ids.append(int(response.json()["id"]))
    return ids


def _delete(client: TestClient, file_id: int) -> int:
    response = client.post(f"{FILES}/batch-delete", json={"file_ids": [file_id]})
    assert response.status_code == 200, response.text
    [entry_id] = response.json()["trash_entry_ids"]
    return int(entry_id)


def _keys(engine: Engine, file_ids: list[int]) -> set[str]:
    with engine.begin() as connection:
        rows = connection.execute(
            text("SELECT storage_key FROM file WHERE id = ANY(:ids)"), {"ids": file_ids}
        ).scalars()
        return {str(value) for value in rows if value}


def _existing(engine: Engine, file_ids: list[int]) -> set[int]:
    with engine.begin() as connection:
        rows = connection.execute(
            text("SELECT id FROM file WHERE id = ANY(:ids)"), {"ids": file_ids}
        ).scalars()
        return {int(value) for value in rows}


def _age_entry(engine: Engine, entry_id: int, days: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE trash_entry SET deleted_at = now() - make_interval(days => :d) "
                "WHERE id = :id"
            ),
            {"d": days, "id": entry_id},
        )


def _preview(client: TestClient, **options: Any) -> dict[str, Any]:
    response = client.post(f"{ADMIN}/preview", json=options)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _run(client: TestClient, preview: dict[str, Any], password: str = OWNER_PASSWORD) -> Any:
    payload = {
        "action": preview["action"],
        "user_id": preview["user_id"],
        "older_than_days": preview["older_than_days"],
        "keep_versions": preview["keep_versions"],
        "as_of": preview["as_of"],
        "expected_items": preview.get("items", 0),
        "password": password,
        "confirm": True,
    }
    return client.post(f"{ADMIN}/runs", json=payload)


def _drain(client: TestClient) -> int:
    worker = build_storage_cleanup_worker(client.app.state, client.app.state.db)
    assert client.portal is not None
    return cast(int, client.portal.call(worker.drain))


def _account(rows: list[dict[str, Any]], user_id: int) -> dict[str, Any]:
    return next(row for row in rows if row["user_id"] == user_id)


def _record_deletes(
    client: TestClient,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, int]]:
    """Record each deleted key with how many file rows still referenced it then."""
    deleted: list[tuple[str, int]] = []
    storage = client.app.state.storage
    original = storage.delete

    async def recording(key: str, *, backend: str | None = None) -> None:
        with engine.begin() as connection:
            still = connection.execute(
                text("SELECT count(*) FROM file WHERE storage_key = :key"), {"key": key}
            ).scalar_one()
        deleted.append((key, int(still)))
        await original(key, backend=backend)

    monkeypatch.setattr(storage, "delete", recording)
    return deleted


# --- pure rules --------------------------------------------------------------------


def test_options_and_cutoff_rules() -> None:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    assert cutoff_for(now, 7) == now - timedelta(days=7)
    options = build_options(
        action="prune_versions", user_id=None, older_than_days=0, keep_versions=2, as_of=now
    )
    assert options.cutoff == now
    with pytest.raises(InvalidCleanupOptionsError):
        build_options(
            action="empty_basket", user_id=None, older_than_days=0, keep_versions=1, as_of=now
        )
    with pytest.raises(InvalidCleanupOptionsError):
        build_options(
            action="prune_versions", user_id=None, older_than_days=-1, keep_versions=0, as_of=now
        )
    assert CleanupCounts(1, 2, 3) + CleanupCounts(1, 1, 1) == CleanupCounts(2, 3, 4)


# --- access --------------------------------------------------------------------------


def test_non_root_is_refused(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.refused")
    assert alice.client.get(f"{ADMIN}/usage").status_code == 403
    assert alice.client.post(f"{ADMIN}/preview", json={"action": "empty_basket"}).status_code == 403
    assert alice.client.get(f"{ADMIN}/runs").status_code == 403
    assert alice.client.get(f"{ADMIN}/runs/1").status_code == 403
    response = alice.client.post(
        f"{ADMIN}/runs",
        json={
            "action": "empty_basket",
            "as_of": datetime.now(UTC).isoformat(),
            "password": "whatever-password",
            "confirm": True,
        },
    )
    assert response.status_code == 403
    assert client.get(f"{ADMIN}/runs").json()["runs"] == []
    assert alice.client.get(f"{TRASH}/cleanup-notices").json() == {"notices": []}


def test_usage_and_preview_never_expose_names(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.names")
    ids = _versions(alice.client, "/Hidden Ledger/zebra-plans.md", 3, "zebra")
    gone = _versions(alice.client, "/Hidden Ledger/okapi-diary.md", 1, "okapi")
    _delete(alice.client, gone[-1])

    usage = client.get(f"{ADMIN}/usage")
    assert usage.status_code == 200, usage.text
    row = _account(usage.json()["accounts"], alice.user_id)
    assert row["basket_entries"] == 1 and row["basket_files"] == 1
    assert row["old_versions"] == 2 and row["old_version_bytes"] > 0
    assert set(row) == {
        "user_id",
        "username",
        "display_name",
        "role",
        "is_active",
        "basket_entries",
        "basket_files",
        "basket_bytes",
        "old_versions",
        "old_version_bytes",
    }
    preview = _preview(client, action="prune_versions")
    run = _run(client, preview)
    assert run.status_code == 202, run.text
    _drain(client)
    history = client.get(f"{ADMIN}/runs").json()
    for body in (usage.json(), preview, run.json(), history):
        dumped = json.dumps(body).lower()
        for secret in ("zebra", "okapi", "hidden ledger", ".md", "/hidden"):
            assert secret not in dumped
    assert ids


# --- empty paper baskets -------------------------------------------------------------------


def test_basket_age_filter_preview_equals_execution_and_bytes_go(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = user_client_factory("clean.basket")
    old_ids = _versions(alice.client, "/old.md", 2, "old")
    new_ids = _versions(alice.client, "/new.md", 1, "new")
    old_entry = _delete(alice.client, old_ids[-1])
    new_entry = _delete(alice.client, new_ids[-1])
    _age_entry(owner_engine, old_entry, 10)
    old_keys = _keys(owner_engine, old_ids)

    preview = _preview(client, action="empty_basket", user_id=alice.user_id, older_than_days=7)
    assert [row["user_id"] for row in preview["accounts"]] == [alice.user_id]
    assert preview["items"] == 1 and preview["files"] == 2 and preview["bytes"] > 0

    deleted = _record_deletes(client, owner_engine, monkeypatch)
    response = _run(client, preview)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"
    assert _drain(client) == 1

    run = client.get(f"{ADMIN}/runs/{response.json()['id']}").json()
    assert run["status"] == "completed"
    [result] = run["results"]
    assert {key: result[key] for key in ("user_id", "items", "files", "bytes")} == {
        key: preview["accounts"][0][key] for key in ("user_id", "items", "files", "bytes")
    }
    assert result["done"] is True and result["skipped"] == 0
    assert (run["items_deleted"], run["files_deleted"], run["bytes_deleted"]) == (
        preview["items"],
        preview["files"],
        preview["bytes"],
    )

    remaining = alice.client.get(TRASH, params={"view": "recent"}).json()["entries"]
    assert [entry["id"] for entry in remaining] == [new_entry]
    assert _existing(owner_engine, old_ids) == set()
    assert {key for key, _ in deleted} == old_keys
    # Every byte delete happened after the rows were committed away.
    assert all(still == 0 for _, still in deleted)


def test_owner_sees_and_dismisses_the_notice(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.notice")
    bob = user_client_factory("clean.notice.bob")
    _delete(alice.client, _versions(alice.client, "/a.md", 1, "a")[-1])
    _delete(alice.client, _versions(alice.client, "/b.md", 1, "b")[-1])
    preview = _preview(client, action="empty_basket", user_id=alice.user_id)
    assert _run(client, preview).status_code == 202
    _drain(client)

    notices = alice.client.get(f"{TRASH}/cleanup-notices").json()["notices"]
    assert len(notices) == 1
    [notice] = notices
    assert notice["action"] == "empty_basket" and notice["items"] == 2
    assert bob.client.get(f"{TRASH}/cleanup-notices").json()["notices"] == []
    assert bob.client.post(f"{TRASH}/cleanup-notices/{notice['id']}/dismiss").status_code == 404
    dismissed = alice.client.post(f"{TRASH}/cleanup-notices/{notice['id']}/dismiss")
    assert dismissed.status_code == 204
    assert alice.client.get(f"{TRASH}/cleanup-notices").json()["notices"] == []


# --- prune old versions ------------------------------------------------------------------


def test_version_prune_keeps_current_and_k_newest_and_leaves_the_basket(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = user_client_factory("clean.versions")
    kept = _versions(alice.client, "/kept.md", 4, "kept")
    basket = _versions(alice.client, "/basket.md", 3, "basket")
    _delete(alice.client, basket[-1])
    pruned_keys = _keys(owner_engine, kept[:2])

    preview = _preview(client, action="prune_versions", user_id=alice.user_id, keep_versions=1)
    assert (preview["items"], preview["files"]) == (2, 2)
    deleted = _record_deletes(client, owner_engine, monkeypatch)
    response = _run(client, preview)
    assert response.status_code == 202, response.text
    _drain(client)

    run = client.get(f"{ADMIN}/runs/{response.json()['id']}").json()
    assert run["status"] == "completed"
    assert run["items_deleted"] == 2 and run["bytes_deleted"] == preview["bytes"]
    assert _existing(owner_engine, kept) == set(kept[2:])
    assert _existing(owner_engine, basket) == set(basket)
    assert {key for key, _ in deleted} == pruned_keys
    assert all(still == 0 for _, still in deleted)

    # A card or link to a pruned version is a plain 404, the newer ones still read.
    assert alice.client.get(f"{FILES}/{kept[0]}").status_code == 404
    assert alice.client.get(f"{FILES}/{kept[2]}").status_code == 200
    current = alice.client.get(f"{FILES}/{kept[3]}").json()
    assert current["is_current"] is True and current["version"] == 4
    assert alice.client.get(TRASH).json()["totals"]["entries"] == 1

    [notice] = alice.client.get(f"{TRASH}/cleanup-notices").json()["notices"]
    assert notice["action"] == "prune_versions" and notice["items"] == 2


def test_version_prune_age_uses_when_a_version_was_replaced(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.age")
    ids = _versions(alice.client, "/aged.md", 3, "aged")
    assert _preview(client, action="prune_versions", older_than_days=30)["items"] == 0
    # Version 1 was replaced when version 2 was created; make that 40 days ago.
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE file SET created_at = now() - interval '40 days' WHERE id = :id"),
            {"id": ids[1]},
        )
    preview = _preview(client, action="prune_versions", older_than_days=30)
    assert preview["items"] == 1
    assert _account(preview["accounts"], alice.user_id)["items"] == 1


def test_shared_history_follows_the_basket_permanent_delete_rules(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    """A version shared by a live file and a basket file survives both cleanups
    while both need it, exactly as the paper basket's own permanent delete does."""
    alice = user_client_factory("clean.shared")
    gone = _versions(alice.client, "/gone.md", 2, "gone")
    live = _versions(alice.client, "/live.md", 1, "live")
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE file SET supersedes_file_id = :first WHERE id = :live"),
            {"first": gone[0], "live": live[0]},
        )
    _delete(alice.client, gone[-1])

    # The shared first version is the basket file's history: a prune keeps it.
    assert _preview(client, action="prune_versions", user_id=alice.user_id)["items"] == 0

    # Emptying the basket removes only the deleted version, not the live history.
    preview = _preview(client, action="empty_basket", user_id=alice.user_id)
    assert (preview["items"], preview["files"]) == (1, 1)
    assert _run(client, preview).status_code == 202
    _drain(client)
    run = client.get(f"{ADMIN}/runs").json()["runs"][0]
    assert (run["items_deleted"], run["files_deleted"], run["bytes_deleted"]) == (
        preview["items"],
        preview["files"],
        preview["bytes"],
    )
    assert _existing(owner_engine, gone + live) == {gone[0], live[0]}

    # Now it is only the live file's history, and a prune may take it.
    preview = _preview(client, action="prune_versions", user_id=alice.user_id)
    assert preview["items"] == 1
    assert _run(client, preview).status_code == 202
    _drain(client)
    assert _existing(owner_engine, gone + live) == {live[0]}
    assert alice.client.get(f"{FILES}/{live[0]}").status_code == 200


# --- safety ---------------------------------------------------------------------------------


def test_wrong_password_and_missing_confirmation_are_refused(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.password")
    _delete(alice.client, _versions(alice.client, "/p.md", 1, "p")[-1])
    preview = _preview(client, action="empty_basket")
    wrong = _run(client, preview, password="not-the-root-password")
    assert wrong.status_code == 400
    assert wrong.json()["error"] == "admin_password_invalid"
    unconfirmed = client.post(
        f"{ADMIN}/runs",
        json={
            "action": "empty_basket",
            "as_of": preview["as_of"],
            "password": OWNER_PASSWORD,
            "confirm": False,
        },
    )
    assert unconfirmed.status_code == 400
    assert client.get(f"{ADMIN}/runs").json()["runs"] == []
    assert _drain(client) == 0
    assert alice.client.get(TRASH).json()["totals"]["entries"] == 1


def test_stale_preview_one_active_run_and_unknown_account(client: TestClient) -> None:
    stale = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    expired = _run(
        client,
        {
            "action": "empty_basket",
            "user_id": None,
            "older_than_days": 0,
            "keep_versions": 0,
            "as_of": stale,
        },
    )
    assert expired.status_code == 409
    assert expired.json()["error"] == "storage_cleanup_preview_expired"
    missing = client.post(f"{ADMIN}/preview", json={"action": "empty_basket", "user_id": 999999})
    assert missing.status_code == 404
    bad = client.post(f"{ADMIN}/preview", json={"action": "empty_basket", "keep_versions": 2})
    assert bad.status_code == 422

    preview = _preview(client, action="empty_basket")
    assert _run(client, preview).status_code == 202
    second = _run(client, preview)
    assert second.status_code == 409
    assert second.json()["error"] == "storage_cleanup_active"
    _drain(client)
    assert _run(client, _preview(client, action="empty_basket")).status_code == 202


def test_audit_row_records_who_when_options_and_results(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.audit")
    _versions(alice.client, "/audit.md", 3, "audit")
    preview = _preview(client, action="prune_versions", keep_versions=1, older_than_days=0)
    started = _run(client, preview).json()
    _drain(client)
    [run] = client.get(f"{ADMIN}/runs").json()["runs"]
    assert run["id"] == started["id"]
    assert run["requested_by_username"] == "owner"
    assert run["action"] == "prune_versions"
    assert (run["keep_versions"], run["older_than_days"], run["target_user_id"]) == (1, 0, None)
    assert run["status"] == "completed" and run["finished_at"] is not None
    assert run["preview"] == preview["accounts"]
    assert _account(run["results"], alice.user_id)["items"] == 1
    assert run["accounts_total"] == run["accounts_done"] == 1


# --- isolation ----------------------------------------------------------------------------


def test_other_accounts_are_untouched(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.alice")
    bob = user_client_factory("clean.bob")
    alice_ids = _versions(alice.client, "/x.md", 3, "alice")
    bob_ids = _versions(bob.client, "/x.md", 3, "bob")
    _delete(alice.client, _versions(alice.client, "/y.md", 1, "ay")[-1])
    _delete(bob.client, _versions(bob.client, "/y.md", 1, "by")[-1])
    stories_before = _story_rows(owner_engine)

    for action in ("prune_versions", "empty_basket"):
        preview = _preview(client, action=action, user_id=alice.user_id)
        assert _run(client, preview).status_code == 202
        _drain(client)

    assert _existing(owner_engine, alice_ids) == {alice_ids[-1]}
    assert _existing(owner_engine, bob_ids) == set(bob_ids)
    assert alice.client.get(TRASH).json()["totals"]["entries"] == 0
    assert bob.client.get(TRASH).json()["totals"]["entries"] == 1
    assert bob.client.get(f"{TRASH}/cleanup-notices").json()["notices"] == []
    # Neither action ever selects story memories or their ownerless chunks.
    assert _story_rows(owner_engine) == stories_before


def _story_rows(engine: Engine) -> tuple[int, int]:
    with engine.begin() as connection:
        memories = connection.execute(
            text("SELECT count(*) FROM memory WHERE subject = 'story'")
        ).scalar_one()
        chunks = connection.execute(
            text("SELECT count(*) FROM chunk WHERE user_id IS NULL")
        ).scalar_one()
    return int(memories), int(chunks)


def test_rls_stays_default_deny_for_normal_sessions(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.rls")
    bob = user_client_factory("clean.rls.bob")
    _delete(alice.client, _versions(alice.client, "/r.md", 1, "r")[-1])
    preview = _preview(client, action="empty_basket", user_id=alice.user_id)
    assert _run(client, preview).status_code == 202
    _drain(client)

    with rls_connection(owner_engine, user_id=alice.user_id, role="user") as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_run")).scalar_one() == 0
        )
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_notice")).scalar_one()
            == 1
        )
    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_notice")).scalar_one()
            == 0
        )
        assert (
            connection.execute(text("UPDATE storage_cleanup_run SET status = 'failed'")).rowcount
            == 0
        )
    with rls_connection(owner_engine) as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_run")).scalar_one() == 0
        )
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_notice")).scalar_one()
            == 0
        )
    # Root's own role reads the ledger but still not another account's notice.
    with rls_connection(owner_engine, user_id=client_user_id(client), role="root") as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_run")).scalar_one() == 1
        )
        assert (
            connection.execute(text("SELECT count(*) FROM storage_cleanup_notice")).scalar_one()
            == 0
        )
        assert connection.execute(text("SELECT count(*) FROM trash_entry")).scalar_one() == 0


# --- review hardening ---------------------------------------------------------------


class _Crash(Exception):
    """Stands in for a worker process dying mid-run."""


def _run_row(engine: Engine, run_id: int) -> dict[str, Any]:
    with engine.begin() as connection:
        row = connection.execute(
            text(
                "SELECT status, attempts, error_code, items_deleted, files_deleted, "
                "bytes_deleted, items_skipped FROM storage_cleanup_run WHERE id = :id"
            ),
            {"id": run_id},
        ).one()
    return dict(row._mapping)


def _expire_lease(engine: Engine, run_id: int, attempts: int | None = None) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE storage_cleanup_run SET lease_until = now() - interval '1 minute', "
                "attempts = coalesce(:attempts, attempts) WHERE id = :id"
            ),
            {"id": run_id, "attempts": attempts},
        )


def _notice_rows(engine: Engine, user_id: int) -> list[dict[str, Any]]:
    with engine.begin() as connection:
        rows = connection.execute(
            text(
                "SELECT run_id, items, files, bytes FROM storage_cleanup_notice "
                "WHERE user_id = :user_id ORDER BY id"
            ),
            {"user_id": user_id},
        ).all()
    return [dict(row._mapping) for row in rows]


def test_a_crashed_run_resumes_with_its_counts_and_one_owner_notice(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.resume")
    for name in ("a", "b", "c"):
        _delete(alice.client, _versions(alice.client, f"/{name}.md", 2, name)[-1])
    preview = _preview(client, action="empty_basket", user_id=alice.user_id)
    assert preview["items"] == 3
    run_id = _run(client, preview).json()["id"]

    worker = build_storage_cleanup_worker(client.app.state, client.app.state.db)
    original = worker._record
    calls = {"count": 0}

    async def crash_after_first(*args: Any, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            # The second entry is already purged and noticed, its progress not yet written.
            raise _Crash()
        await original(*args, **kwargs)

    worker._record = crash_after_first  # type: ignore[method-assign]

    async def claim_and_process() -> None:
        # The claim and the run as ``run_once`` does them, minus its error
        # handling, so the "crash" leaves the run running like a dead process.
        async with worker.system_scope() as session:
            claimed = await worker.runs(session).claim(utcnow(), worker.lease)
        assert claimed is not None
        await worker.process(*claimed)

    assert client.portal is not None
    with pytest.raises(_Crash):
        client.portal.call(claim_and_process)
    stuck = _run_row(owner_engine, run_id)
    assert stuck["status"] == "running" and stuck["items_deleted"] == 1
    # The owner was told about both removed entries even though the worker died.
    [notice] = _notice_rows(owner_engine, alice.user_id)
    assert notice["items"] == 2

    _expire_lease(owner_engine, run_id)
    assert _drain(client) == 1
    run = client.get(f"{ADMIN}/runs/{run_id}").json()
    assert run["status"] == "completed"
    assert (run["items_deleted"], run["files_deleted"], run["bytes_deleted"]) == (
        preview["items"],
        preview["files"],
        preview["bytes"],
    )
    assert run["items_skipped"] == 0
    [notice] = _notice_rows(owner_engine, alice.user_id)
    assert (notice["items"], notice["files"], notice["bytes"]) == (
        preview["items"],
        preview["files"],
        preview["bytes"],
    )
    assert alice.client.get(TRASH).json()["totals"]["entries"] == 0


def test_a_reclaimed_run_fences_the_old_worker_and_fails_after_max_attempts(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.fence")
    _delete(alice.client, _versions(alice.client, "/f.md", 1, "f")[-1])
    preview = _preview(client, action="empty_basket", user_id=alice.user_id)
    run_id = _run(client, preview).json()["id"]

    worker = build_storage_cleanup_worker(client.app.state, client.app.state.db)
    original = worker._purge

    async def reclaimed_meanwhile(*args: Any, **kwargs: Any) -> Any:
        # Another worker took the run over while this one was purging.
        with owner_engine.begin() as connection:
            connection.execute(
                text("UPDATE storage_cleanup_run SET attempts = attempts + 1 WHERE id = :id"),
                {"id": run_id},
            )
        return await original(*args, **kwargs)

    worker._purge = reclaimed_meanwhile  # type: ignore[method-assign]
    assert client.portal is not None
    assert client.portal.call(worker.drain) == 1
    fenced = _run_row(owner_engine, run_id)
    # The stale worker wrote neither progress nor an outcome.
    assert fenced["status"] == "running" and fenced["items_deleted"] == 0
    assert fenced["attempts"] == 2
    # The purge itself committed with its notice, so the owner still knows.
    assert _notice_rows(owner_engine, alice.user_id)[0]["items"] == 1

    _expire_lease(owner_engine, run_id, attempts=3)
    assert _drain(client) == 0
    failed = _run_row(owner_engine, run_id)
    assert failed["status"] == "failed" and failed["error_code"] == "too_many_attempts"
    # A failed run no longer blocks the next one.
    assert _run(client, _preview(client, action="empty_basket")).status_code == 202


def test_a_run_never_removes_more_than_its_preview(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.snapshot")
    ids = _versions(alice.client, "/s.md", 3, "s")
    preview = _preview(client, action="prune_versions", user_id=alice.user_id, keep_versions=1)
    assert preview["items"] == 1

    # More than the confirmed preview is refused.
    changed = _run(client, {**preview, "items": 0})
    assert changed.status_code == 409
    assert changed.json()["error"] == "storage_cleanup_preview_changed"

    # A preview "from the future" is clamped to now.
    ahead = (datetime.now(UTC) + timedelta(minutes=3)).isoformat()
    clamped = _preview(
        client, action="prune_versions", user_id=alice.user_id, keep_versions=1, as_of=ahead
    )
    assert datetime.fromisoformat(clamped["as_of"]) <= datetime.now(UTC)

    run_id = _run(client, preview).json()["id"]
    # A new version after the start would make one more version eligible.
    response = alice.client.put(
        f"{FILES}/{ids[-1]}/content",
        json={"content": "# s version 4\n\nA note for cleanup checks.", "expected_version": 3},
    )
    assert response.status_code == 200, response.text
    _drain(client)
    run = client.get(f"{ADMIN}/runs/{run_id}").json()
    assert run["items_deleted"] == 1
    assert _existing(owner_engine, ids) == {ids[1], ids[2]}


def test_a_version_whose_file_went_to_the_basket_is_skipped(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.moved")
    ids = _versions(alice.client, "/m.md", 3, "m")
    preview = _preview(client, action="prune_versions", user_id=alice.user_id)
    assert preview["items"] == 2
    run_id = _run(client, preview).json()["id"]
    _delete(alice.client, ids[-1])
    _drain(client)
    run = client.get(f"{ADMIN}/runs/{run_id}").json()
    assert run["status"] == "completed"
    assert run["items_deleted"] == 0 and run["items_skipped"] == 2
    assert _existing(owner_engine, ids) == set(ids)
    assert alice.client.get(f"{TRASH}/cleanup-notices").json()["notices"] == []


def test_only_a_cleaned_up_version_reads_as_cleaned_up(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("clean.tombstone")
    bob = user_client_factory("clean.tombstone.bob")
    pruned = _versions(alice.client, "/t.md", 2, "t")
    forever = _versions(alice.client, "/gone.md", 1, "gone")
    entry = _delete(alice.client, forever[-1])
    assert alice.client.delete(f"{TRASH}/entries/{entry}").status_code in (200, 204)

    preview = _preview(client, action="prune_versions", user_id=alice.user_id)
    assert _run(client, preview).status_code == 202
    _drain(client)

    for path in (f"{FILES}/{pruned[0]}", f"{FILES}/{pruned[0]}/content"):
        response = alice.client.get(path)
        assert response.status_code == 404
        assert response.json()["error"] == "file_version_cleaned_up"
    # A file the owner deleted forever is a plain not-found, and so is another
    # account's pruned version: the tombstone is owner-only.
    assert alice.client.get(f"{FILES}/{forever[0]}").json()["error"] == "file_not_found"
    assert bob.client.get(f"{FILES}/{pruned[0]}").json()["error"] == "file_not_found"


def client_user_id(client: TestClient) -> int:
    return int(client.get("/api/v1/auth/status").json()["user"]["user_id"])
