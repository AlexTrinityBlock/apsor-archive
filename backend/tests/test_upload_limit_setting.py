"""The per-file upload limit is a root setting stored in ``ingest_config``.

Every upload path reads the stored value when the upload starts, so a change
applies to the next upload without a restart; ``APSOR_MAX_UPLOAD_BYTES`` is
only the fallback while no row exists.
"""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.knowledge.domain.ingest_config_domain import (
    INGEST_MAX_UPLOAD_BYTES,
    UPLOAD_LIMIT_MAX_BYTES,
    UPLOAD_LIMIT_MIN_BYTES,
)
from tests.conftest import UserClient

INGEST = "/api/v1/settings/ingest"
UPLOAD_LIMIT = "/api/v1/files/upload-limit"
MIB = 1024 * 1024


def _set_limit(client: TestClient, limit: int) -> dict[str, Any]:
    current = client.get(INGEST)
    assert current.status_code == 200, current.text
    stored = client.put(INGEST, json={**current.json()["config"], "max_upload_bytes": limit})
    assert stored.status_code == 200, stored.text
    body: dict[str, Any] = stored.json()
    return body


def test_the_migration_defaults_the_column_to_100_mib(owner_engine: Engine) -> None:
    with owner_engine.begin() as connection:
        connection.execute(text("INSERT INTO ingest_config (id) VALUES (1)"))
        stored = connection.execute(
            text("SELECT max_upload_bytes FROM ingest_config WHERE id = 1")
        ).scalar_one()
    assert stored == INGEST_MAX_UPLOAD_BYTES == 104_857_600


def test_without_a_row_the_environment_value_applies(client: TestClient) -> None:
    settings = client.app.state.settings  # type: ignore[attr-defined]
    assert client.get(UPLOAD_LIMIT).json() == {"max_upload_bytes": settings.max_upload_bytes}
    body = client.get(INGEST).json()
    assert body["defaults"]["max_upload_bytes"] == settings.max_upload_bytes
    assert body["config"]["max_upload_bytes"] == settings.max_upload_bytes


def test_root_updates_validates_and_resets_the_limit(client: TestClient) -> None:
    current = client.get(INGEST).json()["config"]
    for invalid in (UPLOAD_LIMIT_MIN_BYTES - 1, UPLOAD_LIMIT_MAX_BYTES + 1, 0):
        refused = client.put(INGEST, json={**current, "max_upload_bytes": invalid})
        assert refused.status_code == 400, refused.text
        assert refused.json()["error"] == "invalid_request"
        assert "max_upload_bytes" in refused.json()["detail"]

    for edge in (UPLOAD_LIMIT_MIN_BYTES, UPLOAD_LIMIT_MAX_BYTES):
        assert _set_limit(client, edge)["config"]["max_upload_bytes"] == edge
    assert client.get(INGEST).json()["config"]["max_upload_bytes"] == UPLOAD_LIMIT_MAX_BYTES

    reset = client.post(f"{INGEST}/reset")
    assert reset.status_code == 200, reset.text
    settings = client.app.state.settings  # type: ignore[attr-defined]
    assert reset.json()["config"]["max_upload_bytes"] == settings.max_upload_bytes


def test_a_normal_account_reads_the_limit_but_cannot_change_it(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    _set_limit(client, 7 * MIB)
    member = user_client_factory("upload.limit.member")
    read = member.client.get(UPLOAD_LIMIT)
    assert read.status_code == 200, read.text
    assert read.json() == {"max_upload_bytes": 7 * MIB}

    assert member.client.get(INGEST).status_code == 403
    changed = member.client.put(
        INGEST,
        json={**client.get(INGEST).json()["config"], "max_upload_bytes": 50 * MIB},
    )
    assert changed.status_code == 403
    assert client.get(UPLOAD_LIMIT).json() == {"max_upload_bytes": 7 * MIB}


def test_upload_limit_needs_a_signed_in_account(anonymous_client: TestClient) -> None:
    assert anonymous_client.get(UPLOAD_LIMIT).status_code == 401


def test_every_upload_route_enforces_the_stored_limit(client: TestClient) -> None:
    limit = UPLOAD_LIMIT_MIN_BYTES
    _set_limit(client, limit)
    too_large = f"File size {limit + 1} exceeds the {limit}-byte limit."

    at_limit = client.post(
        "/api/v1/files/async",
        data={"path": "/limit/at-limit.txt"},
        files={"file": ("at-limit.txt", b"a" * (limit - 1) + b"\n", "text/plain")},
    )
    assert at_limit.status_code == 202, at_limit.text

    for route, data, files in (
        (
            "/api/v1/files/async",
            {"path": "/limit/async.txt"},
            {"file": ("async.txt", b"b" * (limit + 10), "text/plain")},
        ),
        (
            "/api/v1/files",
            {"path": "/limit/sync.txt"},
            {"file": ("sync.txt", b"c" * (limit + 10), "text/plain")},
        ),
        (
            "/api/v1/files/chat-uploads",
            None,
            {"file": ("chat.png", b"\x89PNG" + b"0" * (limit + 10), "image/png")},
        ),
    ):
        refused = client.post(route, data=data, files=files)
        assert refused.status_code == 413, (route, refused.text)
        assert refused.json()["error"] == "file_too_large"
        assert refused.json()["detail"] == too_large

    # Raising it again applies to the next upload, without a restart.
    _set_limit(client, 2 * limit)
    accepted = client.post(
        "/api/v1/files/async",
        data={"path": "/limit/after-raise.txt"},
        files={"file": ("after-raise.txt", b"d" * (limit + 10), "text/plain")},
    )
    assert accepted.status_code == 202, accepted.text
