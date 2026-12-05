"""read_file page (archive-tools-v31): open a file at a page of the original document.

Covers the argument contract (page >= 1, never with grep), the frozen schema
of earlier conversations (no page, and a page they send is refused), the page
lookup in PostgreSQL (first covering chunk, a chunk spanning two pages, the
known page span on a miss, RLS), and the shown card (``page`` and a
``viewer_url`` with ``page=N``).
"""

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Engine, text

from app.module.agent.domain.tool_args import ReadFileArgs
from app.module.agent.domain.tool_catalog import (
    TOOLS_VERSION,
    page_arg_offered,
    tool_definitions,
)
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.repository.chunk_repository import ChunkRepository
from app.module.knowledge.schema.file_schema import (
    ChunkSchema,
    FileChunksSchema,
    FilePageLocationSchema,
    FileSchema,
)
from tests.conftest import UserClient
from tests.helpers import create_text

CONVERSATIONS = "/api/v1/agent/conversations"
# sha256 of the read_file definition at archive-tools-v30 (json, sorted keys),
# computed from the code before this change. Every conversation frozen on v30
# keeps exactly these bytes.
V30_READ_FILE_DIGEST = "f10953479ec2e90d6dbf393d313a223a433f87e0d080801134ca3d7d92e76c8b"


# --- arguments and schema -------------------------------------------------------------


def test_page_argument_contract() -> None:
    assert ReadFileArgs.model_validate({"file_id": 3}).page is None
    args = ReadFileArgs.model_validate({"file_id": 3, "page": 12, "chunk": 4})
    assert args.page == 12 and args.chunk == 4
    for invalid in ({"page": 0}, {"page": -1}, {"page": 2, "grep": "plum"}):
        with pytest.raises(ValidationError):
            ReadFileArgs.model_validate({"file_id": 3, **invalid})


def _read_file_definition(companion: bool) -> dict[str, Any]:
    return next(
        item
        for item in tool_definitions(companion=companion)
        if item["function"]["name"] == "read_file"
    )


def test_v31_schema_offers_page_and_v30_bytes_are_unchanged() -> None:
    assert TOOLS_VERSION == "archive-tools-v34"
    for companion in (False, True):
        definition = _read_file_definition(companion)
        properties = definition["function"]["parameters"]["properties"]
        page = properties["page"]
        assert {"minimum": 1, "type": "integer"} in page["anyOf"]
        assert "PPTX slide" in page["description"] and "show_user_file" in page["description"]
        # Without page the definition is byte-identical to the frozen v30 one.
        del properties["page"]
        rendered = json.dumps(definition, sort_keys=True, ensure_ascii=False)
        assert hashlib.sha256(rendered.encode()).hexdigest() == V30_READ_FILE_DIGEST


def test_page_is_offered_from_v31_only() -> None:
    assert page_arg_offered(None) and page_arg_offered("")
    assert page_arg_offered("archive-tools-v31")
    assert not page_arg_offered("archive-tools-v30")
    assert not page_arg_offered("archive-tools-v9")
    assert not page_arg_offered("legacy")


# --- registry dispatch with a fake file service ---------------------------------------


def _file(total_chunks: int = 3) -> FileSchema:
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    return FileSchema(
        id=9,
        raw_file_path="/papers/report.pdf",
        file_name="report.pdf",
        extension=".pdf",
        mime_type="application/pdf",
        size_bytes=100,
        version=1,
        supersedes_file_id=None,
        is_current=True,
        total_chunks=total_chunks,
        has_original=True,
        ai_summary=None,
        ai_tags=[],
        document_type="pdf",
        extraction_method="text",
        vision_prompt_sha256=None,
        vision_prompt_mode=None,
        vision_description_language=None,
        created_at=stamp,
        updated_at=stamp,
        deleted_at=None,
    )


