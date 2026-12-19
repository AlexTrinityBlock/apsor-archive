"""Chat uploads are ordinary archive files: folder, upload, projection, backfill."""

import asyncio
import importlib.util
import json
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, text

from app.module.agent.dependencies import build_chat_upload_backfill
from app.module.agent.domain.chat_file_domain import FILES_HINT, legacy_image_file_name
from app.module.agent.service.tool_image_service import SHARED_TOOL_IMAGE_CACHE
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.domain.chat_upload_domain import chat_upload_file_name
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from app.shared.byte_stream import iterate_bytes
from tests.conftest import UserClient
from tests.helpers import create_text

MIGRATION = "alembic/versions/e3c9a7d1f5b8_chat_uploads_as_files.py"


def png_bytes(size: tuple[int, int] = (8, 8)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (180, 40, 40)).save(buffer, format="PNG")
    return buffer.getvalue()


class _FakeVisionExtractor:
    """Offline vision stand-in so an uploaded image ingests."""

    configured = True
    model_name = "fake-vision"

    async def extract(
        self,
        data: bytes,
        mime_type: str,
        *,
        system_prompt: str,
        mode: Literal["image", "document"] = "image",
    ) -> VisionDocument:
        del data, mime_type, system_prompt, mode
        return VisionDocument(
            text="A red square.",
            caption="Square",
            ocr_text="",
            title="Square",
            summary="A red square.",
            document_type="photo",
            tags=["photo"],
            language="en",
            description="A red square.",
            tables=[],
        )


@pytest.fixture(autouse=True)
def _fresh_rendition_cache() -> None:
    SHARED_TOOL_IMAGE_CACHE.clear()


