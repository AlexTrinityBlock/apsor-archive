"""File ingestion, path listing, chunk windows, and soft deletion."""

import asyncio
import base64
import datetime
import io
import zipfile
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pydantic import SecretStr

from app.infrastructure.files import s3_storage
from app.infrastructure.files.r2_storage import R2FileStorage
from app.infrastructure.files.storage_errors import (
    StorageObjectMissingError,
    StorageUnavailableError,
)
from app.module.knowledge.domain.spreadsheet_domain import (
    SpreadsheetSheet,
    render_spreadsheet,
)
from app.module.knowledge.exception.domain_error import SpreadsheetArchiveTooLargeError
from app.module.knowledge.service.spreadsheet_extractor import extract_spreadsheet_text
from tests.helpers import build_pptx_deck, create_text

# A 1x1 blue PNG; enough to exercise the image extension and original storage.
BLUE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ODS_MIME = "application/vnd.oasis.opendocument.spreadsheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_ODS_MANIFEST_XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<manifest:manifest "
    b'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" '
    b'manifest:version="1.2">'
    b'<manifest:file-entry manifest:full-path="/" '
    b'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
    b'<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
    b"</manifest:manifest>"
)


def _build_ods(content_xml: bytes) -> bytes:
    """Build a minimal ODS archive around one content.xml document."""
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        mimetype_info = zipfile.ZipInfo("mimetype")
        mimetype_info.compress_type = zipfile.ZIP_STORED
        archive.writestr(mimetype_info, ODS_MIME)
        archive.writestr("META-INF/manifest.xml", _ODS_MANIFEST_XML)
        archive.writestr("content.xml", content_xml)
    return archive_buffer.getvalue()