class _Files:
    """Chunks 1 (pages 1-3), 2 (pages 4-5), 3 (page 5)."""

    def __init__(self, location: FilePageLocationSchema) -> None:
        self.location = location
        self.reads: list[dict[str, Any]] = []

    async def locate_page(self, file_id: int, page: int) -> FilePageLocationSchema:
        return self.location.model_copy(update={"file_id": file_id, "page": page})

    async def read_chunks(
        self, file_id: int, *, chunk: int, chunk_range: int, from_chunk: bool = False
    ) -> FileChunksSchema:
        self.reads.append({"chunk": chunk, "chunk_range": chunk_range, "from_chunk": from_chunk})
        pages = {1: (1, 3), 2: (4, 5), 3: (5, 5)}
        start = chunk if from_chunk else max(1, chunk - chunk_range)
        end = min(3, chunk + chunk_range)
        return FileChunksSchema(
            file_id=file_id,
            raw_file_path="/papers/report.pdf",
            file_name="report.pdf",
            update_time=datetime(2026, 1, 1, tzinfo=UTC),
            total_chunks=3,
            chunk_start=start,
            chunk_end=end,
            chunks=[
                ChunkSchema(
                    chunk=index,
                    content=f"Chunk {index} text.",
                    char_count=13,
                    token_count=3,
                    is_current=True,
                    page_start=pages[index][0],
                    page_end=pages[index][1],
                )
                for index in range(start, end + 1)
            ],
        )

    async def get_file(self, file_id: int) -> FileSchema:
        return _file()

    async def card_preview(self, file_id: int) -> None:
        return None


def _outcome(
    tools_version: str | None,
    arguments: dict[str, Any],
    location: FilePageLocationSchema | None = None,
) -> tuple[Any, _Files]:
    files = _Files(
        location or FilePageLocationSchema(file_id=9, page=5, chunk=2, first_page=1, last_page=5)
    )

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(file_service=files)

    outcome = asyncio.run(
        AgentToolRegistry(scope).execute(
            "read_file",
            {"file_id": 9, **arguments},
            call_id="call-1",
            max_chars=8000,
            tools_version=tools_version,
        )
    )
    return outcome, files


def test_frozen_conversations_cannot_send_page() -> None:
    frozen, files = _outcome("archive-tools-v30", {"page": 5})
    assert frozen.status == "error"
    assert frozen.data["error_code"] == "invalid_tool_arguments"
    assert "page is not available" in frozen.content
    assert files.reads == []
    # A frozen conversation's ordinary read is untouched.
    plain, _ = _outcome("archive-tools-v30", {"chunk": 2, "chunk_range": 0})
    assert plain.status == "ok"
    assert "page" not in parse(plain.content).attrib
    assert plain.data["viewer_url"] == "/viewer/file/9?chunk=2"


def test_page_opens_the_window_at_its_first_chunk() -> None:
    outcome, files = _outcome(TOOLS_VERSION, {"page": 5, "chunk": 3, "chunk_range": 1})
    assert outcome.status == "ok"
    # chunk is ignored; the window starts at the page and reads forward.
    assert files.reads == [{"chunk": 2, "chunk_range": 1, "from_chunk": True}]
    root = parse(outcome.content)
    assert root.tag == "file" and root.get("page") == "5"
    assert root.get("chunk_start") == "2" and root.get("chunk_end") == "3"
    assert [chunk.get("index") for chunk in root.findall("chunk")] == ["2", "3"]
    assert root.find("chunk").get("pages") == "4-5"  # type: ignore[union-attr]
    assert outcome.data["page"] == 5
    assert outcome.data["viewer_url"] == "/viewer/file/9?chunk=2&page=5"
    assert outcome.resource is None


def test_shown_card_opens_at_the_page() -> None:
    outcome, _ = _outcome(TOOLS_VERSION, {"page": 5, "chunk_range": 0, "show_user_file": True})
    resource = outcome.data["resource"]
    assert resource["page"] == 5 and resource["chunk"] == 2
    assert resource["viewer_url"] == "/viewer/file/9?chunk=2&page=5"
    assert resource["excerpt"] == "Chunk 2 text."
    shown = parse(f"<r>{outcome.content}</r>").find("shown_to_user")
    assert shown is not None
    assert shown.get("page") == "5" and shown.get("url") == "/viewer/file/9?chunk=2&page=5"

    plain, _ = _outcome(TOOLS_VERSION, {"chunk": 2, "show_user_file": True})
    assert plain.data["resource"]["page"] is None
    assert plain.data["resource"]["viewer_url"] == "/viewer/file/9?chunk=2"
    shown = parse(f"<r>{plain.content}</r>").find("shown_to_user")
    assert shown is not None and "page" not in shown.attrib


def test_missing_page_and_file_without_pages() -> None:
    missing, files = _outcome(
        TOOLS_VERSION,
        {"page": 40, "show_user_file": True},
        FilePageLocationSchema(file_id=9, page=40, chunk=None, first_page=1, last_page=12),
    )
    assert missing.status == "ok" and files.reads == []
    root = parse(f"<r>{missing.content}</r>")
    empty = root.find("file/empty")
    assert empty is not None
    assert empty.attrib == {"reason": "page_not_found", "first_page": "1", "last_page": "12"}
    assert root.find("file").get("page") == "40"  # type: ignore[union-attr]
    not_shown = root.find("not_shown_to_user")
    assert not_shown is not None and not_shown.get("reason") == "page_not_found"
    assert missing.data["page_status"] == "page_not_found" and missing.data["chunks"] == []
    assert "resource" not in missing.data

    none, _ = _outcome(
        TOOLS_VERSION,
        {"page": 1},
        FilePageLocationSchema(file_id=9, page=1, chunk=None, first_page=None, last_page=None),
    )
    empty = parse(none.content).find("empty")
    assert empty is not None and empty.attrib == {"reason": "no_pages"}


