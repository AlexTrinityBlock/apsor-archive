"""Whole-file parsers read spooled temporary files instead of in-memory originals.

The worker, the deprecated synchronous upload, single-file copies, chat images,
and companion frames stream bytes to and from storage. These tests make the
storage adapter's whole-buffer ``read`` fail loudly, check that extraction from
a spooled path matches extraction from the same bytes, and check that every
temporary file is removed. Object-storage cases use an in-memory fake client.
"""

import asyncio
import hashlib
import io
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image
from pydantic import SecretStr

from app.infrastructure.files import s3_storage
from app.infrastructure.files.local_storage import LocalFileStorage
from app.infrastructure.files.s3_storage import S3ObjectStorage
from app.infrastructure.files.storage_errors import StorageRangeNotSatisfiableError
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.spreadsheet_extractor import extract_spreadsheet_text
from app.module.knowledge.service.thumbnail_renderer import render_thumbnail
from app.shared.byte_stream import StreamLimitExceeded, iterate_bytes
from app.shared.spooled_file import spool_stream
from tests.helpers import build_pptx_deck


def _docx_bytes() -> bytes:
    document = Document()
    document.add_paragraph("Streaming keeps the worker memory flat.")
    document.add_paragraph("Each parser opens the spooled file by path.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Part"
    table.cell(0, 1).text = "Bytes"
    table.cell(1, 0).text = "Chunk"
    table.cell(1, 1).text = "1048576"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xlsx_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Ledger"
    sheet.append(["Item", "Qty", "Total"])
    sheet.append(["Bearing", 12, "=B2*3"])
    sheet.append(["Seal", 4, 9])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _png_bytes(width: int = 320, height: int = 200) -> bytes:
    image = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def spool_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Send every spooled temporary file to one directory the test can inspect."""
    directory = tmp_path / "spool"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    yield directory


@pytest.fixture
def no_whole_reads(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> LocalFileStorage:
    """Fail the test if any path still reads a stored original as one buffer."""
    adapter = client.app.state.storage.take("local")
    assert isinstance(adapter, LocalFileStorage)

    async def forbidden(key: str) -> bytes:
        raise AssertionError(f"whole-buffer read of {key}")

    monkeypatch.setattr(adapter, "read", forbidden)
    return adapter


# --------------------------------------------------------------------- spool unit


def test_spool_stream_hashes_limits_and_removes_the_file(spool_dir: Path) -> None:
    payload = b"0123456789" * 50

    async def scenario() -> None:
        async with spool_stream(iterate_bytes(payload, 7), suffix=".bin") as spooled:
            assert spooled.path.parent == spool_dir
            assert spooled.path.suffix == ".bin"
            assert spooled.path.read_bytes() == payload
            assert spooled.size == len(payload)
            assert spooled.sha256 == hashlib.sha256(payload).hexdigest()
        assert not spooled.path.exists()

        with pytest.raises(StreamLimitExceeded) as exceeded:
            async with spool_stream(iterate_bytes(payload, 64), limit=100):
                raise AssertionError("an oversized stream must not reach the body")
        assert exceeded.value.limit == 100

        with pytest.raises(RuntimeError, match="parser failed"):
            async with spool_stream(iterate_bytes(payload)):
                raise RuntimeError("parser failed")

    asyncio.run(scenario())
    assert list(spool_dir.iterdir()) == []


def test_path_and_bytes_extraction_are_identical(tmp_path: Path) -> None:
    """A parser fed the spooled path produces exactly what the buffer produced."""
    docx = _docx_bytes()
    pptx = build_pptx_deck()
    xlsx = _xlsx_bytes()
    png = _png_bytes()
    paths = {}
    for name, data in (("a.docx", docx), ("b.pptx", pptx), ("c.xlsx", xlsx), ("d.png", png)):
        path = tmp_path / name
        path.write_bytes(data)
        paths[name] = path

    assert FileService._docx_text(paths["a.docx"]) == FileService._docx_text(docx)
    assert FileService._docx_images(paths["a.docx"]) == FileService._docx_images(docx)
    assert FileService._pptx_text(paths["b.pptx"]) == FileService._pptx_text(pptx)
    assert FileService._pptx_images(paths["b.pptx"]) == FileService._pptx_images(pptx)
    assert extract_spreadsheet_text(paths["c.xlsx"], ".xlsx") == extract_spreadsheet_text(
        xlsx,
        ".xlsx",
    )
    from_path = render_thumbnail(paths["d.png"], ".png")
    from_bytes = render_thumbnail(png, ".png")
    assert from_path is not None and from_bytes is not None
    assert from_path.data == from_bytes.data


# ------------------------------------------------------------------- worker


def test_worker_parses_a_spooled_payload_and_removes_it(
    client: TestClient,
    spool_dir: Path,
    no_whole_reads: LocalFileStorage,
) -> None:
    docx = _docx_bytes()
    queued = client.post(
        "/api/v1/files/async",
        data={"path": "/spooled/report.docx"},
        files={"file": ("report.docx", docx, "application/octet-stream")},
    )
    assert queued.status_code == 202, queued.text
    job_id = int(queued.json()["id"])
    # One-byte chunks prove the spool is assembled from many reads.
    no_whole_reads._chunk_bytes = 1
    processed = client.portal.call(client.app.state.ingest_worker.process_job, job_id)
    assert processed is not None
    assert processed.status == "ready", processed.error_detail
    assert list(spool_dir.iterdir()) == []

    file_id = int(processed.file_id or 0)
    chunks = client.get(f"/api/v1/files/{file_id}/chunks/1", params={"chunk_range": 25})
    assert chunks.status_code == 200, chunks.text
    text_value = "\n".join(chunk["content"] for chunk in chunks.json()["chunks"])
    assert FileService._docx_text(docx) in text_value

    detail = client.get(f"/api/v1/files/{file_id}").json()
    assert detail["size_bytes"] == len(docx)


def test_worker_reports_a_missing_payload(client: TestClient, spool_dir: Path) -> None:
    queued = client.post(
        "/api/v1/files/async",
        data={"path": "/spooled/gone.txt"},
        files={"file": ("gone.txt", b"short lived text payload", "text/plain")},
    )
    assert queued.status_code == 202, queued.text
    adapter = client.app.state.storage.take("local")
    for stored in Path(adapter.root).rglob("*.txt"):
        stored.unlink()
    processed = client.portal.call(
        client.app.state.ingest_worker.process_job,
        int(queued.json()["id"]),
    )
    assert processed is not None
    assert processed.status == "failed"
    assert list(spool_dir.iterdir()) == []


# ------------------------------------------------------- synchronous upload


@pytest.fixture
def settings(settings: Any) -> Any:
    return settings.model_copy(update={"max_upload_bytes": 2 * 1024 * 1024})


def test_sync_upload_streams_extracts_and_keeps_the_limit_error(
    client: TestClient,
    settings: Any,
    spool_dir: Path,
    no_whole_reads: LocalFileStorage,
) -> None:
    pptx = build_pptx_deck()
    created = client.post(
        "/api/v1/files",
        data={"path": "/spooled/deck.pptx"},
        files={"file": ("deck.pptx", pptx, "application/octet-stream")},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["size_bytes"] == len(pptx)
    original = client.get(f"/api/v1/files/{body['id']}/download")
    assert original.content == pptx
    assert list(spool_dir.iterdir()) == []

    limit = settings.max_upload_bytes
    stored_before = sorted(Path(no_whole_reads.root).rglob("*"))
    too_large = client.post(
        "/api/v1/files",
        data={"path": "/spooled/huge.txt"},
        files={"file": ("huge.txt", b"x" * (limit + 3 * 1024 * 1024), "text/plain")},
    )
    assert too_large.status_code == 413, too_large.text
    assert too_large.json()["detail"] == f"File size {limit + 1} exceeds the {limit}-byte limit."
    assert sorted(Path(no_whole_reads.root).rglob("*")) == stored_before
    assert list(spool_dir.iterdir()) == []


# ---------------------------------------------------------------- copy_file


def test_copy_file_copies_the_object_as_a_stream(
    client: TestClient,
    spool_dir: Path,
    no_whole_reads: LocalFileStorage,
) -> None:
    docx = _docx_bytes()
    created = client.post(
        "/api/v1/files",
        data={"path": "/copy/source.docx"},
        files={"file": ("source.docx", docx, "application/octet-stream")},
    )
    assert created.status_code == 201, created.text
    source = created.json()
    no_whole_reads._chunk_bytes = 64

    copied = client.post(f"/api/v1/files/{source['id']}/copy", json={"path": "/copy/twin.docx"})
    assert copied.status_code in (200, 201), copied.text
    twin = copied.json()
    assert twin["size_bytes"] == source["size_bytes"] == len(docx)
    assert twin["total_chunks"] == source["total_chunks"]
    assert twin["document_type"] == source["document_type"]
    assert client.get(f"/api/v1/files/{twin['id']}/download").content == docx
    assert list(spool_dir.iterdir()) == []


# ----------------------------------------------------- chat images, frames


def test_chat_image_upload_and_content_stream(
    client: TestClient,
    spool_dir: Path,
    no_whole_reads: LocalFileStorage,
) -> None:
    uploaded = client.post(
        "/api/v1/agent/attachments",
        files={"file": ("pasted.png", _png_bytes(64, 48), "image/png")},
    )
    assert uploaded.status_code == 201, uploaded.text
    attachment = uploaded.json()
    assert (attachment["width"], attachment["height"]) == (64, 48)
    assert list(spool_dir.iterdir()) == []

    content = client.get(attachment["content_url"])
    assert content.status_code == 200
    assert content.headers["content-length"] == str(attachment["size_bytes"])
    assert len(content.content) == attachment["size_bytes"]
    with Image.open(io.BytesIO(content.content)) as image:
        assert image.size == (64, 48)


def test_chat_image_limit_is_enforced_while_streaming(
    client: TestClient,
    settings: Any,
    spool_dir: Path,
) -> None:
    limit = settings.chat_attachment_max_bytes
    oversized = client.post(
        "/api/v1/agent/attachments",
        files={"file": ("big.png", b"\x89PNG" + b"0" * (limit + 10), "image/png")},
    )
    assert oversized.status_code == 413, oversized.text
    assert oversized.json()["error"] == "agent_chat_attachment_too_large"
    assert str(limit + 1) in oversized.json()["detail"]
    assert list(spool_dir.iterdir()) == []


def test_companion_frames_decode_from_a_spooled_file(
    client: TestClient,
    spool_dir: Path,
    no_whole_reads: LocalFileStorage,
) -> None:
    created = client.post("/api/v1/companions", json={"name": "Stream", "gender": None})
    assert created.status_code == 201, created.text
    companion_id = int(created.json()["id"])
    uploaded = client.post(
        f"/api/v1/companions/{companion_id}/frames",
        data={"action": "idle"},
        files=[("files", ("frame.png", _png_bytes(120, 160), "image/png"))],
    )
    assert uploaded.status_code == 201, uploaded.text
    frame = uploaded.json()["frames"][0]
    assert list(spool_dir.iterdir()) == []

    image = client.get(f"/api/v1/companions/{companion_id}/frames/{frame['id']}/image")
    assert image.status_code == 200, image.text
    assert image.headers["content-length"] == str(len(image.content))
    assert image.headers["content-type"] == frame["mime_type"]


# ------------------------------------------------------------- range errors


class _RangeS3:
    """A fake S3 client whose ranged GET answers ``InvalidRange`` (HTTP 416)."""

    def __init__(self, error: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self.error = error
        self.headers = headers or {}

    def get_object(self, *, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        raise ClientError(
            {
                "Error": {"Code": "InvalidRange", "Message": "bucket internals", **self.error},
                "ResponseMetadata": {"HTTPStatusCode": 416, "HTTPHeaders": self.headers},
            },
            "GetObject",
        )


def _range_storage(fake: _RangeS3, monkeypatch: pytest.MonkeyPatch) -> S3ObjectStorage:
    monkeypatch.setattr(s3_storage, "_CLIENT_CACHE", {})
    return S3ObjectStorage(
        endpoint_url="http://object-store.invalid:9000",
        bucket="test-bucket",
        access_key_id=SecretStr("access"),
        secret_access_key=SecretStr("secret"),
        client_factory=lambda *_args, **_kwargs: fake,
    )


@pytest.mark.parametrize(
    ("error", "headers", "expected"),
    [
        ({"ActualObjectSize": "120"}, None, 120),
        ({}, {"content-range": "bytes */77"}, 77),
        ({}, None, None),
    ],
)
def test_s3_invalid_range_is_a_range_error(
    monkeypatch: pytest.MonkeyPatch,
    error: dict[str, Any],
    headers: dict[str, str] | None,
    expected: int | None,
) -> None:
    storage = _range_storage(_RangeS3(error, headers), monkeypatch)

    async def scenario() -> None:
        with pytest.raises(StorageRangeNotSatisfiableError) as raised:
            await storage.open_stream("users/1/r.bin", start=500, end=600)
        assert raised.value.size == expected
        assert "bucket internals" not in str(raised.value)

    asyncio.run(scenario())


def test_content_route_answers_416_when_the_store_rejects_a_range(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"range payload " * 20
    created = client.post(
        "/api/v1/files",
        data={"path": "/ranges/r.txt"},
        files={"file": ("r.txt", payload, "text/plain")},
    )
    assert created.status_code == 201, created.text
    file_id = int(created.json()["id"])
    adapter = client.app.state.storage.take("local")
    real_open = adapter.open_stream

    async def shrinking(key: str, *, start: int | None = None, end: int | None = None) -> Any:
        if start is not None:
            raise StorageRangeNotSatisfiableError(size=10)
        return await real_open(key, start=start, end=end)

    monkeypatch.setattr(adapter, "open_stream", shrinking)
    refused = client.get(
        f"/api/v1/files/{file_id}/content",
        headers={"Range": "bytes=20-40", "Accept-Encoding": "identity"},
    )
    assert refused.status_code == 416
    assert refused.headers["content-range"] == "bytes */10"

