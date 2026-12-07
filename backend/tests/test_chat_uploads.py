"""Chat uploads are ordinary archive files: folder, upload, projection, backfill."""

import asyncio
import json
from collections.abc import Callable
from io import BytesIO
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, text

from app.module.agent.dependencies import build_chat_upload_backfill
from app.module.agent.domain.chat_file_domain import FILES_HINT
from app.module.agent.service.tool_image_service import SHARED_TOOL_IMAGE_CACHE
from app.module.agent.test.fake_chat_generator import FakeChatGenerator
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from app.shared.byte_stream import iterate_bytes
from tests.conftest import UserClient
from tests.helpers import create_text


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
    folder_name: str | None = "Chat uploads",
) -> dict[str, Any]:
    form = {"folder_name": folder_name} if folder_name is not None else None
    response = client.post(
        "/api/v1/files/chat-uploads",
        files={"file": (name, data if data is not None else png_bytes(), mime_type)},
        data=form,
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


def test_first_upload_creates_the_flagged_folder_and_names_never_collide(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    assert client.get("/api/v1/files/chat-uploads/folder").json() == {"folder": None}

    first = upload_chat_file(client, folder_name="聊天上傳")
    second = upload_chat_file(client)
    assert first["folder"]["path"] == "/聊天上傳"
    assert first["path"] == "/聊天上傳/pasted.png"
    # Each upload is a new file; a taken name gets a suffix, never a version.
    assert second["path"] == "/聊天上傳/pasted (2).png"
    assert first["file_id"] != second["file_id"]
    folder = client.get("/api/v1/files/chat-uploads/folder").json()["folder"]
    assert folder["id"] == first["folder"]["id"]

    with owner_engine.connect() as connection:
        roles = connection.execute(
            text("SELECT path, system_role FROM folder WHERE system_role IS NOT NULL")
        ).all()
        targets = (
            connection.execute(text("SELECT target_file_id FROM file_ingest_job ORDER BY id"))
            .scalars()
            .all()
        )
    assert roles == [("/聊天上傳", "chat_upload")]
    assert targets == [first["file_id"], second["file_id"]]


def test_a_taken_folder_name_and_a_deleted_folder(client: TestClient) -> None:
    created = client.post("/api/v1/folders", json={"path": "/Chat uploads"})
    assert created.status_code in {200, 201}, created.text
    first = upload_chat_file(client)
    assert first["folder"]["path"] == "/Chat uploads (2)"
    # A folder with a file still indexing cannot move; wait for the job.
    _process(client, first["job_id"])

    renamed = client.post(
        "/api/v1/folders/rename",
        json={"path": "/Chat uploads (2)", "new_name": "From chat"},
    )
    assert renamed.status_code == 200, renamed.text
    # The flag stays with the renamed folder.
    second = upload_chat_file(client, "b.png")
    assert second["path"] == "/From chat/b.png"

    _process(client, second["job_id"])
    deleted = client.post(
        "/api/v1/files/batch-delete",
        json={"folder_paths": ["/From chat"]},
    )
    assert deleted.status_code == 200, deleted.text
    fresh = upload_chat_file(client, "c.png")
    assert fresh["folder"]["path"] == "/Chat uploads (2)"
    assert fresh["folder"]["id"] != first["folder"]["id"]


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


def test_a_deleted_file_becomes_an_explicit_note(client: TestClient) -> None:
    image = upload_chat_file(client)
    _process(client, image["job_id"])
    fake = FakeChatGenerator.from_texts("First.", "Second.")
    client.app.state.agent_chat_generator = fake
    conversation_id = _conversation(client)
    _send(client, conversation_id, "Keep this.", [image["file_id"]])

    deleted = client.post("/api/v1/files/batch-delete", json={"file_ids": [image["file_id"]]})
    assert deleted.status_code == 200, deleted.text
    _send(client, conversation_id, "Is it still there?")
    first = _user_messages(fake, 1)[0]
    assert f"[file {image['file_id']} is no longer available]" in str(first)
    assert not any(part.get("type") == "image_url" for part in first if isinstance(part, dict))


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