# --- the database lookup and the full agent turn ---------------------------------------


def _paged_text_file(client: TestClient, owner_engine: Engine) -> tuple[int, int]:
    """A text file whose chunks are stamped 1-3, 4-5, 5, then one page each."""
    paragraphs = [
        f"Paragraph {number} of the harbour ledger records the lighthouse keeper's "
        "entries about tides, lamps, weather, and the ships that passed. " * 6
        for number in range(1, 40)
    ]
    created = create_text(client, "/pages/ledger.md", "\n\n".join(paragraphs))
    file_id = int(created["id"])  # type: ignore[call-overload]
    with owner_engine.begin() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM chunk WHERE source_kind = 'file' AND source_id = :id"),
            {"id": file_id},
        ).scalar_one()
        assert count >= 4
        connection.execute(
            text(
                "UPDATE chunk SET "
                "page_start = CASE chunk_index WHEN 1 THEN 1 WHEN 2 THEN 4 "
                "WHEN 3 THEN 5 ELSE chunk_index + 2 END, "
                "page_end = CASE chunk_index WHEN 1 THEN 3 WHEN 2 THEN 5 "
                "WHEN 3 THEN 5 ELSE chunk_index + 2 END "
                "WHERE source_kind = 'file' AND source_id = :id"
            ),
            {"id": file_id},
        )
    return file_id, int(count)


def _locate(client: TestClient, account: UserClient, file_id: int, page: int) -> Any:
    async def run() -> Any:
        async with client.app.state.db.user_session(account.user_id, account.role) as session:
            repository = ChunkRepository(session, account.user_id)
            return await repository.locate_page("file", file_id, page)

    assert client.portal is not None
    return client.portal.call(run)


def test_page_lookup_in_the_database(
    client: TestClient,
    owner_engine: Engine,
    root_account: UserClient,
    user_client_factory: Any,
) -> None:
    file_id, count = _paged_text_file(client, owner_engine)
    last = count + 2
    for page, chunk in ((1, 1), (3, 1), (4, 2), (5, 2), (6, 4), (last, count)):
        location = _locate(client, root_account, file_id, page)
        assert location.chunk_index == chunk, page
        assert (location.first_page, location.last_page) == (1, last)
    missing = _locate(client, root_account, file_id, last + 1)
    assert missing.chunk_index is None and missing.last_page == last

    plain = int(create_text(client, "/pages/plain.md", "No pages here.")["id"])  # type: ignore[call-overload]
    none = _locate(client, root_account, plain, 1)
    assert (none.chunk_index, none.first_page, none.last_page) == (None, None, None)

    # Row-level security: another account asking with the owner's id sees nothing.
    other = user_client_factory()

    async def cross_account() -> Any:
        async with client.app.state.db.user_session(other.user_id, other.role) as session:
            return await ChunkRepository(session, root_account.user_id).locate_page(
                "file", file_id, 5
            )

    assert client.portal is not None
    leaked = client.portal.call(cross_account)
    assert (leaked.chunk_index, leaked.first_page, leaked.last_page) == (None, None, None)


def test_agent_shows_a_page_end_to_end(client: TestClient, owner_engine: Engine) -> None:
    file_id, _ = _paged_text_file(client, owner_engine)
    arguments = {"file_id": file_id, "page": 5, "chunk_range": 0, "show_user_file": True}
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [tool_call_result("read_file", arguments, call_id="call_page"), text_result("ok")]
    )
    created = client.post(CONVERSATIONS, json={"title": "Page"})
    assert created.status_code == 201, created.text
    response = client.post(
        f"{CONVERSATIONS}/{created.json()['id']}/messages",
        json={"content": "Show me page five."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    result = next(
        entry
        for entry in response.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "read_file"
    )
    resource = result["data"]["resource"]
    assert resource["page"] == 5 and resource["chunk"] == 2
    assert resource["viewer_url"] == f"/viewer/file/{file_id}?chunk=2&page=5"
    assert [chunk["chunk"] for chunk in result["data"]["chunks"]] == [2]