def upload_chat_file(
    client: TestClient,
    name: str = "pasted.png",
    data: bytes | None = None,
    *,
    mime_type: str = "image/png",
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/files/chat-uploads",
        files={"file": (name, data if data is not None else png_bytes(), mime_type)},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _conversation(client: TestClient) -> int:
    response = client.post("/api/v1/agent/conversations", json={"title": "Files"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _send(
    client: TestClient,
    conversation_id: int,
    content: str,
    file_ids: list[int] | None = None,
    *,
    expect: int = 200,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"content": content}
    if file_ids is not None:
        payload["file_ids"] = file_ids
    response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json=payload,
        headers={"Accept": "application/json"},
    )
    assert response.status_code == expect, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _user_messages(fake: FakeChatGenerator, request: int = -1) -> list[Any]:
    return [
        message["content"]
        for message in fake.requests[request].messages
        if message.get("role") == "user"
    ]


def _process(client: TestClient, job_id: int) -> None:
    client.app.state.vision_extractor = _FakeVisionExtractor()
    client.portal.call(client.app.state.ingest_worker.process_job, job_id)


def test_first_upload_creates_the_system_folder_and_names_never_collide(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    assert client.get("/api/v1/files/chat-uploads/folder").json() == {"folder": None}

    first = upload_chat_file(client)
    second = upload_chat_file(client)
    # The folder always has its canonical root path; the UI localizes the label.
    assert first["folder"]["path"] == "/Chat uploads"
    assert first["folder"]["system_role"] == "chat_upload"
    assert first["path"] == "/Chat uploads/pasted.png"
    # Each upload is a new file; a taken name gets a suffix, never a version.
    assert second["path"] == "/Chat uploads/pasted (2).png"
    assert first["file_id"] != second["file_id"]
    folder = client.get("/api/v1/files/chat-uploads/folder").json()["folder"]
    assert folder["id"] == first["folder"]["id"]
    assert folder["system_role"] == "chat_upload"

    with owner_engine.connect() as connection:
        roles = connection.execute(
            text("SELECT path, system_role FROM folder WHERE system_role IS NOT NULL")
        ).all()
        targets = (
            connection.execute(text("SELECT target_file_id FROM file_ingest_job ORDER BY id"))
            .scalars()
            .all()
        )
    assert roles == [("/Chat uploads", "chat_upload")]
    assert targets == [first["file_id"], second["file_id"]]


def test_an_ordinary_folder_at_the_path_becomes_the_locked_system_folder(
    client: TestClient,
) -> None:
    created = client.post("/api/v1/folders", json={"path": "/Chat uploads"})
    assert created.status_code in {200, 201}, created.text
    assert created.json()["system_role"] is None
    kept = create_text(client, "/Chat uploads/kept.md", "Already here.")
    first = upload_chat_file(client)
    # The ordinary folder gains the role and keeps what it held.
    assert first["folder"]["id"] == created.json()["id"]
    assert first["folder"]["system_role"] == "chat_upload"
    assert first["path"] == "/Chat uploads/pasted.png"
    assert client.get(f"/api/v1/files/{kept['id']}").json()["raw_file_path"] == (
        "/Chat uploads/kept.md"
    )
    _process(client, first["job_id"])

    renamed = client.post(
        "/api/v1/folders/rename",
        json={"path": "/Chat uploads", "new_name": "From chat"},
    )
    assert renamed.status_code == 409, renamed.text
    assert renamed.json()["error"] == "system_folder_locked"
    deleted = client.post("/api/v1/files/batch-delete", json={"folder_paths": ["/Chat uploads"]})
    assert deleted.status_code == 409, deleted.text
    # The files inside stay fully manageable.
    removed = client.post("/api/v1/files/batch-delete", json={"file_ids": [first["file_id"]]})
    assert removed.status_code == 200, removed.text
    again = upload_chat_file(client, "c.png")
    assert again["folder"]["id"] == created.json()["id"]
    assert again["path"] == "/Chat uploads/c.png"


def test_a_chat_upload_is_embedded_and_searchable_like_any_file(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    """The normal ingest path embeds it with the active model; search finds it."""
    library = create_text(client, "/notes/plain.md", "An ordinary library note.")
    uploaded = upload_chat_file(
        client,
        "lantern.md",
        b"# Harbour lantern\nThe brass lantern hangs by the harbour gate.",
        mime_type="text/markdown",
    )
    _process(client, uploaded["job_id"])

    with owner_engine.connect() as connection:
        models = dict(
            connection.execute(
                text(
                    "SELECT source_id, array_agg(DISTINCT coalesce(embedding_model, '')) "
                    "FROM chunk WHERE source_kind = 'file' AND source_id IN (:a, :b) "
                    "AND is_current GROUP BY source_id"
                ),
                {"a": library["id"], "b": uploaded["file_id"]},
            ).all()
        )
    assert models[uploaded["file_id"]] == models[library["id"]]
    assert "" not in models[uploaded["file_id"]]

    found = client.get("/api/v1/search", params={"query": "brass lantern harbour"})
    assert found.status_code == 200, found.text
    assert uploaded["file_id"] in {item["file_id"] for item in found.json()["file_results"]}


def test_unsupported_types_are_refused_before_storage(client: TestClient) -> None:
    response = client.post(
        "/api/v1/files/chat-uploads",
        files={"file": ("tool.exe", b"MZ", "application/octet-stream")},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "unsupported_file_type"
    assert client.get("/api/v1/files/chat-uploads/folder").json() == {"folder": None}


def test_the_model_sees_file_lines_and_the_image_not_the_text(client: TestClient) -> None:
    image = upload_chat_file(client)
    note = upload_chat_file(
        client, "notes.md", b"# Secret plan\nDo not inline me.", mime_type="text/markdown"
    )
    fake = FakeChatGenerator.from_texts("Seen.", "Again.")
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)

    turn = _send(client, conversation_id, "What is this?", [image["file_id"], note["file_id"]])
    user_entry = next(entry for entry in turn["entries"] if entry["kind"] == "pi.user")
    items = user_entry["data"]["attachments"]
    assert [item["file_id"] for item in items] == [image["file_id"], note["file_id"]]
    assert items[0]["image_ref"]["variant"] == "upload"
    assert "image_ref" not in items[1]

    content = _user_messages(fake)[-1]
    assert isinstance(content, list)
    block = next(part["text"] for part in content if "<chat_files>" in part.get("text", ""))
    assert f'[file:{image["file_id"]} name="pasted.png" type="image/png"' in block
    assert f'[file:{note["file_id"]} name="notes.md" type="text/markdown"' in block
    assert FILES_HINT in block
    assert "Do not inline me" not in str(content)
    images = [part for part in content if part["type"] == "image_url"]
    assert len(images) == 1
    assert images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    # Ingest finishing changes nothing the model already saw (append-only).
    _process(client, image["job_id"])
    _process(client, note["job_id"])
    _send(client, conversation_id, "And now?")
    assert _user_messages(fake, 1)[0] == content


def test_a_model_without_vision_gets_only_the_file_line(client: TestClient) -> None:
    client.app.state.agent_vision_override = False
    image = upload_chat_file(client)
    fake = FakeChatGenerator.from_texts("Text only.")
    client.app.state.agent_chat_generator = fake
    turn = _send(client, _conversation(client), "", [image["file_id"]])
    item = next(e for e in turn["entries"] if e["kind"] == "pi.user")["data"]["attachments"][0]
    assert "image_ref" not in item
    content = _user_messages(fake)[-1]
    assert isinstance(content, str)
    assert content.startswith("<chat_files>")
    assert f"[file:{image['file_id']} " in content


def _first_user_content(fake: FakeChatGenerator, request: int) -> Any:
    return _user_messages(fake, request)[0]


def test_the_file_text_replays_byte_identical_across_a_basket_move(
    client: TestClient,
) -> None:
    """Only the image part follows availability; the <chat_files> text never changes."""
    image = upload_chat_file(client)
    note = upload_chat_file(client, "plan.md", b"# Plan\nStep one.", mime_type="text/markdown")
    _process(client, image["job_id"])
    _process(client, note["job_id"])
    fake = FakeChatGenerator.from_texts("First.", "Second.", "Third.", "Fourth.")
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    _send(client, conversation_id, "Keep these.", [image["file_id"], note["file_id"]])
    original = _first_user_content(fake, 0)
    block = next(part["text"] for part in original if "<chat_files>" in part.get("text", ""))

    deleted = client.post(
        "/api/v1/files/batch-delete",
        json={"file_ids": [image["file_id"], note["file_id"]]},
    )
    assert deleted.status_code == 200, deleted.text
    _send(client, conversation_id, "Are they still there?")
    while_basketed = _first_user_content(fake, 1)
    # The files text is the same bytes; only the image became a short note.
    assert isinstance(while_basketed, str)
    assert block in while_basketed
    assert f"[The image of file {image['file_id']} can no longer be loaded.]" in while_basketed
    assert "no longer available" not in block

    for file_id in (image["file_id"], note["file_id"]):
        restored = client.post(f"/api/v1/trash/files/{file_id}/restore")
        assert restored.status_code == 200, restored.text
    _send(client, conversation_id, "And now?")
    assert _first_user_content(fake, 2) == original


def test_files_must_be_the_accounts_own(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    uploaded = upload_chat_file(alice.client)
    bob.client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("No.")
    refused = _send(
        bob.client, _conversation(bob.client), "Look.", [uploaded["file_id"]], expect=422
    )
    assert refused["error"] == "agent_chat_file_invalid"
    too_many = _send(
        alice.client,
        _conversation(alice.client),
        "Look.",
        list(range(1, 10)),
        expect=400,
    )
    assert too_many["error"] == "invalid_request"


def test_backfill_moves_a_retired_chat_image_into_the_archive(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Old.", "New.")
    conversation_id = _conversation(client)
    turn = _send(client, conversation_id, "An old message.")
    entry_id = next(e for e in turn["entries"] if e["kind"] == "pi.user")["id"]
    user_id = client.get("/api/v1/auth/me").json()["user_id"]
    data = png_bytes((16, 12))
    old_key = f"users/{user_id}/chat-images/legacy.png"
    storage = client.app.state.storage
    asyncio.run(storage.save_stream(old_key, iterate_bytes(data)))
    legacy = {"id": 900, "file_name": "old.png", "mime_type": "image/png", "size_bytes": len(data)}
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_entry SET data = data || jsonb_build_object("
                "'attachments', jsonb_build_array(CAST(:item AS jsonb))) WHERE id = :id"
            ),
            {"item": json.dumps(legacy), "id": entry_id},
        )
        for row_id, key in ((900, old_key), (901, f"users/{user_id}/chat-images/gone.png")):
            connection.execute(
                text(
                    "INSERT INTO chat_upload_backfill (id, user_id, conversation_id, entry_id, "
                    "storage_key, storage_backend, file_name, mime_type, size_bytes, width, "
                    "height, content_hash, created_at, updated_at) VALUES (:id, :user_id, "
                    ":conversation_id, :entry_id, :key, 'local', 'old.png', 'image/png', "
                    ":size, 16, 12, :hash, now(), now())"
                ),
                {
                    "id": row_id,
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "entry_id": entry_id,
                    "key": key,
                    "size": len(data),
                    "hash": "0" * 64,
                },
            )

    backfill = build_chat_upload_backfill(client.app.state)
    outcomes = client.portal.call(backfill.run_once)
    assert outcomes == {"done": 1, "missing": 1}
    assert client.portal.call(backfill.run_once) == {}

    with owner_engine.connect() as connection:
        rows = dict(
            connection.execute(
                text("SELECT id, status FROM chat_upload_backfill ORDER BY id")
            ).all()
        )
        file_id = connection.execute(
            text("SELECT file_id FROM chat_upload_backfill WHERE id = 900")
        ).scalar_one()
        stored = connection.execute(
            text("SELECT data -> 'attachments' FROM agent_entry WHERE id = :id"),
            {"id": entry_id},
        ).scalar_one()
    assert rows == {900: "done", 901: "missing"}
    assert stored[0]["file_id"] == file_id
    assert stored[0]["image_ref"]["file_id"] == file_id
    with pytest.raises(FileNotFoundError):
        asyncio.run(storage.read(old_key))
    folder = client.get("/api/v1/files/chat-uploads/folder").json()["folder"]
    assert folder["path"] == "/Chat uploads"

    # The old turn now shows the file to the model again.
    fake = FakeChatGenerator.from_texts("Seen.")
    client.app.state.agent_chat_generator = fake
    _send(client, conversation_id, "Do you still see it?")
    first = _user_messages(fake)[0]
    assert any(part.get("type") == "image_url" for part in first)


# ------------------------------------------------------------ review additions


def test_file_names_keep_their_extension_when_cut() -> None:
    long_name = "a" * 300 + ".png"
    cut = chat_upload_file_name(long_name)
    assert cut.endswith(".png")
    assert len(cut) <= 240
    assert legacy_image_file_name("IMG_1234", "image/jpeg") == "IMG_1234.jpg"
    assert legacy_image_file_name("photo.jfif", "image/jpeg") == "photo.jfif.jpg"
    assert legacy_image_file_name("shot.WEBP", "image/webp") == "shot.WEBP"
    assert legacy_image_file_name("  ", "image/png") == "chat-image.png"


def test_a_shared_file_id_is_not_the_accounts_own(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    shared = create_text(alice.client, "/notes/shared.md", "A shared note.")
    response = alice.client.post(
        "/api/v1/shares",
        json={"file_id": shared["id"], "recipient_user_id": bob.user_id},
    )
    assert response.status_code == 201, response.text
    bob.client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("No.")
    refused = _send(bob.client, _conversation(bob.client), "Look.", [int(shared["id"])], expect=422)
    assert refused["error"] == "agent_chat_file_invalid"


def test_read_file_tells_the_model_a_new_upload_is_still_indexing(client: TestClient) -> None:
    uploaded = upload_chat_file(
        client, "report.pdf", b"%PDF-1.4\n%%EOF\n", mime_type="application/pdf"
    )
    fake = FakeChatGenerator(
        [
            tool_call_result("read_file", {"file_id": uploaded["file_id"]}, call_id="call_r"),
            text_result("Later, then."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    turn = _send(client, _conversation(client), "Read it.", [uploaded["file_id"]])
    result = next(e for e in turn["entries"] if e["kind"] == "pi.tool-result")
    model_text = json.dumps(result["model"], ensure_ascii=False)
    assert "file_indexing" in model_text or "still being indexed" in model_text


class _FlakyStorage:
    """Wrap the real storage; fail reads or deletes on demand."""

    def __init__(self, inner: Any, *, fail_read: bool = False, fail_delete: bool = False):
        self.inner = inner
        self.fail_read = fail_read
        self.fail_delete = fail_delete
        self.deletes = 0

    async def read(self, key: str, *, backend: str | None = None) -> bytes:
        if self.fail_read:
            raise RuntimeError("read refused")
        return bytes(await self.inner.read(key, backend=backend))

    async def delete(self, key: str, *, backend: str | None = None) -> None:
        self.deletes += 1
        if self.fail_delete:
            raise RuntimeError("delete refused")
        await self.inner.delete(key, backend=backend)


def _legacy_world(
    client: TestClient,
    owner_engine: Engine,
    rows: list[tuple[int, str, str, bytes]],
    *,
    compaction: bool = False,
) -> tuple[int, int, int | None]:
    """A user entry (and optionally a compaction) naming retired images, plus ledger rows.

    ``rows`` holds ``(id, file_name, mime_type, bytes)``; each object is stored.
    """
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Old.", "New.")
    conversation_id = _conversation(client)
    turn = _send(client, conversation_id, "An old message.")
    entry_id = int(next(e for e in turn["entries"] if e["kind"] == "pi.user")["id"])
    user_id = int(client.get("/api/v1/auth/me").json()["user_id"])
    storage = client.app.state.storage
    items = []
    compaction_id: int | None = None
    with owner_engine.begin() as connection:
        for row_id, name, mime, data in rows:
            key = f"users/{user_id}/chat-images/legacy-{row_id}"
            asyncio.run(storage.save_stream(key, iterate_bytes(data)))
            items.append(
                {"id": row_id, "file_name": name, "mime_type": mime, "size_bytes": len(data)}
            )
            connection.execute(
                text(
                    "INSERT INTO chat_upload_backfill (id, user_id, conversation_id, entry_id, "
                    "storage_key, storage_backend, file_name, mime_type, size_bytes, width, "
                    "height, content_hash, created_at, updated_at) VALUES (:id, :user_id, "
                    ":conversation_id, :entry_id, :key, 'local', :name, :mime, :size, 8, 8, "
                    ":hash, now(), now())"
                ),
                {
                    "id": row_id,
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "entry_id": entry_id,
                    "key": key,
                    "name": name,
                    "mime": mime,
                    "size": len(data),
                    "hash": "0" * 64,
                },
            )
        document = json.dumps({"attachments": items})
        connection.execute(
            text("UPDATE agent_entry SET data = data || CAST(:doc AS jsonb) WHERE id = :id"),
            {"doc": document, "id": entry_id},
        )
        if compaction:
            compaction_id = int(
                connection.execute(
                    text(
                        "INSERT INTO agent_entry (conversation_id, user_id, kind, model, data, "
                        "created_at) VALUES (:conversation, :user_id, 'pi.compaction', "
                        "CAST(:model AS jsonb), CAST(:doc AS jsonb), now()) RETURNING id"
                    ),
                    {
                        "conversation": conversation_id,
                        "user_id": user_id,
                        "model": json.dumps([{"role": "user", "content": "<compaction/>"}]),
                        "doc": document,
                    },
                ).scalar_one()
            )
    return conversation_id, entry_id, compaction_id


def _ledger(owner_engine: Engine) -> dict[int, tuple[str, int, int | None]]:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, status, attempts, file_id FROM chat_upload_backfill ORDER BY id")
        ).all()
    return {int(row[0]): (str(row[1]), int(row[2]), row[3]) for row in rows}


def _attachments(owner_engine: Engine, entry_id: int) -> list[dict[str, Any]]:
    with owner_engine.connect() as connection:
        value = connection.execute(
            text("SELECT data -> 'attachments' FROM agent_entry WHERE id = :id"),
            {"id": entry_id},
        ).scalar_one()
    return list(value)


def _jpeg(size: tuple[int, int] = (8, 8)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (20, 90, 160)).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_backfill_names_without_an_image_extension_and_rewrites_compactions(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    _conversation_id, entry_id, compaction_id = _legacy_world(
        client,
        owner_engine,
        [(910, "IMG_1234", "image/jpeg", _jpeg()), (911, "photo.jfif", "image/jpeg", _jpeg())],
        compaction=True,
    )
    backfill = build_chat_upload_backfill(client.app.state)
    assert client.portal.call(backfill.run_once) == {"done": 2}
    assert {status for status, _a, _f in _ledger(owner_engine).values()} == {"done"}
    for target in (entry_id, compaction_id):
        assert target is not None
        items = _attachments(owner_engine, target)
        assert [item["file_name"] for item in items] == ["IMG_1234.jpg", "photo.jfif.jpg"]
        assert all(isinstance(item["file_id"], int) and "id" not in item for item in items)


def test_a_backfill_row_that_cannot_be_read_fails_after_five_attempts(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    _legacy_world(client, owner_engine, [(920, "a.png", "image/png", png_bytes())])
    backfill = build_chat_upload_backfill(client.app.state)
    backfill.storage = _FlakyStorage(client.app.state.storage, fail_read=True)
    for attempt in range(1, 5):
        assert client.portal.call(backfill.run_once) == {"pending": 1}
        assert _ledger(owner_engine)[920] == ("pending", attempt, None)
    assert client.portal.call(backfill.run_once) == {"failed": 1}
    assert _ledger(owner_engine)[920] == ("failed", 5, None)
    assert client.portal.call(backfill.run_once) == {}


def test_a_failed_old_object_delete_stays_moved_and_retries_until_the_cap(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    _legacy_world(client, owner_engine, [(930, "a.png", "image/png", png_bytes())])
    backfill = build_chat_upload_backfill(client.app.state)
    flaky = _FlakyStorage(client.app.state.storage, fail_delete=True)
    backfill.storage = flaky
    assert client.portal.call(backfill.run_once) == {"moved": 1}
    status, attempts, file_id = _ledger(owner_engine)[930]
    assert (status, attempts) == ("moved", 1) and file_id is not None
    for attempt in range(2, 5):
        assert client.portal.call(backfill.run_once) == {"moved": 1}
        assert _ledger(owner_engine)[930] == ("moved", attempt, file_id)
    assert client.portal.call(backfill.run_once) == {"failed": 1}
    assert _ledger(owner_engine)[930] == ("failed", 5, file_id)
    assert flaky.deletes == 5
    # The move itself stands: the transcript names the file.
    assert client.portal.call(backfill.run_once) == {}


def _load_chat_upload_migration() -> Any:
    path = Path(__file__).resolve().parents[1] / MIGRATION
    spec = importlib.util.spec_from_file_location("chat_upload_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_down_and_up_keeps_the_file_link_of_moved_images(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    _conversation_id, entry_id, _ = _legacy_world(
        client, owner_engine, [(940, "kept.png", "image/png", png_bytes())]
    )
    backfill = build_chat_upload_backfill(client.app.state)
    assert client.portal.call(backfill.run_once) == {"done": 1}
    moved = _attachments(owner_engine, entry_id)[0]
    module = _load_chat_upload_migration()
    assert module.down_revision == "bff9e9e9f736"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                old = connection.execute(
                    text("SELECT deleted_at IS NOT NULL FROM agent_chat_attachment WHERE id = 940")
                ).scalar_one()
                assert old is True
                item = connection.execute(
                    text("SELECT data -> 'attachments' -> 0 FROM agent_entry WHERE id = :id"),
                    {"id": entry_id},
                ).scalar_one()
                assert item["id"] == 940 and (item["width"], item["height"]) == (8, 8)
                assert item["file_id"] == moved["file_id"]
                assert item["image_ref"] == moved["image_ref"]

                module.upgrade()
                again = connection.execute(
                    text("SELECT data -> 'attachments' -> 0 FROM agent_entry WHERE id = :id"),
                    {"id": entry_id},
                ).scalar_one()
                assert again["file_id"] == moved["file_id"]
                assert again["image_ref"] == moved["image_ref"]
                assert (
                    connection.execute(
                        text("SELECT count(*) FROM chat_upload_backfill")
                    ).scalar_one()
                    == 0
                )
        finally:
            transaction.rollback()
