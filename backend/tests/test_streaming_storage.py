"""Chunked uploads and downloads: S3 multipart, local atomic writes, range reads.

Every object-storage test uses an in-memory fake S3 client; nothing reaches a
real bucket. The API tests run against the disposable test database and the
local storage adapter.
"""

import asyncio
import hashlib
import io
import os
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.infrastructure.config.settings import Settings
from app.infrastructure.files import s3_storage
from app.infrastructure.files.local_storage import LocalFileStorage
from app.infrastructure.files.s3_storage import S3ObjectStorage
from app.infrastructure.files.storage_errors import (
    StorageObjectMissingError,
    StorageRangeNotSatisfiableError,
    StorageUnavailableError,
)
from app.shared.byte_stream import StreamLimitExceeded, iterate_bytes, limit_stream

PART = 16


class _Body:
    """A botocore-like streaming body over bytes."""

    def __init__(self, data: bytes) -> None:
        self._stream = io.BytesIO(data)
        self.closed = False
        self.reads: list[int] = []

    def read(self, amount: int | None = None) -> bytes:
        self.reads.append(-1 if amount is None else amount)
        return self._stream.read(amount)

    def close(self) -> None:
        self.closed = True


class _MultipartS3:
    """In-memory S3 with put, multipart, ranged get, and failure switches."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.uploads: dict[str, dict[int, bytes]] = {}
        self.calls: list[str] = []
        self.aborted: list[str] = []
        self.completed: list[list[dict[str, Any]]] = []
        self.fail_part: int | None = None
        self.bodies: list[_Body] = []

    @staticmethod
    def _error(code: str, status: int) -> ClientError:
        return ClientError(
            {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
            "S3Operation",
        )

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.calls.append("put_object")
        self.objects[Key] = bytes(Body)

    def create_multipart_upload(self, *, Bucket: str, Key: str) -> dict[str, str]:
        self.calls.append("create_multipart_upload")
        upload_id = f"upload-{len(self.uploads) + 1}"
        self.uploads[upload_id] = {}
        return {"UploadId": upload_id}

    def upload_part(
        self,
        *,
        Bucket: str,
        Key: str,
        UploadId: str,
        PartNumber: int,
        Body: bytes,
    ) -> dict[str, str]:
        self.calls.append(f"upload_part:{PartNumber}:{len(Body)}")
        if self.fail_part == PartNumber:
            raise self._error("SlowDown", 503)
        self.uploads[UploadId][PartNumber] = bytes(Body)
        return {"ETag": f'"etag-{PartNumber}"'}

    def complete_multipart_upload(
        self,
        *,
        Bucket: str,
        Key: str,
        UploadId: str,
        MultipartUpload: dict[str, list[dict[str, Any]]],
    ) -> None:
        self.calls.append("complete_multipart_upload")
        parts = MultipartUpload["Parts"]
        self.completed.append(parts)
        stored = self.uploads.pop(UploadId)
        self.objects[Key] = b"".join(stored[part["PartNumber"]] for part in parts)

    def abort_multipart_upload(self, *, Bucket: str, Key: str, UploadId: str) -> None:
        self.calls.append("abort_multipart_upload")
        self.aborted.append(UploadId)
        self.uploads.pop(UploadId, None)

    def get_object(self, *, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        if Key not in self.objects:
            raise self._error("NoSuchKey", 404)
        data = self.objects[Key]
        if Range is None:
            body = _Body(data)
            self.bodies.append(body)
            return {"Body": body, "ContentLength": len(data)}
        first_text, last_text = Range.removeprefix("bytes=").split("-")
        first = int(first_text)
        last = min(int(last_text), len(data) - 1) if last_text else len(data) - 1
        body = _Body(data[first : last + 1])
        self.bodies.append(body)
        return {
            "Body": body,
            "ContentLength": last - first + 1,
            "ContentRange": f"bytes {first}-{last}/{len(data)}",
        }

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, int]:
        if Key not in self.objects:
            raise self._error("404", 404)
        return {"ContentLength": len(self.objects[Key])}


def _s3(fake: _MultipartS3, monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> S3ObjectStorage:
    monkeypatch.setattr(s3_storage, "_CLIENT_CACHE", {})
    values: dict[str, Any] = {
        "endpoint_url": "http://object-store.invalid:9000",
        "bucket": "test-bucket",
        "access_key_id": SecretStr("access"),
        "secret_access_key": SecretStr("secret"),
        "client_factory": lambda *_args, **_kwargs: fake,
        "part_bytes": PART,
        "chunk_bytes": 5,
    }
    values.update(overrides)
    return S3ObjectStorage(**values)


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def test_default_part_size_meets_the_s3_minimum() -> None:
    assert s3_storage.MULTIPART_PART_BYTES == 8 * 1024 * 1024
    assert s3_storage.MULTIPART_PART_BYTES >= 5 * 1024 * 1024


def test_s3_stream_splits_into_parts_and_completes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uneven input chunks become full parts plus one short final part."""
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)
    payload = bytes(range(40))

    saved = asyncio.run(
        storage.save_stream("users/1/a.bin", _chunks(payload[:7], payload[7:30], payload[30:]))
    )

    assert saved.size == 40
    assert saved.sha256 == hashlib.sha256(payload).hexdigest()
    assert fake.calls == [
        "create_multipart_upload",
        "upload_part:1:16",
        "upload_part:2:16",
        "upload_part:3:8",
        "complete_multipart_upload",
    ]
    assert fake.completed == [
        [
            {"ETag": '"etag-1"', "PartNumber": 1},
            {"ETag": '"etag-2"', "PartNumber": 2},
            {"ETag": '"etag-3"', "PartNumber": 3},
        ]
    ]
    assert fake.objects["users/1/a.bin"] == payload
    assert fake.uploads == {}