def test_file_ingest_path_read_and_soft_delete(client: TestClient) -> None:
    content = "Automobile engineering notes. " * 300
    created = create_text(
        client,
        "/history/industry/car.md",
        content,
        "2026-09-01T09:00:00Z",
    )
    file_id = int(created["id"])
    assert int(created["total_chunks"]) >= 2

    listing = client.get(
        "/api/v1/paths",
        params={"path": "/history/industry", "path_depth": 1},
    )
    assert listing.status_code == 200
    assert any(item["file_id"] == file_id for item in listing.json()["files"])

    window = client.get(
        f"/api/v1/files/{file_id}/chunks/1",
        params={"chunk_range": 1},
    )
    assert window.status_code == 200
    body = window.json()
    assert body["chunk_start"] == 1
    assert body["chunk_end"] == 2
    assert body["chunks"][0]["chunk"] == 1

    tool = client.get(
        "/api/v1/tools/read_file",
        params={"file_id": file_id, "chunk": 1, "show_char_length": 40},
    )
    assert tool.status_code == 200
    assert "<file " in tool.text and 'mode="chunk"' in tool.text
    assert 'offset_start="0"' in tool.text and 'unit="chars"' in tool.text
    assert '<chunk index="1"' in tool.text
    # The retired window argument answers with what replaces it, as the tool does.
    retired = client.get(
        "/api/v1/tools/read_file",
        params={"file_id": file_id, "chunk": 1, "chunk_range": 1},
    )
    assert retired.status_code == 400
    assert retired.json()["error"] == "invalid_request"
    assert "chunk_range: was removed" in retired.json()["detail"]
    both = client.get(
        "/api/v1/tools/read_file", params={"file_id": file_id, "chunk": 1, "offset": 0}
    )
    assert both.status_code == 422
    assert both.json()["error"] == "offset_chunk_conflict"

    deleted = client.delete(f"/api/v1/files/{file_id}")
    assert deleted.status_code == 204

    deleted_file = client.get(f"/api/v1/files/{file_id}")
    assert deleted_file.status_code == 200
    assert deleted_file.json()["deleted_at"] is not None
    assert deleted_file.json()["is_current"] is False
    after_delete_listing = client.get(
        "/api/v1/paths",
        params={"path": "/history", "path_depth": 5},
    )
    assert all(item["file_id"] != file_id for item in after_delete_listing.json()["files"])

    recreated = create_text(
        client,
        "/history/industry/car.md",
        "A new edition of the automobile notes.",
        "2026-09-02T09:00:00Z",
    )
    assert int(recreated["id"]) > file_id
    assert recreated["version"] == 1

    # Soft deletion keeps the original bytes readable.
    retained = client.get(f"/api/v1/files/{file_id}/content")
    assert retained.status_code == 200
    assert retained.content.decode("utf-8") == content

    payload = b"Engine notes: intake, compression, ignition, exhaust.\n"
    uploaded = client.post(
        "/api/v1/files",
        data={"path": "/history/industry/engine.txt"},
        files={"file": ("engine.txt", payload, "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    uploaded_id = int(uploaded.json()["id"])

    inline = client.get(f"/api/v1/files/{uploaded_id}/content")
    assert inline.status_code == 200
    assert inline.content == payload
    assert inline.headers["content-type"].startswith("text/plain")
    assert inline.headers["content-disposition"].startswith("inline")
    assert inline.headers["accept-ranges"] == "bytes"
    assert inline.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in inline.headers
    assert inline.headers["etag"].endswith('"')

    partial = client.get(
        f"/api/v1/files/{uploaded_id}/content",
        headers={"Range": "bytes=0-5"},
    )
    assert partial.status_code == 206
    assert partial.content == payload[:6]
    assert partial.headers["content-range"] == f"bytes 0-5/{len(payload)}"

    open_ended = client.get(
        f"/api/v1/files/{uploaded_id}/content",
        headers={"Range": "bytes=-8"},
    )
    assert open_ended.status_code == 206
    assert open_ended.content == payload[-8:]

    unsatisfiable = client.get(
        f"/api/v1/files/{uploaded_id}/content",
        headers={"Range": "bytes=9999-"},
    )
    assert unsatisfiable.status_code == 416
    assert unsatisfiable.headers["content-range"] == f"bytes */{len(payload)}"

    attachment = client.get(f"/api/v1/files/{uploaded_id}/download")
    assert attachment.status_code == 200
    assert attachment.content == payload
    assert attachment.headers["content-disposition"].startswith("attachment")

    # Folder creation creates missing ancestors and is idempotent.
    folder = client.post(
        "/api/v1/folders",
        json={"path": "/history/workshop/engines"},
    )
    assert folder.status_code == 201, folder.text
    # Every folder carries its id (the librarian names it folder:<id>).
    assert isinstance(folder.json()["id"], int)
    assert {key: value for key, value in folder.json().items() if key != "id"} == {
        "path": "/history/workshop/engines",
        "name": "engines",
        "depth": 3,
        "system_role": None,
    }
    repeated_folder = client.post(
        "/api/v1/folders",
        json={"path": "/history/workshop/engines/"},
    )
    assert repeated_folder.status_code == 201
    assert repeated_folder.json() == folder.json()

    # Empty folders are explicit records, so a folder with no files still lists.
    workshop_listing = client.get(
        "/api/v1/paths",
        params={"path": "/history/workshop", "path_depth": 1},
    )
    assert workshop_listing.status_code == 200
    assert workshop_listing.json()["directories"] == [
        {
            "id": folder.json()["id"],
            "path": "/history/workshop/engines",
            "name": "engines",
            "depth": 3,
            "system_role": None,
        }
    ]
    assert workshop_listing.json()["files"] == []

    deeper_listing = client.get(
        "/api/v1/paths",
        params={"path": "/history", "path_depth": 2},
    )
    deeper_paths = {item["path"] for item in deeper_listing.json()["directories"]}
    assert {
        "/history/workshop",
        "/history/workshop/engines",
    } <= deeper_paths

    invalid_folder = client.post("/api/v1/folders", json={"path": "/"})
    assert invalid_folder.status_code == 422
    assert invalid_folder.json()["error"] == "invalid_path"
    empty_folder = client.post("/api/v1/folders", json={"path": ""})
    assert empty_folder.status_code == 422
    assert empty_folder.json()["error"] == "invalid_path"
    folder_conflict = client.post(
        "/api/v1/folders",
        json={"path": "/history/industry/engine.txt"},
    )
    assert folder_conflict.status_code == 409
    assert folder_conflict.json()["error"] == "tree_path_conflict"

    # A move keeps the file id, version, chunks, and original bytes.
    moved = client.post(
        f"/api/v1/files/{uploaded_id}/move",
        json={"path": "/history/workshop/engines/engine.txt"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["id"] == uploaded_id
    assert moved.json()["version"] == 1
    assert moved.json()["raw_file_path"] == "/history/workshop/engines/engine.txt"

    old_listing = client.get(
        "/api/v1/paths",
        params={"path": "/history/industry", "path_depth": 1},
    )
    assert all(item["file_id"] != uploaded_id for item in old_listing.json()["files"])
    new_listing = client.get(
        "/api/v1/paths",
        params={"path": "/history/workshop/engines", "path_depth": 1},
    )
    assert any(item["file_id"] == uploaded_id for item in new_listing.json()["files"])
    moved_content = client.get(f"/api/v1/files/{uploaded_id}/content")
    assert moved_content.status_code == 200
    assert moved_content.content == payload

    same_move = client.post(
        f"/api/v1/files/{uploaded_id}/move",
        json={"path": "/history/workshop/engines/engine.txt"},
    )
    assert same_move.status_code == 200
    assert same_move.json()["raw_file_path"] == "/history/workshop/engines/engine.txt"
    extension_move = client.post(
        f"/api/v1/files/{uploaded_id}/move",
        json={"path": "/history/workshop/engines/engine.md"},
    )
    assert extension_move.status_code == 422
    assert extension_move.json()["error"] == "invalid_path"

    # A copy creates a new current file id at version 1 with fresh chunks.
    copied = client.post(
        f"/api/v1/files/{uploaded_id}/copy",
        json={"path": "/history/workshop/engines/engine-copy.txt"},
    )
    assert copied.status_code == 201, copied.text
    copied_id = int(copied.json()["id"])
    assert copied_id != uploaded_id
    assert copied.json()["version"] == 1
    assert copied.json()["is_current"] is True
    assert copied.json()["raw_file_path"] == "/history/workshop/engines/engine-copy.txt"
    assert copied.json()["has_original"] is True
    copied_content = client.get(f"/api/v1/files/{copied_id}/content")
    assert copied_content.status_code == 200
    assert copied_content.content == payload

    both_current = client.get(
        "/api/v1/paths",
        params={"path": "/history/workshop/engines", "path_depth": 1},
    )
    current_ids = {item["file_id"] for item in both_current.json()["files"]}
    assert {uploaded_id, copied_id} <= current_ids
    assert client.get(f"/api/v1/files/{uploaded_id}").json()["is_current"] is True
    assert client.get(f"/api/v1/files/{copied_id}").json()["is_current"] is True

    search = client.get(
        "/api/v1/search",
        params={"query": "compression", "result_number": 5},
    )
    assert search.status_code == 200
    searched_ids = {item["file_id"] for item in search.json()["file_results"]}
    assert copied_id in searched_ids

    # Text sources keep their exact original bytes; a copy reuses those bytes and
    # re-chunks to the same boundaries.
    text_source = create_text(
        client,
        "/history/archive/notes.md",
        content,
        "2026-09-03T09:00:00Z",
    )
    text_copy = client.post(
        f"/api/v1/files/{int(text_source['id'])}/copy",
        json={"path": "/history/workshop/engines/notes-copy.md"},
    )
    assert text_copy.status_code == 201, text_copy.text
    assert text_copy.json()["has_original"] is True
    assert text_copy.json()["total_chunks"] == text_source["total_chunks"]
    source_content = client.get(f"/api/v1/files/{int(text_source['id'])}/content")
    copy_content = client.get(f"/api/v1/files/{int(text_copy.json()['id'])}/content")
    assert source_content.status_code == 200
    assert copy_content.status_code == 200
    assert source_content.content.decode("utf-8") == content
    assert copy_content.content.decode("utf-8") == content
    source_window = client.get(
        f"/api/v1/files/{int(text_source['id'])}/chunks/1",
        params={"chunk_range": 1},
    )
    copy_window = client.get(
        f"/api/v1/files/{int(text_copy.json()['id'])}/chunks/1",
        params={"chunk_range": 1},
    )
    assert copy_window.json()["chunks"] == source_window.json()["chunks"]

    target_occupied = create_text(
        client,
        "/history/workshop/engines/reserved.txt",
        "Reserved for conflict checks.",
    )
    move_conflict = client.post(
        f"/api/v1/files/{uploaded_id}/move",
        json={"path": "/history/workshop/engines/reserved.txt"},
    )
    assert move_conflict.status_code == 409
    assert move_conflict.json()["error"] == "tree_path_conflict"
    copy_conflict = client.post(
        f"/api/v1/files/{uploaded_id}/copy",
        json={"path": "/history/workshop/engines/reserved.txt"},
    )
    assert copy_conflict.status_code == 409
    assert copy_conflict.json()["error"] == "tree_path_conflict"
    copy_extension = client.post(
        f"/api/v1/files/{uploaded_id}/copy",
        json={"path": "/history/workshop/engines/engine-copy.md"},
    )
    assert copy_extension.status_code == 422
    assert copy_extension.json()["error"] == "invalid_path"
    assert int(target_occupied["id"]) > copied_id

    # Durable async ingestion: the HTTP call only enqueues, a worker advances
    # the job through parsing/chunking/embedding, and the file becomes visible
    # only when the job publishes it.
    worker = client.app.state.ingest_worker
    assert worker.poll_seconds == 1.0
    assert worker.extract_workers == 2
    assert worker.max_in_flight_jobs == 2
    assert worker.embedding_concurrency == 6
    assert worker.extract_pool is not None
    assert worker.embedding_semaphore is not None
    assert client.app.state.settings.ingest_poll_seconds == 1.0
    assert client.app.state.settings.ingest_extract_workers == 2
    assert client.app.state.settings.ingest_max_inflight_jobs == 2
    assert client.app.state.settings.ingest_embedding_concurrency == 6

    async_text_path = "/history/async/quasar.md"
    async_text_content = "Quasar bearing maintenance guide. " * 220
    queued_text = client.post(
        "/api/v1/files/text/async",
        json={"path": async_text_path, "content": async_text_content},
    )
    assert queued_text.status_code == 202, queued_text.text
    text_job = queued_text.json()
    assert text_job["status"] == "queued"
    assert text_job["progress_pct"] == 0
    assert text_job["file_id"] is None
    assert text_job["chunks_total"] is None
    listed_jobs = client.get("/api/v1/files/ingest-jobs")
    assert listed_jobs.status_code == 200
    assert any(job["id"] == text_job["id"] for job in listed_jobs.json()["jobs"])

    not_ready = client.get(
        "/api/v1/search",
        params={"query": "quasar bearing", "result_number": 5},
    )
    assert not_ready.status_code == 200
    assert all(
        item["raw_file_path"] != async_text_path for item in not_ready.json()["file_results"]
    )

    assert client.portal is not None
    processed_text = client.portal.call(worker.process_job, text_job["id"])
    assert processed_text is not None
    assert processed_text.status == "ready"

    ready_text = client.get(f"/api/v1/files/ingest-jobs/{text_job['id']}")
    assert ready_text.status_code == 200
    text_state = ready_text.json()
    text_file_id = int(text_state["file_id"])
    assert text_state["status"] == "ready"
    assert text_state["progress_pct"] == 100
    assert int(text_state["chunks_total"]) >= 1
    assert text_state["chunks_embedded"] == text_state["chunks_total"]
    assert text_state["finished_at"] is not None
    assert text_state["error_code"] is None

    text_file = client.get(f"/api/v1/files/{text_file_id}")
    assert text_file.status_code == 200
    assert text_file.json()["has_original"] is True
    text_content = client.get(f"/api/v1/files/{text_file_id}/content")
    assert text_content.status_code == 200
    assert text_content.content.decode("utf-8") == async_text_content

    text_window = client.get(f"/api/v1/files/{text_file_id}/chunks/1")
    assert text_window.status_code == 200
    ready_search = client.get(
        "/api/v1/search",
        params={"query": "quasar bearing", "result_number": 5},
    )
    assert ready_search.status_code == 200
    assert any(item["file_id"] == text_file_id for item in ready_search.json()["file_results"])

    # The same queue drives uploaded originals; the original bytes keep the
    # inline viewer working after the job publishes.
    async_payload = b"Supercapacitor calibration notes for the workshop.\n" * 120
    queued_upload = client.post(
        "/api/v1/files/async",
        data={"path": "/history/async/supercapacitor.txt"},
        files={"file": ("supercapacitor.txt", async_payload, "text/plain")},
    )
    assert queued_upload.status_code == 202, queued_upload.text
    upload_job = queued_upload.json()
    assert upload_job["source_kind"] == "upload"
    assert upload_job["file_id"] is None
    assert client.portal.call(worker.run_once) is True
    upload_state = client.get(f"/api/v1/files/ingest-jobs/{upload_job['id']}").json()
    assert upload_state["status"] == "ready"
    assert upload_state["chunks_embedded"] == upload_state["chunks_total"]
    upload_content = client.get(f"/api/v1/files/{int(upload_state['file_id'])}/content")
    assert upload_content.status_code == 200
    assert upload_content.content == async_payload

    # Failed extraction keeps the job readable and never publishes a partial
    # current file or chunks.
    broken = client.post(
        "/api/v1/files/async",
        data={"path": "/history/async/broken.pdf"},
        files={"file": ("broken.pdf", b"not a real pdf", "application/pdf")},
    )
    assert broken.status_code == 202, broken.text
    broken_job = broken.json()
    assert client.portal.call(worker.process_job, broken_job["id"]) is not None
    broken_state = client.get(f"/api/v1/files/ingest-jobs/{broken_job['id']}").json()
    assert broken_state["status"] == "failed"
    assert broken_state["error_code"] == "empty_content"
    assert broken_state["error_detail"]
    assert broken_state["file_id"] is None
    assert broken_state["progress_pct"] < 100
    after_failure = client.get(
        "/api/v1/paths",
        params={"path": "/history/async", "path_depth": 1},
    )
    assert after_failure.status_code == 200
    assert all(
        item["raw_file_path"] != "/history/async/broken.pdf"
        for item in after_failure.json()["files"]
    )

    # The synchronous endpoints still return a fully indexed file.
    sync_text = create_text(
        client,
        "/history/async/sync.md",
        "Synchronous ingestion still works. " * 80,
    )
    assert int(sync_text["total_chunks"]) >= 1

    # Ingestion runtime settings live in a singleton row and start from the
    # environment-seeded defaults when the fresh test database has no row.
    ingest_settings = client.get("/api/v1/settings/ingest")
    assert ingest_settings.status_code == 200, ingest_settings.text
    ingest_body = ingest_settings.json()
    assert ingest_body["source"] == "default"
    ingest_defaults = ingest_body["defaults"]
    assert ingest_defaults == {
        "poll_seconds": 1.0,
        "extract_workers": 2,
        "max_inflight_jobs": 2,
        "embedding_concurrency": 6,
        "vision_description_language": "English",
        "max_upload_bytes": 100 * 1024 * 1024,
    }
    assert ingest_body["config"] == ingest_defaults
    assert ingest_body["updated_at"] is not None

    invalid_ingest = client.put(
        "/api/v1/settings/ingest",
        json={**ingest_defaults, "extract_workers": 99},
    )
    assert invalid_ingest.status_code == 400
    assert invalid_ingest.json()["error"] == "invalid_request"
    assert "extract_workers" in invalid_ingest.json()["detail"]

    non_default_ingest = {
        **ingest_defaults,
        "poll_seconds": 2.5,
        "extract_workers": 4,
        "max_inflight_jobs": 3,
        "embedding_concurrency": 12,
        "vision_description_language": "Traditional Chinese",
        "max_upload_bytes": 50 * 1024 * 1024,
    }
    stored_ingest = client.put(
        "/api/v1/settings/ingest",
        json=non_default_ingest,
    )
    assert stored_ingest.status_code == 200, stored_ingest.text
    stored_ingest_body = stored_ingest.json()
    assert stored_ingest_body["source"] == "database"
    assert stored_ingest_body["config"] == non_default_ingest
    assert stored_ingest_body["updated_at"] is not None

    persisted_ingest = client.get("/api/v1/settings/ingest")
    assert persisted_ingest.status_code == 200
    assert persisted_ingest.json()["source"] == "database"
    assert persisted_ingest.json()["config"] == non_default_ingest

    reset_ingest = client.post("/api/v1/settings/ingest/reset")
    assert reset_ingest.status_code == 200, reset_ingest.text
    reset_ingest_body = reset_ingest.json()
    assert reset_ingest_body["source"] == "database"
    assert reset_ingest_body["config"] == ingest_defaults

    # Images are normal files even when no vision provider is configured.
    uploaded_image = client.post(
        "/api/v1/files",
        data={"path": "/images/blue-square.png"},
        files={"file": ("blue-square.png", BLUE_PNG, "image/png")},
    )
    assert uploaded_image.status_code == 201, uploaded_image.text
    image = uploaded_image.json()
    image_id = int(image["id"])
    assert image["document_type"] == "image"
    assert image["extraction_method"] == "filename"
    assert image["has_original"] is True
    assert int(image["total_chunks"]) >= 1

    image_content = client.get(f"/api/v1/files/{image_id}/content")
    assert image_content.status_code == 200
    assert image_content.content == BLUE_PNG
    assert image_content.headers["content-type"].startswith("image/png")

    image_chunks = client.get(f"/api/v1/files/{image_id}/chunks/1")
    assert image_chunks.status_code == 200
    assert "blue square image" in image_chunks.json()["chunks"][0]["content"]

    image_listing = client.get(
        "/api/v1/paths",
        params={"path": "/images", "path_depth": 1},
    )
    assert image_listing.status_code == 200
    assert [item["file_id"] for item in image_listing.json()["files"]] == [image_id]

    image_search = client.get(
        "/api/v1/search",
        params={"query": "blue square", "result_number": 5},
    )
    assert image_search.status_code == 200
    assert any(item["file_id"] == image_id for item in image_search.json()["file_results"])


def test_delete_library_selection_soft_deletes_folder_tree(client: TestClient) -> None:
    """A folder batch delete soft-deletes current files recursively and drops folder rows."""
    # First create the three folder levels /journal, /journal/archive, /journal/archive/2026.
    for path in ("/journal", "/journal/archive", "/journal/archive/2026"):
        created_folder = client.post("/api/v1/folders", json={"path": path})
        assert created_folder.status_code == 201, created_folder.text

    old_v1 = create_text(
        client,
        "/journal/archive/old.md",
        "Archived old entry. " * 40,
        "2026-09-01T09:00:00Z",
    )
    new_file = create_text(
        client,
        "/journal/archive/2026/new.md",
        "Fresh yearly entry. " * 40,
        "2026-09-02T09:00:00Z",
    )
    keep = create_text(
        client,
        "/journal/keep.md",
        "Keep this journal entry. " * 40,
        "2026-09-03T09:00:00Z",
    )
    outside = create_text(
        client,
        "/outside/keep.md",
        "Outside the selected folder tree. " * 40,
        "2026-09-04T09:00:00Z",
    )

    # Update old.md first to produce v2, leaving v1 as a historical version to verify later.
    updated = client.put(
        f"/api/v1/files/{int(old_v1['id'])}/content",
        json={"content": "Revised archived entry. " * 40, "expected_version": 1},
    )
    assert updated.status_code == 200, updated.text
    old_v1_id = int(old_v1["id"])
    old_v2_id = int(updated.json()["id"])
    assert old_v2_id != old_v1_id

    response = client.post(
        "/api/v1/files/batch-delete",
        json={
            "folder_paths": ["/journal/archive"],
            "file_ids": [int(outside["id"])],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted_files"] == 3
    assert body["deleted_folders"] >= 2
    assert body["deleted_folder_paths"] == ["/journal/archive"]
    assert set(body["deleted_file_ids"]) == {
        old_v2_id,
        int(new_file["id"]),
        int(outside["id"]),
    }

    # /journal still exists, the archive subtree is gone, and /journal/keep.md is still current.
    journal_listing = client.get(
        "/api/v1/paths",
        params={"path": "/journal", "path_depth": 1},
    )
    assert journal_listing.status_code == 200, journal_listing.text
    assert journal_listing.json()["directories"] == []
    assert [item["file_id"] for item in journal_listing.json()["files"]] == [int(keep["id"])]
    assert client.get("/api/v1/paths", params={"path": "/journal/archive"}).status_code == 404
    assert client.get("/api/v1/paths", params={"path": "/journal/archive/2026"}).status_code == 404

    # An unselected folder row is kept; the file under it was deleted because it
    # was selected directly.
    outside_listing = client.get("/api/v1/paths", params={"path": "/outside"})
    assert outside_listing.status_code == 200
    assert outside_listing.json()["files"] == []

    # Deleted files become non-current and carry deleted_at; their chunks are all non-current.
    for file_id in (old_v2_id, int(new_file["id"]), int(outside["id"])):
        detail = client.get(f"/api/v1/files/{file_id}")
        assert detail.status_code == 200
        assert detail.json()["is_current"] is False
        assert detail.json()["deleted_at"] is not None
        window = client.get(f"/api/v1/files/{file_id}/chunks/1")
        assert window.status_code == 200
        assert window.json()["chunks"]
        assert all(chunk["is_current"] is False for chunk in window.json()["chunks"])

    # The historical v1 row is not deleted and is still readable through its original id.
    historical = client.get(f"/api/v1/files/{old_v1_id}")
    assert historical.status_code == 200
    assert historical.json()["is_current"] is False
    assert historical.json()["raw_file_path"] == "/journal/archive/old.md"

    # root cannot be deleted, and the error always returns a stable domain error code.
    root_delete = client.post(
        "/api/v1/files/batch-delete",
        json={"folder_paths": ["/"]},
    )
    assert root_delete.status_code == 422
    assert root_delete.json()["error"] == "invalid_path"

    missing_folder = client.post(
        "/api/v1/files/batch-delete",
        json={"folder_paths": ["/journal/missing"]},
    )
    assert missing_folder.status_code == 404
    assert missing_folder.json()["error"] == "path_not_found"

    historical_delete = client.post(
        "/api/v1/files/batch-delete",
        json={"file_ids": [old_v1_id]},
    )
    assert historical_delete.status_code == 404
    assert historical_delete.json()["error"] == "file_not_found"

    deleted_delete = client.post(
        "/api/v1/files/batch-delete",
        json={"file_ids": [int(outside["id"])]},
    )
    assert deleted_delete.status_code == 404
    assert deleted_delete.json()["error"] == "file_not_found"

    empty_delete = client.post("/api/v1/files/batch-delete", json={})
    assert empty_delete.status_code == 400
    assert empty_delete.json()["error"] == "invalid_request"
    assert client.get(f"/api/v1/files/{int(keep['id'])}").json()["is_current"] is True

    # Selecting a parent and a child folder only handles the top level; a repeated
    # file id counts once.
    bulk_note = create_text(client, "/bulk/child/note.md", "Bulk note. " * 40)
    bulk_note_id = int(bulk_note["id"])
    deduped = client.post(
        "/api/v1/files/batch-delete",
        json={
            "folder_paths": ["/bulk/child/", "/bulk"],
            "file_ids": [bulk_note_id, bulk_note_id],
        },
    )
    assert deduped.status_code == 200, deduped.text
    deduped_body = deduped.json()
    assert deduped_body["deleted_folder_paths"] == ["/bulk"]
    assert deduped_body["deleted_folders"] == 2
    assert deduped_body["deleted_file_ids"] == [bulk_note_id]
    assert deduped_body["deleted_files"] == 1


def test_rename_file_keeps_identity_and_rejects_path_changes(client: TestClient) -> None:
    """Rename changes only the final file name, keeping identity, version, chunks, and raw data."""
    created = create_text(
        client,
        "/journal/day-one.md",
        "Day one journal entry. " * 40,
        "2026-09-10T09:00:00Z",
    )
    file_id = int(created["id"])
    renamed_path = "/journal/day-one-renamed.md"

    # After a successful rename the name and path change, but identity, version,
    # chunks, size, and original-file state do not.
    renamed = client.post(
        f"/api/v1/files/{file_id}/rename",
        json={"file_name": "day-one-renamed.md"},
    )
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert body["id"] == file_id
    assert body["version"] == created["version"]
    assert body["total_chunks"] == created["total_chunks"]
    assert body["size_bytes"] == created["size_bytes"]
    assert body["has_original"] == created["has_original"]
    assert body["file_name"] == "day-one-renamed.md"
    assert body["raw_file_path"] == renamed_path

    # The parent folder is unchanged, the listing shows only the new name, and the old name is gone.
    listing = client.get(
        "/api/v1/paths",
        params={"path": "/journal", "path_depth": 1},
    )
    assert listing.status_code == 200
    listed_paths = {item["raw_file_path"] for item in listing.json()["files"]}
    assert listed_paths == {renamed_path}
    assert "/journal/day-one.md" not in listed_paths

    # Only a single final path segment is accepted, and the extension must match the original file.
    for invalid_name in ("nested/name.md", "../escape.md", "wrong.txt"):
        invalid = client.post(
            f"/api/v1/files/{file_id}/rename",
            json={"file_name": invalid_name},
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"] == "invalid_path"

    # An existing file with the same name in the folder must not be overwritten.
    create_text(client, "/journal/occupied.md", "Already occupied.")
    conflict = client.post(
        f"/api/v1/files/{file_id}/rename",
        json={"file_name": "occupied.md"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "tree_path_conflict"

    # After a soft delete the same id is no longer a current file, so a rename must return 404.
    deleted = client.delete(f"/api/v1/files/{file_id}")
    assert deleted.status_code == 204
    deleted_rename = client.post(
        f"/api/v1/files/{file_id}/rename",
        json={"file_name": "after-delete.md"},
    )
    assert deleted_rename.status_code == 404
    assert deleted_rename.json()["error"] == "file_not_found"


class _FakeR2Body:
    """A botocore StreamingBody stand-in that records its close state."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False

    def read(self) -> bytes:
        return self._data

    def close(self) -> None:
        self.closed = True


class _FakeR2Client:
    """Offline S3 client with the small surface the adapter uses."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.denied = False
        self.no_bucket = False
        self.last_body: _FakeR2Body | None = None

    def _client_error(self, code: str, status_code: int, message: str) -> ClientError:
        return ClientError(
            {
                "Error": {"Code": code, "Message": message},
                "ResponseMetadata": {"HTTPStatusCode": status_code},
            },
            "R2Operation",
        )

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.objects[(Bucket, Key)] = bytes(Body)

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.denied:
            raise self._client_error(
                "AccessDenied",
                403,
                "denied for super-secret-value in private-bucket",
            )
        if self.no_bucket:
            raise self._client_error("NoSuchBucket", 404, "private-bucket is gone")
        if (Bucket, Key) not in self.objects:
            raise self._client_error(
                "NoSuchKey",
                404,
                "missing key in private-bucket for super-secret-value",
            )
        body = _FakeR2Body(self.objects[(Bucket, Key)])
        self.last_body = body
        return {"Body": body}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, int]:
        if self.no_bucket:
            raise self._client_error("NoSuchBucket", 404, "private-bucket is gone")
        if (Bucket, Key) not in self.objects:
            raise self._client_error(
                "404",
                404,
                "missing key in private-bucket for super-secret-value",
            )
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        if self.no_bucket:
            raise self._client_error("NoSuchBucket", 404, "private-bucket is gone")
        self.objects.pop((Bucket, Key), None)


def test_r2_storage_adapter_roundtrip_and_error_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2 put/get/delete works offline and never leaks provider details."""
    fake = _FakeR2Client()
    monkeypatch.setattr(
        s3_storage,
        "boto3",
        SimpleNamespace(client=lambda *args, **kwargs: fake),
    )
    monkeypatch.setattr(s3_storage, "_CLIENT_CACHE", {})

    storage = R2FileStorage(
        endpoint_url="https://r2.invalid",
        bucket="private-bucket",
        access_key_id=SecretStr("access-key"),
        secret_access_key=SecretStr("super-secret-value"),
        prefix="archive",
    )

    async def scenario() -> None:
        assert await storage.save("u/1/note.txt", b"hello r2") == "u/1/note.txt"
        assert fake.objects == {
            ("private-bucket", "archive/u/1/note.txt"): b"hello r2",
        }
        assert await storage.read("u/1/note.txt") == b"hello r2"
        assert fake.last_body is not None
        assert fake.last_body.closed is True
        assert await storage.head_size("u/1/note.txt") == len(b"hello r2")
        assert await storage.head_size("u/1/missing.txt") is None

        await storage.delete("u/1/note.txt")
        assert fake.objects == {}
        # S3 deletion is idempotent and must not turn a missing key into an error.
        await storage.delete("u/1/note.txt")

        with pytest.raises(StorageObjectMissingError) as missing:
            await storage.read("u/1/missing.txt")
        assert str(missing.value) == "The stored object was not found."
        assert "secret" not in str(missing.value).lower()
        assert "private-bucket" not in str(missing.value)

        fake.denied = True
        with pytest.raises(StorageUnavailableError) as unavailable:
            await storage.read("u/1/note.txt")
        assert str(unavailable.value) == "Object storage is unavailable."
        assert "secret" not in str(unavailable.value).lower()
        assert "private-bucket" not in str(unavailable.value)

        # A missing bucket must not look like a successfully deleted object.
        fake.denied = False
        fake.no_bucket = True
        with pytest.raises(StorageUnavailableError) as missing_bucket:
            await storage.delete("u/1/note.txt")
        assert str(missing_bucket.value) == "Object storage is unavailable."
        assert "bucket" not in str(missing_bucket.value).lower()

        with pytest.raises(ValueError):
            await storage.save("../escape.txt", b"not allowed")

    asyncio.run(scenario())


def test_spreadsheet_upload_extracts_searchable_sheets(client: TestClient) -> None:
    """A real xlsx upload indexes visible and hidden sheets and keeps its bytes."""
    workbook = Workbook()
    ledger = workbook.active
    ledger.title = "收支"
    ledger.merge_cells("A1:C1")
    ledger["A1"] = "2026 年度收支表"
    ledger["A2"] = "日期"
    ledger["B2"] = "項目"
    ledger["C2"] = "金額"
    ledger["A3"] = datetime.date(2026, 1, 1)
    ledger["B3"] = "房租"
    ledger["C3"] = 12000
    ledger["A4"] = datetime.date(2026, 2, 1)
    ledger["B4"] = "水電"
    ledger["C4"] = 2500.5
    ledger["A5"] = "合計"
    ledger["C5"] = "=SUM(C4:C5)"
    notes = workbook.create_sheet("Notes")
    notes["A1"] = "隱藏備註：貓咪預算"
    notes.sheet_state = "hidden"
    payload_buffer = io.BytesIO()
    workbook.save(payload_buffer)
    payload = payload_buffer.getvalue()

    uploaded = client.post(
        "/api/v1/files",
        data={"path": "/finance/2026-budget.xlsx"},
        files={"file": ("2026-budget.xlsx", payload, XLSX_MIME)},
    )
    assert uploaded.status_code == 201, uploaded.text
    file = uploaded.json()
    file_id = int(file["id"])
    assert file["extension"] == ".xlsx"
    assert file["mime_type"] == XLSX_MIME
    assert file["document_type"] == "spreadsheet"
    assert file["extraction_method"] == "text"
    assert int(file["total_chunks"]) >= 1
    assert file["has_original"] is True

    chunk_window = client.get(
        f"/api/v1/files/{file_id}/chunks/1",
        params={"chunk_range": 25},
    )
    assert chunk_window.status_code == 200, chunk_window.text
    window = chunk_window.json()
    assert window["chunk_start"] == 1
    assert window["chunk_end"] == int(file["total_chunks"])
    extracted_text = "\n".join(chunk["content"] for chunk in window["chunks"])
    for expected in (
        "## Sheet: 收支",
        "## Sheet: Notes (hidden)",
        "2026 年度收支表",
        "2026-01-01",
        "12000",
        "2500.5",
        "=SUM(C4:C5)",
        "隱藏備註：貓咪預算",
    ):
        assert expected in extracted_text, expected
    assert extracted_text.count("2026 年度收支表") >= 3

    search = client.get(
        "/api/v1/search",
        params={"query": "房租", "result_number": 5},
    )
    assert search.status_code == 200, search.text
    assert file_id in {item["file_id"] for item in search.json()["file_results"]}

    original = client.get(f"/api/v1/files/{file_id}/content")
    assert original.status_code == 200
    assert original.content == payload
    assert original.headers["content-type"] == XLSX_MIME


def test_spreadsheet_formula_fallback_and_limits() -> None:
    """Formula recovery is per-sheet, and the row/column caps stay visible."""
    formula_workbook = Workbook()
    first = formula_workbook.active
    first.title = "First"
    first["A1"] = "=1+1"
    first["B1"] = "=2+2"
    second = formula_workbook.create_sheet("Second")
    second["A1"] = "=3+3"
    second["B1"] = "=4+4"
    formula_buffer = io.BytesIO()
    formula_workbook.save(formula_buffer)
    formula_text = extract_spreadsheet_text(formula_buffer.getvalue(), ".xlsx")

    first_section, separator, second_section = formula_text.partition("## Sheet: Second")
    assert separator
    assert "## Sheet: First" in first_section
    assert "=1+1" in first_section
    assert "=2+2" in first_section
    assert "=3+3" not in first_section
    assert "=4+4" not in first_section
    assert "=3+3" in second_section
    assert "=4+4" in second_section
    assert "=1+1" not in second_section
    assert "=2+2" not in second_section

    # A used range that starts at column C must still map the recovered formula
    # onto the cropped calamine row. This guards the start-column offset bug.
    offset_workbook = Workbook()
    offset_sheet = offset_workbook.active
    offset_sheet.title = "Offset"
    offset_sheet["C3"] = "項目"
    offset_sheet["D3"] = "金額"
    offset_sheet["C4"] = "房租"
    offset_sheet["D4"] = "=C4*2"
    offset_buffer = io.BytesIO()
    offset_workbook.save(offset_buffer)
    offset_text = extract_spreadsheet_text(offset_buffer.getvalue(), ".xlsx")
    assert "=C4*2" in offset_text

    # A formula above and left of calamine's used-range start must survive too.
    above_workbook = Workbook()
    above_sheet = above_workbook.active
    above_sheet.title = "Above"
    above_sheet["A1"] = "=1+1"
    above_sheet["C6"] = "static"
    above_buffer = io.BytesIO()
    above_workbook.save(above_buffer)
    above_text = extract_spreadsheet_text(above_buffer.getvalue(), ".xlsx")
    assert "=1+1" in above_text

    # The renderer reserves its budget for the visible truncation notice.
    capped_text = render_spreadsheet(
        [SpreadsheetSheet(name="Long", hidden=False, rows=(("x" * 200,),))],
        max_chars=80,
    )
    assert "_Workbook text truncated at 80 characters._" in capped_text

    row_workbook = Workbook(write_only=True)
    row_sheet = row_workbook.create_sheet("Rows")
    for index in range(1, 10_002):
        row_sheet.append([f"row{index}"])
    row_buffer = io.BytesIO()
    row_workbook.save(row_buffer)
    row_text = extract_spreadsheet_text(row_buffer.getvalue(), ".xlsx")
    assert "row10000" in row_text
    assert "row10001" not in row_text
    assert "_Sheet truncated after 10,000 rows._" in row_text

    column_workbook = Workbook()
    column_sheet = column_workbook.active
    column_sheet.title = "Columns"
    column_sheet.append([f"col{index}" for index in range(1, 102)])
    column_buffer = io.BytesIO()
    column_workbook.save(column_buffer)
    column_text = extract_spreadsheet_text(column_buffer.getvalue(), ".xlsx")
    assert "col100" in column_text
    assert "col101" not in column_text
    assert "_Sheet truncated after 100 columns._" in column_text


def test_spreadsheet_ods_upload_extracts_table(client: TestClient) -> None:
    """A pretty-printed ODS uploads, extracts its table, and keeps its bytes."""
    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<office:document-content "
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'office:version="1.2">'
        "<office:body><office:spreadsheet>"
        '<table:table table:name="預算">'
        "<table:table-row>"
        '<table:table-cell office:value-type="string"><text:p>項目</text:p></table:table-cell>'
        '<table:table-cell office:value-type="string"><text:p>金額</text:p></table:table-cell>'
        "</table:table-row>"
        "<table:table-row>"
        '<table:table-cell office:value-type="string">'
        "<text:p>貓咪點心獨特值</text:p></table:table-cell>"
        '<table:table-cell office:value-type="float" office:value="8800">'
        "<text:p>8800</text:p></table:table-cell>"
        "</table:table-row>"
        "</table:table>"
        "</office:spreadsheet></office:body>"
        "</office:document-content>"
    ).encode()
    # SheetJS and other writers pretty-print content.xml between tags; calamine
    # rejects that archive shape, so extraction must normalize an in-memory copy.
    pretty_content_xml = content_xml.replace(b"><", b">\n  <")
    assert b">\n  <" in pretty_content_xml
    payload = _build_ods(pretty_content_xml)

    uploaded = client.post(
        "/api/v1/files",
        data={"path": "/finance/2026-budget.ods"},
        files={"file": ("2026-budget.ods", payload, ODS_MIME)},
    )
    assert uploaded.status_code == 201, uploaded.text
    file = uploaded.json()
    file_id = int(file["id"])
    assert file["extension"] == ".ods"
    assert file["mime_type"] == ODS_MIME
    assert file["document_type"] == "spreadsheet"
    assert file["extraction_method"] == "text"
    assert int(file["total_chunks"]) >= 1

    chunk_window = client.get(
        f"/api/v1/files/{file_id}/chunks/1",
        params={"chunk_range": 25},
    )
    assert chunk_window.status_code == 200, chunk_window.text
    extracted_text = "\n".join(chunk["content"] for chunk in chunk_window.json()["chunks"])
    assert "## Sheet: 預算" in extracted_text
    assert "貓咪點心獨特值" in extracted_text

    search = client.get(
        "/api/v1/search",
        params={"query": "貓咪點心獨特值", "result_number": 5},
    )
    assert search.status_code == 200, search.text
    assert file_id in {item["file_id"] for item in search.json()["file_results"]}

    # The fallback only feeds a normalized copy to calamine; the stored original
    # must remain byte-identical.
    original = client.get(f"/api/v1/files/{file_id}/content")
    assert original.status_code == 200
    assert original.content == payload
    assert original.headers["content-type"] == ODS_MIME


def test_spreadsheet_ods_repeated_empty_row_is_accepted() -> None:
    """LibreOffice's million-row empty padding is not a declared-grid bomb."""
    content_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<office:document-content "
        b'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        b'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        b'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        b'office:version="1.2">'
        b"<office:body><office:spreadsheet>"
        b'<table:table table:name="Padded">'
        b"<table:table-row>"
        b'<table:table-cell office:value-type="string"><text:p>Item</text:p>'
        b"</table:table-cell>"
        b'<table:table-cell office:value-type="string"><text:p>Qty</text:p>'
        b"</table:table-cell>"
        b"</table:table-row>"
        b"<table:table-row>"
        b'<table:table-cell office:value-type="string"><text:p>Bearing</text:p>'
        b"</table:table-cell>"
        b'<table:table-cell office:value-type="float" office:value="12">'
        b"<text:p>12</text:p></table:table-cell>"
        b"</table:table-row>"
        b'<table:table-row table:number-rows-repeated="1048568">'
        b'<table:table-cell table:number-columns-repeated="2"/>'
        b"</table:table-row>"
        b"</table:table></office:spreadsheet></office:body>"
        b"</office:document-content>"
    )

    text = extract_spreadsheet_text(_build_ods(content_xml), ".ods")

    assert "## Sheet: Padded" in text
    assert "| Item | Qty |" in text
    assert "Bearing" in text


def test_spreadsheet_ods_repeated_row_with_content_is_rejected() -> None:
    """A repeated row that actually carries a value remains a declared bomb."""
    content_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<office:document-content "
        b'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        b'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        b'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        b'office:version="1.2">'
        b"<office:body><office:spreadsheet>"
        b'<table:table table:name="Bomb">'
        b'<table:table-row table:number-rows-repeated="1048568">'
        b"<table:table-cell><text:p>x</text:p></table:table-cell>"
        b"</table:table-row>"
        b"</table:table></office:spreadsheet></office:body>"
        b"</office:document-content>"
    )

    with pytest.raises(SpreadsheetArchiveTooLargeError):
        extract_spreadsheet_text(_build_ods(content_xml), ".ods")


def test_pptx_upload_extracts_slides_tables_and_notes(client: TestClient) -> None:
    """A real pptx upload indexes slide markers, table cells, and speaker notes."""
    payload = build_pptx_deck()

    uploaded = client.post(
        "/api/v1/files",
        data={"path": "/workshop/quarterly-review.pptx"},
        files={"file": ("quarterly-review.pptx", payload, PPTX_MIME)},
    )
    assert uploaded.status_code == 201, uploaded.text
    file = uploaded.json()
    file_id = int(file["id"])
    assert file["extension"] == ".pptx"
    assert file["mime_type"] == PPTX_MIME
    assert file["document_type"] == "pptx"
    assert file["extraction_method"] == "text"
    assert int(file["total_chunks"]) >= 1
    assert file["has_original"] is True

    chunk_window = client.get(
        f"/api/v1/files/{file_id}/chunks/1",
        params={"chunk_range": 25},
    )
    assert chunk_window.status_code == 200, chunk_window.text
    extracted_text = "\n".join(chunk["content"] for chunk in chunk_window.json()["chunks"])
    assert "[Slide 1]" in extracted_text
    assert "[Slide 2]" in extracted_text
    assert "Quarterly review of the workshop budget" in extracted_text
    assert "Item | Qty" in extracted_text
    assert "Bearing | 12" in extracted_text
    assert "Mention the bearing replacement timeline." in extracted_text

    search = client.get(
        "/api/v1/search",
        params={"query": "bearing", "result_number": 5},
    )
    assert search.status_code == 200, search.text
    assert file_id in {item["file_id"] for item in search.json()["file_results"]}

    original = client.get(f"/api/v1/files/{file_id}/content")
    assert original.status_code == 200
    assert original.content == payload
    assert original.headers["content-type"] == PPTX_MIME


def test_pptx_allowed_extension_and_legacy_ppt_rejection(client: TestClient) -> None:
    """PPTX is an allowed upload/job type; a legacy binary .ppt is not."""
    from app.module.knowledge.service.file_service import ALLOWED_EXTENSIONS

    assert ".pptx" in ALLOWED_EXTENSIONS
    assert ".ppt" not in ALLOWED_EXTENSIONS

    payload = build_pptx_deck()
    worker = client.app.state.ingest_worker

    # The job-enqueue path stores the guessed OOXML MIME on the job and file.
    queued = client.post(
        "/api/v1/files/async",
        data={"path": "/workshop/queued-deck.pptx"},
        files={"file": ("queued-deck.pptx", payload, PPTX_MIME)},
    )
    assert queued.status_code == 202, queued.text
    job = queued.json()
    assert job["mime_type"] == PPTX_MIME
    assert client.portal is not None
    assert client.portal.call(worker.process_job, job["id"]) is not None
    state = client.get(f"/api/v1/files/ingest-jobs/{job['id']}").json()
    assert state["status"] == "ready"

    queued_file = client.get(f"/api/v1/files/{int(state['file_id'])}")
    assert queued_file.status_code == 200
    assert queued_file.json()["mime_type"] == PPTX_MIME
    assert queued_file.json()["document_type"] == "pptx"

    # Omitting the browser content type still resolves the OOXML MIME from .pptx.
    guessed = client.post(
        "/api/v1/files",
        data={"path": "/workshop/guessed-mime.pptx"},
        files={"file": ("guessed-mime.pptx", payload)},
    )
    assert guessed.status_code == 201, guessed.text
    assert guessed.json()["mime_type"] == PPTX_MIME

    legacy = client.post(
        "/api/v1/files",
        data={"path": "/workshop/legacy.ppt"},
        files={"file": ("legacy.ppt", b"legacy binary deck", "application/vnd.ms-powerpoint")},
    )
    assert legacy.status_code == 422, legacy.text
    assert legacy.json()["error"] == "unsupported_file_type"

    legacy_async = client.post(
        "/api/v1/files/async",
        data={"path": "/workshop/legacy-async.ppt"},
        files={
            "file": (
                "legacy-async.ppt",
                b"legacy binary deck",
                "application/vnd.ms-powerpoint",
            )
        },
    )
    assert legacy_async.status_code == 422, legacy_async.text
    assert legacy_async.json()["error"] == "unsupported_file_type"


@pytest.mark.parametrize(
    ("path", "payload", "content_type"),
    [
        (
            "/workshop/config/events.jsonl",
            b'{"event":"boot"}\n{"event":"ready"}\n',
            "application/x-ndjson",
        ),
        (
            "/workshop/config/settings.toml",
            b'title = "Apsor Archive"\n[server]\nport = 8000\n',
            "application/toml",
        ),
        (
            "/workshop/config/settings.ini",
            b"[server]\nport = 8000\n",
            "text/plain",
        ),
        (
            "/workshop/config/.env",
            b"APSOR_STORAGE_BACKEND=local\nAPSOR_PUBLIC_HOST=archive.example.com\n",
            "text/plain",
        ),
    ],
)
def test_structured_text_upload_types(
    client: TestClient,
    path: str,
    payload: bytes,
    content_type: str,
) -> None:
    """JSONL, TOML, INI, and dotenv files ingest as plain text originals."""
    uploaded = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], payload, content_type)},
    )
    assert uploaded.status_code == 201, uploaded.text
    body = uploaded.json()
    assert body["raw_file_path"] == path
    assert body["extension"] == "." + path.rsplit(".", 1)[-1].lower()
    assert body["mime_type"] == content_type

    content = client.get(f"/api/v1/files/{int(body['id'])}/content")
    assert content.status_code == 200
    assert content.content == payload

    # The durable upload path shares the same allowlist.
    queued = client.post(
        "/api/v1/files/async",
        data={"path": path.replace("/workshop/", "/workshop/queued/")},
        files={"file": ("queued" + body["extension"], payload, content_type)},
    )
    assert queued.status_code == 202, queued.text
    assert queued.json()["source_kind"] == "upload"


def test_spreadsheet_rejects_unsafe_or_unsupported_files(client: TestClient) -> None:
    """Corrupt, unsupported, and oversized archives keep the stable error envelope."""
    corrupt = client.post(
        "/api/v1/files",
        data={"path": "/finance/corrupt.xlsx"},
        files={"file": ("corrupt.xlsx", b"this is not an ooxml workbook", XLSX_MIME)},
    )
    assert corrupt.status_code == 422, corrupt.text
    assert corrupt.json()["error"] == "empty_content"

    unsupported = client.post(
        "/api/v1/files",
        data={"path": "/finance/budget.numbers"},
        files={"file": ("budget.numbers", b"not a supported workbook", "application/octet-stream")},
    )
    assert unsupported.status_code == 422, unsupported.text
    assert unsupported.json()["error"] == "unsupported_file_type"

    bomb_buffer = io.BytesIO()
    with zipfile.ZipFile(bomb_buffer, "w", zipfile.ZIP_STORED) as archive:
        for index in range(10_001):
            archive.writestr(f"entry{index}.xml", b"")
    bomb_payload = bomb_buffer.getvalue()

    bomb = client.post(
        "/api/v1/files",
        data={"path": "/finance/archive-bomb.xlsx"},
        files={"file": ("archive-bomb.xlsx", bomb_payload, XLSX_MIME)},
    )
    assert bomb.status_code == 413, bomb.text
    assert bomb.json()["error"] == "spreadsheet_archive_too_large"

    # ODS repeated rows are the pre-parse memory bomb: calamine must never see
    # this archive. The guard rejects the declared grid before allocation.
    repeated_content = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<office:document-content "
        b'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        b'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        b'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        b'office:version="1.2">'
        b"<office:body><office:spreadsheet>"
        b'<table:table table:name="Bomb">'
        b'<table:table-row table:number-rows-repeated="1048576">'
        b'<table:table-cell office:value-type="string"><text:p>x</text:p>'
        b"</table:table-cell></table:table-row>"
        b"</table:table></office:spreadsheet></office:body>"
        b"</office:document-content>"
    )
    repeated_buffer = io.BytesIO()
    with zipfile.ZipFile(repeated_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        mimetype_info = zipfile.ZipInfo("mimetype")
        mimetype_info.compress_type = zipfile.ZIP_STORED
        archive.writestr(mimetype_info, ODS_MIME)
        archive.writestr("content.xml", repeated_content)
    repeated = client.post(
        "/api/v1/files",
        data={"path": "/finance/repeated-rows.ods"},
        files={"file": ("repeated-rows.ods", repeated_buffer.getvalue(), ODS_MIME)},
    )
    assert repeated.status_code == 413, repeated.text
    assert repeated.json()["error"] == "spreadsheet_archive_too_large"

    # A forged XLSX dimension is rejected before calamine materializes it.
    dimension_buffer = io.BytesIO()
    with zipfile.ZipFile(dimension_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<dimension ref="A1:XFD1048576"/></worksheet>',
        )
    dimension = client.post(
        "/api/v1/files",
        data={"path": "/finance/forged-dimension.xlsx"},
        files={"file": ("forged-dimension.xlsx", dimension_buffer.getvalue(), XLSX_MIME)},
    )
    assert dimension.status_code == 413, dimension.text
    assert dimension.json()["error"] == "spreadsheet_archive_too_large"

    for response in (corrupt, unsupported, bomb, repeated, dimension):
        body = response.json()
        assert body["status"] == response.status_code
        assert body["error"] != "internal_error"
        assert body["detail"]
