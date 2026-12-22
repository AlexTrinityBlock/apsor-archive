"""URL downloads (archive-tools-v42): the download_url tool, the worker, and the API.

Every network exchange is offline: the guarded fetcher runs over an
``httpx2.MockTransport`` with a fake resolver, so the address checks, the
manual redirects, and the streaming all run for real without a socket.
"""

import asyncio
import ipaddress
import json
import time
from collections.abc import AsyncIterator, Callable
from itertools import pairwise
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.infrastructure.net.url_fetcher import GuardedUrlFetcher
from app.module.agent.domain.librarian_access_domain import FILE_CHANGE_TOOLS
from app.module.agent.domain.tool_catalog import TOOL_SPECS
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.dependencies import (
    build_url_download_service,
    build_url_download_worker,
    url_download_limit,
)
from app.module.knowledge.domain.url_download_domain import (
    choose_file_name,
    ingest_view,
    log_url,
    progress_pct,
    validate_download_url,
)
from app.module.knowledge.exception.domain_error import (
    UrlDownloadBlockedAddressError,
    UrlDownloadHttpError,
    UrlDownloadInvalidUrlError,
    UrlDownloadUnsupportedTypeError,
)
from app.module.knowledge.protocol.url_download_protocol import IngestProgress
from app.module.knowledge.repository.url_download_repository import UrlDownloadRepository
from app.module.knowledge.schema.url_download_schema import (
    UrlDownloadProgressEventSchema,
    UrlDownloadSchema,
)
from app.module.knowledge.service.file_service import ALLOWED_EXTENSIONS
from app.module.knowledge.service.url_download_service import (
    UrlDownloadProgressService,
    UrlDownloadWorker,
)
from app.shared.byte_stream import iterate_bytes
from tests.conftest import OWNER_PASSWORD, UserClient
from tests.helpers import create_text

DOWNLOADS = "/api/v1/url-downloads"
CONVERSATIONS = "/api/v1/agent/conversations"
ACCESS = "/api/v1/agent/librarian-access"
APPROVALS = "/api/v1/agent/approvals"
PUBLIC = ipaddress.ip_address("93.184.216.34")
CHUNK = 64 * 1024
MIB = 1024 * 1024

Handler = Callable[[httpx2.Request], httpx2.Response]


# --- fakes --------------------------------------------------------------------------------


def _resolver(addresses: dict[str, str] | None = None) -> Any:
    table = addresses or {}

    async def resolve(host: str, port: int) -> tuple[Any, ...]:
        del port
        return (ipaddress.ip_address(table.get(host, str(PUBLIC))),)

    return resolve


def _fetcher(handler: Handler, addresses: dict[str, str] | None = None) -> GuardedUrlFetcher:
    return GuardedUrlFetcher(
        connect_timeout_seconds=5,
        read_timeout_seconds=5,
        resolver=_resolver(addresses),
        transport_factory=lambda host, address, context: httpx2.MockTransport(handler),
    )


class _RecordingBus:
    """Collects the progress events the worker publishes."""

    def __init__(self) -> None:
        self.events: list[UrlDownloadProgressEventSchema] = []

    async def publish_download(self, event: UrlDownloadProgressEventSchema) -> None:
        self.events.append(event)

    def subscribe_download(self, download_id: int) -> Any:
        raise NotImplementedError


def _worker(client: TestClient, handler: Handler, **overrides: Any) -> UrlDownloadWorker:
    state = client.app.state  # type: ignore[attr-defined]
    state.url_fetcher = _fetcher(handler, overrides.pop("addresses", None))
    worker = build_url_download_worker(state, state.db)
    worker.progress_bus = _RecordingBus()
    worker.progress_interval_seconds = 0.0
    for name, value in overrides.items():
        setattr(worker, name, value)
    return worker


def _bus(worker: UrlDownloadWorker) -> _RecordingBus:
    assert isinstance(worker.progress_bus, _RecordingBus)
    return worker.progress_bus


def _queue(
    client: TestClient,
    user_id: int,
    url: str,
    *,
    role: str = "root",
    folder: str | None = None,
    file_name: str | None = None,
) -> UrlDownloadSchema:
    state = client.app.state  # type: ignore[attr-defined]
    service = build_url_download_service(state, state.db, user_id=user_id, role=role)
    assert client.portal is not None
    return client.portal.call(
        lambda: service.enqueue(url, folder=folder, file_name=file_name, conversation_id=None)
    )


def _run(client: TestClient, worker: UrlDownloadWorker) -> bool:
    assert client.portal is not None
    return bool(client.portal.call(worker.run_once))