def test_s3_exact_part_multiple_sends_no_empty_final_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)
    payload = b"x" * (PART * 2)

    asyncio.run(storage.save_stream("users/1/b.bin", _chunks(payload)))

    assert fake.calls == [
        "create_multipart_upload",
        "upload_part:1:16",
        "upload_part:2:16",
        "complete_multipart_upload",
    ]
    assert fake.objects["users/1/b.bin"] == payload


def test_s3_small_object_uses_one_put(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream shorter than one part never starts a multipart upload."""
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)

    saved = asyncio.run(storage.save_stream("users/1/small.txt", _chunks(b"hello ", b"world")))
    empty = asyncio.run(storage.save_stream("users/1/empty.txt", _chunks()))
    # The bytes API rides on the same path.
    assert asyncio.run(storage.save("users/1/bytes.txt", b"tiny")) == "users/1/bytes.txt"

    assert saved.size == 11
    assert empty.size == 0
    assert fake.calls == ["put_object", "put_object", "put_object"]
    assert fake.objects["users/1/small.txt"] == b"hello world"
    assert fake.objects["users/1/empty.txt"] == b""


def test_s3_aborts_when_the_source_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)

    async def broken() -> AsyncIterator[bytes]:
        yield b"a" * (PART + 3)
        raise RuntimeError("client went away")

    with pytest.raises(RuntimeError, match="client went away"):
        asyncio.run(storage.save_stream("users/1/c.bin", broken()))

    assert fake.calls[-1] == "abort_multipart_upload"
    assert fake.aborted == ["upload-1"]
    assert "complete_multipart_upload" not in fake.calls
    assert "users/1/c.bin" not in fake.objects


def test_s3_aborts_when_the_size_limit_is_exceeded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit error propagates unchanged after the multipart upload is aborted."""
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)
    payload = b"z" * (PART * 3)

    with pytest.raises(StreamLimitExceeded) as exceeded:
        asyncio.run(
            storage.save_stream(
                "users/1/big.bin",
                limit_stream(iterate_bytes(payload, 10), PART * 2),
            )
        )

    assert exceeded.value.limit == PART * 2
    assert exceeded.value.seen == PART * 2 + 8
    assert fake.aborted == ["upload-1"]
    assert "complete_multipart_upload" not in fake.calls
    assert fake.objects == {}


def test_s3_aborts_and_hides_provider_errors_when_a_part_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _MultipartS3()
    fake.fail_part = 2
    storage = _s3(fake, monkeypatch)

    with pytest.raises(StorageUnavailableError) as failure:
        asyncio.run(storage.save_stream("users/1/d.bin", _chunks(b"q" * (PART * 3))))

    assert str(failure.value) == "Object storage is unavailable."
    assert fake.aborted == ["upload-1"]
    assert fake.objects == {}


def test_s3_aborts_when_the_upload_is_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)

    async def scenario() -> None:
        started = asyncio.Event()

        async def stalled() -> AsyncIterator[bytes]:
            yield b"c" * (PART + 1)
            started.set()
            await asyncio.Event().wait()
            yield b"never"

        task = asyncio.create_task(storage.save_stream("users/1/e.bin", stalled()))
        # The source is resumed only after part 1 finished uploading.
        await started.wait()
        assert "upload_part:1:16" in fake.calls
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert fake.aborted == ["upload-1"]
    assert fake.objects == {}