def _ingest(client: TestClient, worker: UrlDownloadWorker) -> None:
    assert client.portal is not None
    ingest_worker = client.app.state.ingest_worker  # type: ignore[attr-defined]
    client.portal.call(ingest_worker.run_once)
    client.portal.call(worker.maintain)


def _get(client: TestClient, download_id: int) -> dict[str, Any]:
    response = client.get(f"{DOWNLOADS}/{download_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _row(engine: Engine, download_id: int) -> dict[str, Any]:
    with engine.begin() as connection:
        row = connection.execute(
            text("SELECT * FROM url_download WHERE id = :id"), {"id": download_id}
        ).mappings()
        return dict(row.one())


def _text_body(body: bytes, *, length: bool = True, **headers: str) -> httpx2.Response:
    base = {"content-type": "text/plain; charset=utf-8", **headers}
    if length:
        return httpx2.Response(200, content=body, headers=base)

    async def stream() -> AsyncIterator[bytes]:
        for start in range(0, len(body), CHUNK):
            yield body[start : start + CHUNK]

    return httpx2.Response(200, content=stream(), headers=base)


# --- domain --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        ("ftp://example.com/a.txt", UrlDownloadInvalidUrlError),
        ("https://user:secret@example.com/a.txt", UrlDownloadInvalidUrlError),
        ("not a url", UrlDownloadInvalidUrlError),
        ("http://localhost/a.txt", UrlDownloadBlockedAddressError),
        ("http://127.0.0.1/a.txt", UrlDownloadBlockedAddressError),
        ("http://10.1.2.3/a.txt", UrlDownloadBlockedAddressError),
        ("http://169.254.169.254/latest", UrlDownloadBlockedAddressError),
        ("http://[::1]/a.txt", UrlDownloadBlockedAddressError),
        ("http://printer.local/a.txt", UrlDownloadBlockedAddressError),
    ],
)
def test_url_text_is_refused_before_anything_is_queued(raw: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        validate_download_url(raw)


def test_url_is_normalized_and_logged_without_its_path() -> None:
    url = validate_download_url("HTTPS://Example.COM:443/a/b.pdf?token=s3cret#part")
    assert url == "https://example.com/a/b.pdf?token=s3cret"
    assert log_url(url) == "https://example.com"


def test_file_names_follow_request_then_server_then_url() -> None:
    allowed = frozenset(ALLOWED_EXTENSIONS)

    def choose(**kwargs: Any) -> str:
        values: dict[str, Any] = {
            "requested": None,
            "disposition": None,
            "url": "https://example.com/files/report.pdf",
            "content_type": "application/pdf",
        }
        values.update(kwargs)
        return choose_file_name(allowed_extensions=allowed, **values)

    assert choose() == "report.pdf"
    assert choose(requested="mine.txt") == "mine.txt"
    assert choose(disposition='attachment; filename="paper.pdf"') == "paper.pdf"
    assert choose(url="https://example.com/", content_type="text/plain") == "download.txt"
    assert choose(url="https://example.com/view.php", content_type="text/html") == "view.php.html"
    with pytest.raises(UrlDownloadUnsupportedTypeError):
        choose(requested="tool.exe")
    with pytest.raises(UrlDownloadUnsupportedTypeError):
        choose(url="https://example.com/tool.exe", content_type="application/octet-stream")


def test_progress_is_a_percentage_only_when_the_size_is_known() -> None:
    assert progress_pct(50, 200) == 25
    assert progress_pct(500, None) is None
    assert progress_pct(10, 10) == 100


# --- the guarded fetcher -------------------------------------------------------------------


async def _open(fetcher: GuardedUrlFetcher, url: str) -> tuple[str, bytes]:
    async with fetcher.open(url) as body:
        data = b"".join([chunk async for chunk in body.chunks()])
        return body.head.final_url, data


def test_a_host_resolving_to_a_private_address_is_refused() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return _text_body(b"secret")

    fetcher = _fetcher(handler, {"intranet.example.com": "192.168.1.5"})
    with pytest.raises(UrlDownloadBlockedAddressError):
        asyncio.run(_open(fetcher, "https://intranet.example.com/a.txt"))
    assert seen == []


def test_every_redirect_hop_is_vetted_again() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "public.example.com":
            return httpx2.Response(302, headers={"location": "https://inside.example.com/x"})
        return _text_body(b"secret")

    fetcher = _fetcher(handler, {"inside.example.com": "10.0.0.7"})
    with pytest.raises(UrlDownloadBlockedAddressError):
        asyncio.run(_open(fetcher, "https://public.example.com/a.txt"))
    literal = _fetcher(
        lambda request: httpx2.Response(301, headers={"location": "http://127.0.0.1/admin"})
    )
    with pytest.raises(UrlDownloadBlockedAddressError):
        asyncio.run(_open(literal, "https://public.example.com/a.txt"))


def test_redirects_are_followed_by_hand_without_downgrade_and_within_the_limit() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/start":
            return httpx2.Response(307, headers={"location": "/final.txt"})
        return _text_body(b"hello")

    final_url, data = asyncio.run(_open(_fetcher(handler), "https://example.com/start"))
    assert final_url == "https://example.com/final.txt" and data == b"hello"

    downgrade = _fetcher(
        lambda request: httpx2.Response(302, headers={"location": "http://example.com/a"})
    )
    with pytest.raises(UrlDownloadInvalidUrlError):
        asyncio.run(_open(downgrade, "https://example.com/a"))

    def loop(request: httpx2.Request) -> httpx2.Response:
        hop = int(request.url.path.strip("/") or 0)
        return httpx2.Response(302, headers={"location": f"/{hop + 1}"})

    with pytest.raises(UrlDownloadHttpError):
        asyncio.run(_open(_fetcher(loop), "https://example.com/0"))


def test_a_non_success_status_is_an_http_error() -> None:
    fetcher = _fetcher(lambda request: httpx2.Response(404))
    with pytest.raises(UrlDownloadHttpError) as caught:
        asyncio.run(_open(fetcher, "https://example.com/missing.txt"))
    assert caught.value.code == "url_download_http_error"


# --- the worker ----------------------------------------------------------------------------


def test_a_download_with_a_known_size_reports_a_percentage_and_becomes_a_file(
    client: TestClient, root_account: UserClient
) -> None:
    payload = b"Notes fetched from the web.\n" * 20
    worker = _worker(client, lambda request: _text_body(payload))
    queued = _queue(client, root_account.user_id, "https://example.com/files/notes.txt")
    assert queued.status == "queued" and queued.target_path == "/Downloads/notes.txt"

    assert _run(client, worker)
    current = _get(client, queued.id)
    assert current["status"] == "ingesting"
    assert current["bytes_total"] == len(payload) and current["bytes_done"] == len(payload)
    assert current["progress_pct"] == 100
    assert current["file_id"] is not None and current["ingest_job_id"] is not None
    statuses = [event.status for event in _bus(worker).events]
    assert statuses[0] == "downloading" and statuses[-1] == "ingesting"
    assert all(event.bytes_total == len(payload) for event in _bus(worker).events[1:])

    _ingest(client, worker)
    ready = _get(client, queued.id)
    assert ready["status"] == "ready" and ready["finished_at"] is not None
    assert ready["file_id"] == current["file_id"]
    stored = client.get(f"/api/v1/files/{ready['file_id']}")
    assert stored.status_code == 200, stored.text
    assert stored.json()["raw_file_path"] == "/Downloads/notes.txt"


def test_the_default_folder_is_the_downloads_system_folder(
    client: TestClient, root_account: UserClient
) -> None:
    # An ordinary root folder at the canonical path becomes the system folder.
    created = client.post("/api/v1/folders", json={"path": "/Downloads"})
    assert created.status_code == 201, created.text
    assert created.json()["system_role"] is None
    worker = _worker(client, lambda request: _text_body(b"First."))
    first = _queue(client, root_account.user_id, "https://example.com/first.txt")
    assert first.folder_path == "/Downloads"
    _run(client, worker)
    _ingest(client, worker)
    assert _get(client, first.id)["target_path"] == "/Downloads/first.txt"
    listing = client.get("/api/v1/paths", params={"path": "/", "path_depth": 1}).json()
    [downloads] = [item for item in listing["directories"] if item["path"] == "/Downloads"]
    assert downloads == {**created.json(), "system_role": "downloads"}
    locked = client.post("/api/v1/folders/rename", json={"path": "/Downloads", "new_name": "Old"})
    assert locked.status_code == 409 and locked.json()["error"] == "system_folder_locked"

    # An explicit folder still works and never touches the role.
    other = _queue(client, root_account.user_id, "https://example.com/second.txt", folder="/Papers")
    _run(client, worker)
    _ingest(client, worker)
    assert _get(client, other.id)["target_path"] == "/Papers/second.txt"


def test_a_missing_downloads_folder_is_created_by_role(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    worker = _worker(client, lambda request: _text_body(b"Fresh."))
    queued = _queue(client, root_account.user_id, "https://example.com/fresh.txt")
    _run(client, worker)
    _ingest(client, worker)
    assert _get(client, queued.id)["status"] == "ready"
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT path, depth, system_role FROM folder WHERE system_role IS NOT NULL")
        ).all()
    assert rows == [("/Downloads", 1, "downloads")]


def test_a_taken_name_gets_a_number(client: TestClient, root_account: UserClient) -> None:
    create_text(client, "/Papers/notes.txt", "Already here.")
    worker = _worker(client, lambda request: _text_body(b"New notes."))
    queued = _queue(client, root_account.user_id, "https://example.com/notes.txt", folder="/Papers")
    _run(client, worker)
    _ingest(client, worker)
    ready = _get(client, queued.id)
    assert ready["status"] == "ready"
    assert ready["target_path"] == "/Papers/notes (2).txt"
    assert ready["file_name"] == "notes (2).txt"


def test_a_download_of_unknown_size_advances_bytes_without_a_percentage(
    client: TestClient, root_account: UserClient
) -> None:
    payload = b"x" * (CHUNK * 3)
    worker = _worker(client, lambda request: _text_body(payload, length=False))
    queued = _queue(client, root_account.user_id, "https://example.com/stream.txt")
    _run(client, worker)

    progress = [event for event in _bus(worker).events if event.status == "downloading"]
    done = [event.bytes_done for event in progress]
    assert done == sorted(done) and done[-1] == len(payload) and len(set(done)) >= 3
    assert all(event.bytes_total is None for event in progress)
    current = _get(client, queued.id)
    assert current["status"] == "ingesting"
    assert current["bytes_total"] is None and current["progress_pct"] is None
    assert current["bytes_done"] == len(payload)


def test_a_declared_size_over_the_limit_is_refused_before_reading(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    worker = _worker(client, lambda request: _text_body(b"y" * 2048), max_bytes=1024)
    queued = _queue(client, root_account.user_id, "https://example.com/big.txt")
    _run(client, worker)
    failed = _get(client, queued.id)
    assert failed["status"] == "failed" and failed["error_code"] == "url_download_too_large"
    assert _row(owner_engine, queued.id)["storage_key"] is None


def test_a_stream_over_the_limit_is_aborted_and_its_partial_bytes_removed(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    worker = _worker(
        client, lambda request: _text_body(b"z" * (CHUNK * 4), length=False), max_bytes=CHUNK * 2
    )
    deleted: list[str] = []
    storage = client.app.state.storage  # type: ignore[attr-defined]
    original = storage.delete

    async def recording(key: str, *, backend: str | None = None) -> None:
        deleted.append(key)
        await original(key, backend=backend)

    storage.delete = recording
    queued = _queue(client, root_account.user_id, "https://example.com/huge.txt")
    _run(client, worker)
    failed = _get(client, queued.id)
    assert failed["status"] == "failed" and failed["error_code"] == "url_download_too_large"
    assert _row(owner_engine, queued.id)["storage_key"] is None
    # The attempt's object was dropped, and nothing of it is left on disk.
    assert len(deleted) == 1
    data_dir = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    name = deleted[0].rsplit("/", 1)[-1]
    assert not [path for path in data_dir.rglob("*") if path.name.startswith(name)]


def test_an_http_error_fails_the_download_with_its_code(
    client: TestClient, root_account: UserClient
) -> None:
    worker = _worker(client, lambda request: httpx2.Response(403))
    queued = _queue(client, root_account.user_id, "https://example.com/private.txt")
    _run(client, worker)
    failed = _get(client, queued.id)
    assert failed["status"] == "failed" and failed["error_code"] == "url_download_http_error"
    assert "403" in failed["error_detail"]


def test_cancel_stops_a_running_download_between_chunks(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    holder: dict[str, int] = {}
    state = client.app.state  # type: ignore[attr-defined]
    downloads = build_url_download_service(
        state, state.db, user_id=root_account.user_id, role="root"
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        async def stream() -> AsyncIterator[bytes]:
            for index in range(6):
                if index == 2:
                    asked = await downloads.cancel(holder["id"])
                    assert asked.status == "downloading" and asked.cancel_requested
                yield b"c" * CHUNK

        return httpx2.Response(200, content=stream(), headers={"content-type": "text/plain"})

    worker = _worker(client, handler)
    queued = _queue(client, root_account.user_id, "https://example.com/slow.txt")
    holder["id"] = queued.id
    _run(client, worker)
    canceled = _get(client, queued.id)
    assert canceled["status"] == "canceled"
    assert canceled["error_code"] == "url_download_canceled"
    assert canceled["bytes_done"] < CHUNK * 6
    assert _row(owner_engine, queued.id)["storage_key"] is None


def test_cancel_is_idempotent_and_a_queued_download_never_starts(
    client: TestClient, root_account: UserClient
) -> None:
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return _text_body(b"never")

    worker = _worker(client, handler)
    queued = _queue(client, root_account.user_id, "https://example.com/later.txt")
    first = client.post(f"{DOWNLOADS}/{queued.id}/cancel")
    second = client.post(f"{DOWNLOADS}/{queued.id}/cancel")
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "canceled"
    assert first.json()["finished_at"] == second.json()["finished_at"]
    assert not _run(client, worker)
    assert calls == []


def test_a_lost_lease_is_requeued_and_fails_after_the_last_attempt(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    worker = _worker(client, lambda request: _text_body(b"unused"))
    queued = _queue(client, root_account.user_id, "https://example.com/lease.txt")
    assert client.portal is not None
    for attempt in range(1, 4):
        claimed = client.portal.call(worker._claim)
        assert claimed is not None and claimed.download_id == queued.id
        assert claimed.attempt == attempt
        # Another claim sees nothing while the lease holds.
        assert client.portal.call(worker._claim) is None
        with owner_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE url_download SET lease_expires_at = now() - interval '1 minute', "
                    "bytes_done = 10 WHERE id = :id"
                ),
                {"id": queued.id},
            )
        assert client.portal.call(worker.recover_stale) == 1
        row = _row(owner_engine, queued.id)
        if attempt < 3:
            assert row["status"] == "queued" and row["bytes_done"] == 0
            assert row["attempt_token"] is None
        else:
            assert row["status"] == "failed" and row["error_code"] == "url_download_failed"
    # A late write of the lost attempt is fenced off.
    assert client.portal.call(worker._claim) is None


def test_the_byte_cap_never_exceeds_the_upload_limit(client: TestClient) -> None:
    settings = client.app.state.settings  # type: ignore[attr-defined]
    for upload_limit in (MIB, settings.url_download_max_bytes * 2):
        assert url_download_limit(settings, upload_limit) == min(
            settings.url_download_max_bytes, upload_limit
        )


def test_the_worker_caps_each_attempt_at_the_stored_upload_limit(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    current = client.get("/api/v1/settings/ingest").json()["config"]
    lowered = client.put("/api/v1/settings/ingest", json={**current, "max_upload_bytes": MIB})
    assert lowered.status_code == 200, lowered.text
    # The worker keeps its environment download cap; the upload limit stored
    # now is read when the attempt starts.
    worker = _worker(client, lambda request: _text_body(b"y" * (MIB + 1)))
    assert worker.max_bytes > MIB
    queued = _queue(client, root_account.user_id, "https://example.com/over.txt")
    _run(client, worker)
    failed = _get(client, queued.id)
    assert failed["status"] == "failed" and failed["error_code"] == "url_download_too_large"
    assert _row(owner_engine, queued.id)["storage_key"] is None


# --- API -----------------------------------------------------------------------------------


def test_downloads_are_private_to_their_account(
    client: TestClient,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
    client_factory: Callable[[], TestClient],
) -> None:
    queued = _queue(client, root_account.user_id, "https://example.com/mine.txt")
    other = user_client_factory("downloads.other")
    for response in (
        other.client.get(f"{DOWNLOADS}/{queued.id}"),
        other.client.get(f"{DOWNLOADS}/{queued.id}/events"),
        other.client.post(f"{DOWNLOADS}/{queued.id}/cancel"),
    ):
        assert response.status_code == 404, response.text
        assert response.json()["error"] == "url_download_not_found"
    assert other.client.get(DOWNLOADS).json()["downloads"] == []
    assert _get(client, queued.id)["status"] == "queued"
    assert client_factory().get(f"{DOWNLOADS}/{queued.id}").status_code == 401
    listed = client.get(DOWNLOADS).json()["downloads"]
    assert [item["id"] for item in listed] == [queued.id]


def test_the_event_stream_sends_a_snapshot_and_ends_at_a_terminal_status(
    client: TestClient, root_account: UserClient
) -> None:
    queued = _queue(client, root_account.user_id, "https://example.com/done.txt")
    client.post(f"{DOWNLOADS}/{queued.id}/cancel")
    with client.stream("GET", f"{DOWNLOADS}/{queued.id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    frames = [frame for frame in body.split("\n\n") if frame.startswith("event:")]
    assert len(frames) == 1
    name, data = frames[0].split("\n", 1)
    assert name == "event: snapshot"
    payload = json.loads(data.removeprefix("data: "))
    assert payload["status"] == "canceled" and payload["id"] == queued.id


def test_the_event_stream_polls_without_a_bus_until_the_download_ends(
    client: TestClient, root_account: UserClient
) -> None:
    queued = _queue(client, root_account.user_id, "https://example.com/watch.txt")
    state = client.app.state  # type: ignore[attr-defined]
    database = state.db
    service = UrlDownloadProgressService(
        user_id=root_account.user_id,
        session_scope=lambda: database.user_session(root_account.user_id, "root"),
        repository=UrlDownloadRepository,
        progress_bus=None,
        poll_seconds=0.02,
    )
    downloads = build_url_download_service(
        state, database, user_id=root_account.user_id, role="root"
    )

    async def watch() -> list[str]:
        frames: list[str] = []

        async def cancel_soon() -> None:
            await asyncio.sleep(0.1)
            await downloads.cancel(queued.id)

        task = asyncio.create_task(cancel_soon())
        async with asyncio.timeout(10):
            async for frame in service.stream(queued.id):
                frames.append(frame)
        await task
        return frames

    assert client.portal is not None
    frames = client.portal.call(watch)
    assert frames[0].startswith("event: snapshot") and '"status":"queued"' in frames[0]
    assert frames[-1].startswith("event: progress") and '"status":"canceled"' in frames[-1]


# --- ingest progress -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "total", "contextualized", "embedded", "stage", "skipped"),
    [
        ("queued", None, None, None, "queued", False),
        ("parsing", None, None, None, "chunking", False),
        ("chunking", 549, None, None, "chunking", False),
        ("chunking", 549, 312, None, "contextualizing", False),
        ("embedding", 549, 549, 96, "embedding", False),
        ("embedding", 549, None, 96, "embedding", True),
        ("summarizing", 549, None, 549, "finishing", True),
        ("ready", 549, 549, 549, "done", False),
        ("ready", 549, None, 549, "done", True),
        ("failed", 549, None, None, "failed", False),
    ],
)
def test_ingest_stage_and_counts_follow_the_job_row(
    status: str,
    total: int | None,
    contextualized: int | None,
    embedded: int | None,
    stage: str,
    skipped: bool,
) -> None:
    view = ingest_view(IngestProgress(1, status, total, contextualized, embedded))
    assert (view.stage, view.context_skipped) == (stage, skipped)
    assert (view.chunks_total, view.contextualized, view.embedded) == (
        total,
        contextualized,
        embedded,
    )


def _set_job(engine: Engine, job_id: int, **columns: Any) -> None:
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    with engine.begin() as connection:
        connection.execute(
            text(f"UPDATE file_ingest_job SET {assignments} WHERE id = :job_id"),
            {**columns, "job_id": job_id},
        )


def test_the_api_reports_ingest_progress_from_the_job_row(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    worker = _worker(client, lambda request: _text_body(b"Some text.\n" * 30))
    queued = _queue(client, root_account.user_id, "https://example.com/progress.txt")
    assert queued.ingest is None
    assert _get(client, queued.id)["ingest"] is None

    assert _run(client, worker)
    current = _get(client, queued.id)
    assert current["ingest"] == {
        "stage": "queued",
        "chunks_total": None,
        "contextualized": None,
        "embedded": None,
        "context_skipped": False,
    }

    job_id = current["ingest_job_id"]
    _set_job(owner_engine, job_id, status="chunking", chunks_total=549, chunks_contextualized=312)
    expected = {
        "stage": "contextualizing",
        "chunks_total": 549,
        "contextualized": 312,
        "embedded": None,
        "context_skipped": False,
    }
    assert _get(client, queued.id)["ingest"] == expected
    listed = client.get(DOWNLOADS).json()["downloads"]
    assert [item["ingest"] for item in listed] == [expected]
    cancelled = client.post(f"{DOWNLOADS}/{queued.id}/cancel").json()
    assert cancelled["status"] == "ingesting" and cancelled["ingest"] == expected

    _set_job(owner_engine, job_id, status="queued", chunks_total=None, chunks_contextualized=None)
    _ingest(client, worker)
    ready = _get(client, queued.id)
    assert ready["status"] == "ready"
    assert ready["ingest"]["stage"] == "done"
    assert ready["ingest"]["chunks_total"] == ready["ingest"]["embedded"]


class _IngestHints:
    """An ingest bus whose every subscription yields a hint per ``fire()``."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[None] = asyncio.Queue()

    def fire(self) -> None:
        self.queue.put_nowait(None)

    def subscribe(self, job_id: int) -> Any:
        queue = self.queue

        class _Subscription:
            async def __aenter__(self) -> AsyncIterator[None]:
                async def events() -> AsyncIterator[None]:
                    while True:
                        yield await queue.get()

                return events()

            async def __aexit__(self, *exc: object) -> None:
                return None

        return _Subscription()


def test_the_stream_sends_throttled_ingest_frames_until_the_download_is_ready(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    worker = _worker(client, lambda request: _text_body(b"Some text.\n" * 30))
    queued = _queue(client, root_account.user_id, "https://example.com/stream.txt")
    assert _run(client, worker)
    job_id = _get(client, queued.id)["ingest_job_id"]
    state = client.app.state  # type: ignore[attr-defined]
    hints = _IngestHints()
    service = UrlDownloadProgressService(
        user_id=root_account.user_id,
        session_scope=lambda: state.db.user_session(root_account.user_id, "root"),
        repository=UrlDownloadRepository,
        progress_bus=None,
        ingest_bus=hints,  # type: ignore[arg-type]
        keepalive_seconds=0.3,
        poll_seconds=0.05,
        frame_interval_seconds=0.2,
    )
    updates = 30

    async def drive() -> None:
        await asyncio.sleep(0.1)
        _set_job(owner_engine, job_id, status="chunking", chunks_total=updates)
        for done in range(1, updates + 1):
            _set_job(owner_engine, job_id, chunks_contextualized=done)
            hints.fire()
            await asyncio.sleep(0.01)
        _set_job(owner_engine, job_id, status="embedding", chunks_embedded=updates)
        hints.fire()
        await asyncio.sleep(1.0)
        _set_job(owner_engine, job_id, status="ready")
        hints.fire()
        await asyncio.to_thread(client.portal.call, worker.maintain)  # type: ignore[union-attr]

    async def watch() -> list[tuple[float, str]]:
        seen: list[tuple[float, str]] = []
        task = asyncio.create_task(drive())
        async with asyncio.timeout(20):
            async for frame in service.stream(queued.id):
                seen.append((time.monotonic(), frame))
        await task
        return seen

    assert client.portal is not None
    seen = client.portal.call(watch)
    frames = [frame for _, frame in seen]
    assert frames[0].startswith("event: snapshot") and '"stage":"queued"' in frames[0]
    assert frames[-1].startswith("event: progress") and '"status":"ready"' in frames[-1]
    assert '"stage":"done"' in frames[-1]
    progress = [
        (at, json.loads(f.split("data: ", 1)[1])) for at, f in seen if "event: progress" in f
    ]
    counts = [p["ingest"]["contextualized"] for _, p in progress if p["ingest"]["contextualized"]]
    assert counts == sorted(counts)  # never backwards
    # Thirty rapid updates collapse to a few frames, spaced by the interval.
    understand = [p for _, p in progress if p["ingest"]["stage"] == "contextualizing"]
    assert 1 <= len(understand) <= updates // 3
    gaps = [b[0] - a[0] for a, b in pairwise(progress)]
    assert all(gap >= 0.15 for gap in gaps)
    assert any(f.startswith(": keepalive") for f in frames)


# --- the agent tool ------------------------------------------------------------------------


def _turn(client: TestClient, scripted: list[Any]) -> dict[str, Any]:
    client.app.state.agent_chat_generator = FakeChatGenerator(scripted)  # type: ignore[attr-defined]
    conversation = client.post(CONVERSATIONS, json={"title": "Downloads"}).json()
    response = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": "Save that paper."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    body["conversation_id"] = conversation["id"]
    return body


def _result_entry(body: dict[str, Any]) -> dict[str, Any]:
    return next(
        entry
        for entry in body["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "download_url"
    )


def _ask_before_write(client: TestClient, value: bool) -> None:
    payload = {"ask_before_write": value, "ask_before_move": False, "ask_before_trash": False}
    assert client.put(ACCESS, json=payload).status_code == 200


def test_the_tool_is_a_library_write_in_the_catalog() -> None:
    spec = next(spec for spec in TOOL_SPECS if spec.name == "download_url")
    assert set(spec.args_model.model_fields) == {"url", "folder", "file_name"}
    assert "download_url" in FILE_CHANGE_TOOLS


def test_the_tool_queues_and_returns_the_download_id_at_once(client: TestClient) -> None:
    _ask_before_write(client, False)
    body = _turn(
        client,
        [
            tool_call_result(
                "download_url",
                {"url": "https://example.com/papers/attention.pdf", "folder": "/Papers"},
            ),
            text_result("Queued."),
        ],
    )
    entry = _result_entry(body)
    data = entry["data"]
    assert data["status"] == "ok"
    download_id = data["download_id"]
    assert isinstance(download_id, int)
    assert data["download"]["status"] == "queued"
    assert data["download"]["conversation_id"] == body["conversation_id"]
    model = str(entry["model"])
    assert f'<download id="dl_{download_id}" download_id="{download_id}" status="queued"' in model
    assert 'path="/Papers/attention.pdf"' in model and "<download_note>" in model
    stored = _get(client, download_id)
    assert stored["status"] == "queued" and stored["target_path"] == "/Papers/attention.pdf"
    listed = client.get(DOWNLOADS, params={"conversation_id": body["conversation_id"]})
    assert [item["id"] for item in listed.json()["downloads"]] == [download_id]


def test_a_blocked_url_fails_the_call_without_asking(client: TestClient) -> None:
    _ask_before_write(client, True)
    body = _turn(
        client,
        [
            tool_call_result("download_url", {"url": "http://192.168.0.1/router.cfg"}),
            text_result("Cannot."),
        ],
    )
    assert body.get("pending_approvals", []) == []
    data = _result_entry(body)["data"]
    assert data["status"] == "error"
    assert data["error_code"] == "url_download_blocked_address"
    assert client.get(DOWNLOADS).json()["downloads"] == []


def test_ask_before_write_shows_the_url_and_destination_then_queues_on_approval(
    client: TestClient,
) -> None:
    _ask_before_write(client, True)
    body = _turn(
        client,
        [
            tool_call_result(
                "download_url",
                {"url": "https://example.com/r?id=7", "file_name": "report.pdf"},
            ),
            text_result("Waiting."),
        ],
    )
    [approval] = body["pending_approvals"]
    preview = approval["preview"]
    assert preview["mode"] == "url_download" and preview["tool"] == "download_url"
    assert preview["url"] == "https://example.com/r?id=7"
    assert preview["host"] == "example.com"
    assert preview["target_path"] == "/Downloads/report.pdf"
    assert client.get(DOWNLOADS).json()["downloads"] == []
    approved = client.post(
        f"{APPROVALS}/{approval['id']}/approve", headers={"Accept": "application/json"}
    )
    assert approved.status_code == 200, approved.text
    [queued] = client.get(DOWNLOADS).json()["downloads"]
    assert queued["status"] == "queued" and queued["file_name"] == "report.pdf"


# --- account deletion ----------------------------------------------------------------------


def test_deleting_an_account_removes_its_downloads_and_partial_bytes(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = user_client_factory("downloads.alice")
    queued = _queue(alice.client, alice.user_id, "https://example.com/part.txt", role="user")
    storage = client.app.state.storage  # type: ignore[attr-defined]
    key = f"{alice.user_id}/partial-download.txt"
    assert client.portal is not None
    client.portal.call(lambda: storage.save_stream(key, iterate_bytes(b"partial"), backend="local"))
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE url_download SET status = 'downloading', storage_key = :key, "
                "storage_backend = 'local', attempts = 1, "
                "lease_expires_at = now() - interval '1 minute' WHERE id = :id"
            ),
            {"key": key, "id": queued.id},
        )
    deleted: list[str] = []
    original = storage.delete

    async def recording(name: str, *, backend: str | None = None) -> None:
        deleted.append(name)
        await original(name, backend=backend)

    monkeypatch.setattr(storage, "delete", recording)
    assert client.post(f"/api/v1/accounts/{alice.user_id}/disable").status_code == 200
    response = client.post(
        f"/api/v1/accounts/{alice.user_id}/delete",
        json={"username": alice.username, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 204, response.text
    assert key in deleted
    with owner_engine.begin() as connection:
        left = connection.execute(
            text("SELECT count(*) FROM url_download WHERE user_id = :id"), {"id": alice.user_id}
        ).scalar_one()
    assert left == 0


def test_a_running_download_blocks_account_deletion(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    bob = user_client_factory("downloads.bob")
    queued = _queue(bob.client, bob.user_id, "https://example.com/busy.txt", role="user")
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE url_download SET status = 'downloading', attempts = 1, "
                "attempt_token = 'x', lease_expires_at = now() + interval '5 minutes' "
                "WHERE id = :id"
            ),
            {"id": queued.id},
        )
    assert client.post(f"/api/v1/accounts/{bob.user_id}/disable").status_code == 200
    response = client.post(
        f"/api/v1/accounts/{bob.user_id}/delete",
        json={"username": bob.username, "password": OWNER_PASSWORD},
    )
    assert (response.status_code, response.json()["error"]) == (409, "account_busy")