def test_s3_open_stream_reads_full_and_native_ranges(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _MultipartS3()
    storage = _s3(fake, monkeypatch)
    payload = b"0123456789abcdefghij"
    fake.objects["users/1/r.bin"] = payload

    async def scenario() -> None:
        full = await storage.open_stream("users/1/r.bin")
        assert (full.total_size, full.start, full.end, full.content_length) == (20, 0, 19, 20)
        assert [chunk async for chunk in full] == [b"01234", b"56789", b"abcde", b"fghij"]
        assert fake.bodies[-1].closed is True

        ranged = await storage.open_stream("users/1/r.bin", start=3, end=11)
        assert (ranged.total_size, ranged.start, ranged.end) == (20, 3, 11)
        assert ranged.content_length == 9
        assert await ranged.read_all() == payload[3:12]

        tail = await storage.open_stream("users/1/r.bin", start=15)
        assert await tail.read_all() == payload[15:]

        # Closing early releases the HTTP body.
        early = await storage.open_stream("users/1/r.bin")
        assert await early.__anext__() == b"01234"
        await early.aclose()
        assert fake.bodies[-1].closed is True

        assert await storage.size("users/1/r.bin") == 20
        with pytest.raises(StorageObjectMissingError):
            await storage.open_stream("users/1/missing.bin")
        with pytest.raises(StorageObjectMissingError):
            await storage.size("users/1/missing.bin")

    asyncio.run(scenario())


def test_local_stream_write_is_atomic(tmp_path: Path) -> None:
    """A failed write leaves neither a partial original nor a temp file behind."""
    storage = LocalFileStorage(tmp_path, chunk_bytes=4)

    async def scenario() -> None:
        saved = await storage.save_stream("users/1/f/a.txt", _chunks(b"first ", b"version"))
        assert saved.size == 13
        assert saved.sha256 == hashlib.sha256(b"first version").hexdigest()

        async def failing() -> AsyncIterator[bytes]:
            yield b"second"
            raise RuntimeError("disconnect")

        with pytest.raises(RuntimeError):
            await storage.save_stream("users/1/f/a.txt", failing())
        with pytest.raises(StreamLimitExceeded):
            await storage.save_stream(
                "users/1/f/b.txt",
                limit_stream(iterate_bytes(b"x" * 20, 4), 10),
            )

    asyncio.run(scenario())
    folder = tmp_path / "users/1/f"
    assert (folder / "a.txt").read_bytes() == b"first version"
    assert sorted(os.listdir(folder)) == ["a.txt"]
    assert (folder / "a.txt").stat().st_mode & 0o777 == 0o644


def test_local_open_stream_reads_chunks_and_ranges(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path, chunk_bytes=4)
    payload = b"abcdefghijklmnopq"

    async def scenario() -> None:
        await storage.save("users/1/g.txt", payload)
        assert await storage.size("users/1/g.txt") == len(payload)

        full = await storage.open_stream("users/1/g.txt")
        chunks = [chunk async for chunk in full]
        assert chunks == [b"abcd", b"efgh", b"ijkl", b"mnop", b"q"]

        ranged = await storage.open_stream("users/1/g.txt", start=5, end=10)
        assert (ranged.start, ranged.end, ranged.content_length) == (5, 10, 6)
        assert await ranged.read_all() == payload[5:11]

        clamped = await storage.open_stream("users/1/g.txt", start=14, end=999)
        assert await clamped.read_all() == payload[14:]

        with pytest.raises(StorageRangeNotSatisfiableError) as outside:
            await storage.open_stream("users/1/g.txt", start=len(payload))
        assert outside.value.size == len(payload)
        with pytest.raises(FileNotFoundError):
            await storage.open_stream("users/1/missing.txt")

    asyncio.run(scenario())


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """A small upload limit so the limit is crossed across several chunks.

    The fresh test database has no ``ingest_config`` row, so this environment
    value is the effective upload limit.
    """
    return settings.model_copy(update={"max_upload_bytes": 3 * 1024 * 1024})


def _local_adapter(client: TestClient) -> LocalFileStorage:
    adapter = client.app.state.storage.take("local")
    assert isinstance(adapter, LocalFileStorage)
    return adapter


def test_async_upload_streams_and_keeps_the_limit_error(
    client: TestClient,
    settings: Settings,
) -> None:
    limit = settings.max_upload_bytes
    at_limit = b"a" * (limit - 1) + b"\n"
    accepted = client.post(
        "/api/v1/files/async",
        data={"path": "/stream/at-limit.txt"},
        files={"file": ("at-limit.txt", at_limit, "text/plain")},
    )
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["size_bytes"] == limit

    files_dir = Path(settings.data_dir) / "users"
    before = sorted(str(path) for path in files_dir.rglob("*") if path.is_file())

    too_large = client.post(
        "/api/v1/files/async",
        data={"path": "/stream/too-large.txt"},
        files={"file": ("too-large.txt", b"b" * (limit + 2 * 1024 * 1024), "text/plain")},
    )
    assert too_large.status_code == 413, too_large.text
    body = too_large.json()
    assert body["error"] == "file_too_large"
    assert body["detail"] == f"File size {limit + 1} exceeds the {limit}-byte limit."

    # The rejected upload left no original and no temporary file behind.
    after = sorted(str(path) for path in files_dir.rglob("*") if path.is_file())
    assert after == before

    unsupported = client.post(
        "/api/v1/files/async",
        data={"path": "/stream/program.exe"},
        files={"file": ("program.exe", b"MZ" * 10, "application/octet-stream")},
    )
    assert unsupported.status_code == 422
    assert unsupported.json()["error"] == "unsupported_file_type"


def test_content_and_download_stream_with_ranges(client: TestClient) -> None:
    payload = b"".join(f"line {index:03d} of the original\n".encode() for index in range(40))
    uploaded = client.post(
        "/api/v1/files",
        data={"path": "/stream/lines.txt"},
        files={"file": ("lines.txt", payload, "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    file_id = int(uploaded.json()["id"])
    # Force many storage chunks so every response spans chunk boundaries.
    _local_adapter(client)._chunk_bytes = 7
    identity = {"Accept-Encoding": "identity"}

    full = client.get(f"/api/v1/files/{file_id}/content", headers=identity)
    assert full.status_code == 200
    assert full.content == payload
    assert full.headers["content-length"] == str(len(payload))
    assert full.headers["accept-ranges"] == "bytes"

    partial = client.get(
        f"/api/v1/files/{file_id}/content",
        headers={**identity, "Range": "bytes=10-99"},
    )
    assert partial.status_code == 206
    assert partial.content == payload[10:100]
    assert partial.headers["content-range"] == f"bytes 10-99/{len(payload)}"
    assert partial.headers["content-length"] == "90"

    suffix = client.get(
        f"/api/v1/files/{file_id}/content",
        headers={**identity, "Range": "bytes=-25"},
    )
    assert suffix.status_code == 206
    assert suffix.content == payload[-25:]

    overlong = client.get(
        f"/api/v1/files/{file_id}/content",
        headers={**identity, "Range": f"bytes=5-{len(payload) * 2}"},
    )
    assert overlong.status_code == 206
    assert overlong.content == payload[5:]
    assert overlong.headers["content-range"] == f"bytes 5-{len(payload) - 1}/{len(payload)}"

    for bad in (f"bytes={len(payload)}-", "bytes=9-3", "items=0-1"):
        refused = client.get(
            f"/api/v1/files/{file_id}/content",
            headers={**identity, "Range": bad},
        )
        assert refused.status_code == 416, bad
        assert refused.headers["content-range"] == f"bytes */{len(payload)}"

    attachment = client.get(f"/api/v1/files/{file_id}/download", headers=identity)
    assert attachment.status_code == 200
    assert attachment.content == payload
    assert attachment.headers["content-length"] == str(len(payload))
    assert attachment.headers["content-disposition"].startswith("attachment")


def test_folder_zip_streams_members_in_chunks(client: TestClient) -> None:
    first = b"alpha streamed member " * 50
    second = b"beta streamed member " * 70
    for name, data in (("one.txt", first), ("two.txt", second)):
        response = client.post(
            "/api/v1/files",
            data={"path": f"/zipped/{name}"},
            files={"file": (name, data, "text/plain")},
        )
        assert response.status_code == 201, response.text
    _local_adapter(client)._chunk_bytes = 13

    archive = client.get("/api/v1/folders/download", params={"path": "/zipped"})
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        assert bundle.testzip() is None
        assert bundle.read("zipped/one.txt") == first
        assert bundle.read("zipped/two.txt") == second
