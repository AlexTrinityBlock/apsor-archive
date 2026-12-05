"""Chunk page numbers: extraction spans, chunk mapping, re-index, RLS, agent output."""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from typing import Any, Literal

from docx import Document
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter
from sqlalchemy import Engine, text

from app.infrastructure.database.session import ROLE_USER
from app.module.agent.domain.tool_catalog import (
    TOOLS_VERSION,
    page_numbers_offered,
    tool_definitions,
)
from app.module.agent.service.tool_registry import AgentToolRegistry, page_attributes
from app.module.knowledge.dependencies import (
    build_page_reindexer,
    ingest_runtime_defaults,
    load_ingest_runtime_config,
)
from app.module.knowledge.domain.chunking_domain import reassemble_chunks
from app.module.knowledge.domain.page_span_domain import (
    PAGE_INDEX_VERSION,
    PageRange,
    PageSpan,
    chunk_page_ranges,
    chunk_with_pages,
    spans_from_chunks,
    spans_from_pieces,
    strip_spans,
)
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from app.module.knowledge.repository.ingest_job_repository import IngestJobRepository
from app.module.knowledge.schema.file_schema import (
    ChunkGrepHitSchema,
    ChunkSchema,
    FileChunksSchema,
    FileGrepSchema,
)
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.page_reindex_service import PageReindexService
from tests.conftest import UserClient, rls_connection
from tests.helpers import build_text_pdf

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _page_lines(page: int, count: int = 40) -> list[str]:
    return [
        f"Page {page} line {line} records the harbour lighthouse ledger entry."
        for line in range(1, count + 1)
    ]


def _three_page_pdf() -> bytes:
    return build_text_pdf([_page_lines(1), _page_lines(2), [], _page_lines(4)])


def _docx_with_breaks(*, rendered: bool = False, breaks: bool = True) -> bytes:
    document = Document()
    document.add_paragraph("Chapter one opens on the first page.")
    paragraph = document.add_paragraph("The first page ends here. ")
    run = paragraph.add_run("Still page one.")
    if breaks and not rendered:
        run.add_break(WD_BREAK.PAGE)
    paragraph.add_run("Now the second page begins.")
    second = document.add_paragraph("A second-page paragraph.")
    if breaks and not rendered:
        document.add_page_break()
    third = document.add_paragraph("The third page closes the story.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Ledger"
    table.cell(0, 1).text = "Closed"
    if rendered:
        # Word's last layout: the break markers sit at the start of the page.
        for target in (second, third):
            target.runs[0]._r.insert(0, OxmlElement("w:lastRenderedPageBreak"))
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _deck() -> bytes:
    presentation = Presentation()
    for number in range(1, 4):
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = f"Slide title {number}"
        box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(3))
        frame = box.text_frame
        frame.text = f"Slide {number} first bullet about the workshop budget."
        for line in range(1, 25):
            frame.add_paragraph().text = (
                f"Slide {number} bullet {line} explains the bearing replacement plan."
            )
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Extraction spans
# ---------------------------------------------------------------------------


def test_pdf_spans_name_real_pages_and_keep_the_text() -> None:
    pdf = _three_page_pdf()
    text_value, spans = FileService._pdf_paged_text(pdf)
    assert text_value == FileService._pdf_text(pdf)
    assert [span.first for span in spans] == [1, 2, 4]
    for span in spans:
        assert f"Page {span.first} line 1 " in text_value[span.start : span.end]
        assert span.first == span.last


def test_pptx_spans_cover_each_slide_with_content() -> None:
    deck = _deck()
    text_value, spans = FileService._pptx_paged_text(deck)
    assert text_value == FileService._pptx_text(deck)
    assert [span.first for span in spans] == [1, 2, 3]
    assert text_value[spans[1].start :].startswith("[Slide 2]")
    drafts = chunk_with_pages(text_value, spans, size=400, overlap=40, unit="chars")
    mid_slide = [
        draft
        for draft in drafts
        if not draft.content.startswith("[Slide") and "Slide 2 bullet 10 " in draft.content
    ]
    assert mid_slide and all(draft.page_start == 2 for draft in mid_slide)


def test_docx_explicit_and_rendered_breaks_and_no_breaks() -> None:
    explicit = _docx_with_breaks()
    text_value, spans = FileService._docx_paged_text(explicit)
    assert text_value == FileService._docx_text(explicit)

    def page_of(fragment: str, found: list[PageSpan]) -> set[int]:
        offset = text_value.index(fragment)
        return {span.first for span in found if span.start <= offset < span.end}

    assert page_of("Chapter one", spans) == {1}
    assert page_of("Still page one", spans) == {1}
    assert page_of("Now the second page", spans) == {2}
    assert page_of("A second-page paragraph", spans) == {2}
    assert page_of("The third page", spans) == {3}
    assert page_of("Ledger | Closed", spans) == {3}

    rendered = _docx_with_breaks(rendered=True)
    rendered_text, rendered_spans = FileService._docx_paged_text(rendered)
    text_value = rendered_text
    assert page_of("Now the second page", rendered_spans) == {1}
    assert page_of("A second-page paragraph", rendered_spans) == {2}
    assert page_of("The third page", rendered_spans) == {3}

    plain_text, plain_spans = FileService._docx_paged_text(_docx_with_breaks(breaks=False))
    assert plain_text and plain_spans == []


# ---------------------------------------------------------------------------
# Chunk-to-page mapping
# ---------------------------------------------------------------------------


def test_chunk_mapping_records_ranges_across_page_breaks() -> None:
    pdf = _three_page_pdf()
    text_value, spans = FileService._pdf_paged_text(pdf)
    drafts = chunk_with_pages(text_value, spans, size=600, overlap=80, unit="chars")
    plain = chunk_with_pages(text_value, (), size=600, overlap=80, unit="chars")
    # Pages never change chunk boundaries or content.
    assert [draft.content for draft in drafts] == [draft.content for draft in plain]
    assert all(draft.page_start is None for draft in plain)
    assert drafts[0].page_start == drafts[0].page_end == 1
    assert drafts[-1].page_start == drafts[-1].page_end == 4
    spanning = [draft for draft in drafts if draft.page_start != draft.page_end]
    assert spanning, "a chunk straddling a page break records a range"
    for draft in spanning:
        assert "Page 1 line 40" in draft.content or "Page 2 line 40" in draft.content
        assert draft.page_start is not None and draft.page_end is not None
        assert draft.page_start < draft.page_end
    # Pages never decrease along the document.
    starts = [draft.page_start for draft in drafts if draft.page_start is not None]
    assert starts == sorted(starts)


def test_token_chunks_and_unlocatable_content() -> None:
    text_value = "Alpha one. " * 30 + "\n\n" + "Beta two. " * 30
    spans = [PageSpan(0, 330, 1, 1), PageSpan(332, len(text_value), 2, 2)]
    drafts = chunk_with_pages(text_value, spans, size=40, overlap=8, unit="tokens")
    assert {draft.page_start for draft in drafts} == {1, 2}
    ranges = chunk_page_ranges(text_value, spans, ["Alpha one.", "never present", "Beta two."])
    assert ranges == [PageRange(1, 1), None, PageRange(2, 2)]


def test_spans_survive_a_rechunk_from_stored_chunks() -> None:
    pdf = _three_page_pdf()
    text_value, spans = FileService._pdf_paged_text(pdf)
    old = chunk_with_pages(text_value, spans, size=500, overlap=60, unit="chars")
    merged = reassemble_chunks([draft.content for draft in old], unit="chars", overlap=60)
    carried = spans_from_chunks(
        merged, [(draft.content, draft.page_start, draft.page_end) for draft in old]
    )
    rebuilt = chunk_with_pages(merged, carried, size=900, overlap=100, unit="chars")
    assert all(draft.page_start is not None for draft in rebuilt)
    assert rebuilt[0].page_start == 1 and rebuilt[-1].page_end == 4


def test_vision_pieces_and_strip_helpers() -> None:
    composed = "## Visible text\nfirst page words\n\nsecond page words\n\n## Tables\n| a |"
    spans = spans_from_pieces(
        composed,
        [("first page words", 1), ("second page words", 2), ("| a |", 2), ("missing", 3)],
    )
    assert [(span.first, composed[span.start : span.end]) for span in spans] == [
        (1, "first page words"),
        (2, "second page words"),
        (2, "| a |"),
    ]
    stripped, moved = strip_spans("  \nabc def", [PageSpan(3, 6, 1, 1), PageSpan(7, 10, 2, 2)])
    assert stripped == "abc def"
    assert [(span.start, span.end) for span in moved] == [(0, 3), (4, 7)]


# ---------------------------------------------------------------------------
# Ingestion and the citation API
# ---------------------------------------------------------------------------


def _upload(client: TestClient, path: str, data: bytes, mime: str) -> dict[str, Any]:
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, mime)},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _chunks(client: TestClient, file_id: int) -> list[dict[str, Any]]:
    response = client.get(f"/api/v1/files/{file_id}/chunks/1", params={"chunk_range": 25})
    assert response.status_code == 200, response.text
    return list(response.json()["chunks"])


def test_ingested_pdf_chunks_carry_pages_through_the_api(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    uploaded = _upload(client, "/pages/ledger.pdf", _three_page_pdf(), PDF_MIME)
    chunks = _chunks(client, int(uploaded["id"]))
    assert chunks[0]["page_start"] == 1
    assert chunks[-1]["page_end"] == 4
    assert all(chunk["page_start"] is not None for chunk in chunks)
    with owner_engine.connect() as connection:
        stamp = connection.execute(
            text("SELECT page_index_version FROM file WHERE id = :id"),
            {"id": uploaded["id"]},
        ).scalar_one()
    assert stamp == PAGE_INDEX_VERSION

    found = client.get("/api/v1/search", params={"query": "Page 4 line 20", "result_number": 3})
    assert found.status_code == 200, found.text
    file_hits = found.json()["file_results"]
    assert file_hits and file_hits[0]["page_start"] is not None

    text_file = client.post(
        "/api/v1/files/text",
        json={"path": "/pages/notes.md", "content": "# Notes\n\nNo pages here at all."},
    )
    assert text_file.status_code == 201, text_file.text
    assert _chunks(client, int(text_file.json()["id"]))[0]["page_start"] is None


def test_the_citation_api_never_reads_another_account(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    uploaded = _upload(client, "/pages/private.pdf", _three_page_pdf(), PDF_MIME)
    other = user_client_factory()
    response = other.client.get(f"/api/v1/files/{uploaded['id']}/chunks/1")
    assert response.status_code == 404
    assert response.json()["error"] == "file_not_found"


class _PagedVision:
    """A scanned-PDF fake: each rendered page reads as its own text."""

    configured = True
    model_name = "fake-vision"

    def __init__(self) -> None:
        self.calls = 0

    async def extract(
        self,
        data: bytes,
        mime_type: str,
        *,
        system_prompt: str,
        mode: Literal["image", "document"] = "image",
    ) -> VisionDocument:
        self.calls += 1
        body = " ".join(
            f"Scanned page {self.calls} sentence {line} about the old mill."
            for line in range(1, 30)
        )
        return VisionDocument(
            text=body,
            caption="A scanned page",
            ocr_text=body,
            title="Scan",
            summary="A scanned page.",
            document_type="scanned_pdf",
            tags=["scan"],
            language="en",
            description=f"Layout note for page {self.calls}.",
            tables=[],
        )


def _blank_pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _page in range(pages):
        writer.add_blank_page(width=612, height=792)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_scanned_pdf_vision_chunks_carry_their_rendered_page(client: TestClient) -> None:
    client.app.state.vision_extractor = _PagedVision()
    uploaded = _upload(client, "/pages/scan.pdf", _blank_pdf(2), PDF_MIME)
    assert uploaded["extraction_method"] == "vision"
    chunks = _chunks(client, int(uploaded["id"]))
    by_page = {
        chunk["page_start"] for chunk in chunks if "Scanned page 2 sentence 20" in chunk["content"]
    }
    assert by_page == {2}
    assert any(chunk["page_start"] == 1 for chunk in chunks if "Scanned page 1" in chunk["content"])


# ---------------------------------------------------------------------------
# Page re-index (re-ingest of legacy page-based files)
# ---------------------------------------------------------------------------


def _make_legacy(engine: Engine) -> None:
    """Turn every file into one ingested before page numbers existed."""
    with engine.begin() as connection:
        connection.execute(text("UPDATE file SET page_index_version = NULL"))
        connection.execute(text("UPDATE chunk SET page_start = NULL, page_end = NULL"))


def _wire_worker(client: TestClient) -> Any:
    worker = client.app.state.ingest_worker
    defaults = ingest_runtime_defaults(client.app.state.settings)
    worker.config_provider = lambda: load_ingest_runtime_config(
        client.app.state.db.session_factory,
        defaults,
    )
    return worker


def _page_jobs(engine: Engine) -> list[tuple[int, int, int, str]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT id, user_id, source_file_id, status FROM file_ingest_job "
                "WHERE reingest_mode = 'pages' ORDER BY id"
            )
        ).all()
    return [(int(row[0]), int(row[1]), int(row[2]), str(row[3])) for row in rows]


def test_reindex_pages_enqueues_once_and_reingested_chunks_get_pages(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    pdf = _upload(client, "/legacy/ledger.pdf", _three_page_pdf(), PDF_MIME)
    deck = _upload(client, "/legacy/deck.pptx", _deck(), PPTX_MIME)
    doc = _upload(client, "/legacy/story.docx", _docx_with_breaks(), DOCX_MIME)
    notes = client.post(
        "/api/v1/files/text",
        json={"path": "/legacy/notes.txt", "content": "Plain notes without pages."},
    )
    assert notes.status_code == 201, notes.text
    _make_legacy(owner_engine)

    runner = build_page_reindexer(client.app.state.db)
    assert client.portal is not None
    assert client.portal.call(runner.count_files) == 3
    summary = client.portal.call(runner.run)
    assert summary.jobs_enqueued == 3
    jobs = _page_jobs(owner_engine)
    assert sorted(job[2] for job in jobs) == sorted(int(item["id"]) for item in (pdf, deck, doc))
    # Idempotent while queued: nothing new on a second run.
    assert client.portal.call(runner.run).jobs_enqueued == 0
    assert len(_page_jobs(owner_engine)) == 3

    # Search keeps working: the old versions stay current until each publishes.
    assert client.get(f"/api/v1/files/{pdf['id']}").json()["is_current"] is True

    worker = _wire_worker(client)
    for job_id, _owner, _source, _status in jobs:
        assert client.portal.call(worker.process_job, job_id) is not None
    states = {job[0]: job[3] for job in _page_jobs(owner_engine)}
    assert set(states.values()) == {"ready"}, states

    for source in (pdf, deck, doc):
        old = client.get(f"/api/v1/files/{source['id']}").json()
        assert old["is_current"] is False
        listing = client.get("/api/v1/files/ingest-jobs", params={"limit": 20}).json()["jobs"]
        new_id = next(
            int(job["file_id"]) for job in listing if job["source_file_id"] == int(source["id"])
        )
        new_chunks = _chunks(client, new_id)
        assert all(chunk["page_start"] is not None for chunk in new_chunks), source["file_name"]
    # The re-ingested versions are stamped, so a later run finds nothing.
    assert client.portal.call(runner.count_files) == 0
    assert client.portal.call(runner.run).jobs_enqueued == 0


def test_reindex_pages_is_owner_scoped(
    client: TestClient,
    owner_engine: Engine,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    other = user_client_factory()
    _upload(client, "/root/a.pdf", _three_page_pdf(), PDF_MIME)
    theirs = _upload(other.client, "/theirs/b.pdf", _three_page_pdf(), PDF_MIME)
    _make_legacy(owner_engine)

    # Under the root's RLS context only the root's candidate is visible, even
    # though the query itself names no other owner.
    async def root_candidates() -> list[int]:
        database = client.app.state.db
        async with database.user_session(root_account.user_id, "root") as session:
            service = PageReindexService(
                user_id=root_account.user_id,
                repository=IngestJobRepository(session, root_account.user_id),
            )
            return await service.candidate_ids(after_file_id=0, limit=50)

    assert client.portal is not None
    root_ids = client.portal.call(root_candidates)
    assert int(theirs["id"]) not in root_ids and len(root_ids) == 1

    runner = build_page_reindexer(client.app.state.db, user_id=other.user_id)
    assert client.portal.call(runner.run).jobs_enqueued == 1
    jobs = _page_jobs(owner_engine)
    assert [(job[1], job[2]) for job in jobs] == [(other.user_id, int(theirs["id"]))]
    # The job row is invisible to every other account through RLS.
    with rls_connection(owner_engine, user_id=root_account.user_id, role="root") as connection:
        visible = connection.execute(
            text("SELECT count(*) FROM file_ingest_job WHERE reingest_mode = 'pages'")
        ).scalar_one()
    assert visible == 0
    with rls_connection(owner_engine, user_id=other.user_id, role=ROLE_USER) as connection:
        visible = connection.execute(
            text("SELECT count(*) FROM file_ingest_job WHERE reingest_mode = 'pages'")
        ).scalar_one()
    assert visible == 1


# ---------------------------------------------------------------------------
# Agent tool output
# ---------------------------------------------------------------------------


def _agent_outcome(tools_version: str | None, arguments: dict[str, Any]) -> Any:
    class _Files:
        async def read_chunks(self, file_id: int, *, chunk: int, chunk_range: int) -> Any:
            return FileChunksSchema(
                file_id=file_id,
                raw_file_path="/papers/report.pdf",
                file_name="report.pdf",
                update_time=datetime(2026, 1, 1, tzinfo=UTC),
                total_chunks=2,
                chunk_start=1,
                chunk_end=2,
                chunks=[
                    ChunkSchema(
                        chunk=1,
                        content="Opening findings.",
                        char_count=17,
                        token_count=3,
                        is_current=True,
                        page_start=12,
                        page_end=12,
                    ),
                    ChunkSchema(
                        chunk=2,
                        content="Closing remarks.",
                        char_count=16,
                        token_count=3,
                        is_current=True,
                        page_start=12,
                        page_end=13,
                    ),
                ],
            )

        async def grep_chunks(self, file_id: int, *, query: str, limit: int) -> Any:
            return FileGrepSchema(
                file_id=file_id,
                raw_file_path="/papers/report.pdf",
                file_name="report.pdf",
                total_chunks=2,
                query=query,
                terms=[query],
                matches=[
                    ChunkGrepHitSchema(
                        chunk=2,
                        snippet="Closing remarks.",
                        match_count=1,
                        terms=[query],
                        page_start=13,
                        page_end=13,
                    )
                ],
                has_more=False,
            )

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(file_service=_Files())

    return asyncio.run(
        AgentToolRegistry(scope).execute(
            "read_file",
            {"file_id": 9, **arguments},
            call_id="call-1",
            max_chars=8000,
            tools_version=tools_version,
        )
    )


def test_read_file_pages_only_from_the_new_tools_version() -> None:
    assert TOOLS_VERSION == "archive-tools-v36"
    assert page_numbers_offered(TOOLS_VERSION) and page_numbers_offered(None)
    assert not page_numbers_offered("archive-tools-v29")

    frozen = _agent_outcome("archive-tools-v29", {"chunk": 1, "chunk_range": 1})
    current = _agent_outcome(TOOLS_VERSION, {"chunk": 1, "chunk_range": 1})
    assert "page=" not in frozen.content and "pages=" not in frozen.content
    assert '<chunk index="1" range="chunk 1/2" chars="17" tokens="3">' in frozen.content
    assert 'page="12"' in current.content and 'pages="12-13"' in current.content
    # Only the attributes differ: removing them gives the frozen bytes back.
    assert current.content.replace(' page="12"', "").replace(' pages="12-13"', "") == frozen.content
    # UI data carries the pages either way; it never reaches the model.
    assert [item["page_start"] for item in frozen.data["chunks"]] == [12, 12]

    frozen_grep = _agent_outcome("archive-tools-v29", {"grep": "Closing"})
    current_grep = _agent_outcome(TOOLS_VERSION, {"grep": "Closing"})
    assert "page=" not in frozen_grep.content
    assert current_grep.content.replace(' page="13"', "") == frozen_grep.content


def test_page_attribute_shape_and_descriptions() -> None:
    assert page_attributes(None, None) == {}
    assert page_attributes(3, 3) == {"page": 3}
    assert page_attributes(3, 4) == {"pages": "3-4"}
    definitions = {
        item["function"]["name"]: item["function"]["description"] for item in tool_definitions()
    }
    for name in ("search_knowledge", "read_file"):
        assert 'page="N"' in definitions[name]
        assert "[file:id#chunk]" in definitions[name]


def _search_outcome(tools_version: str) -> Any:
    from app.module.knowledge.schema.search_schema import FileSearchResultSchema

    hit = FileSearchResultSchema(
        file_id=5,
        raw_file_path="/papers/report.pdf",
        file_name="report.pdf",
        update_time=datetime(2026, 1, 1, tzinfo=UTC),
        chunk=3,
        chunk_id=30,
        content="The harbour ledger closes.",
        is_current=True,
        score=0.5,
        matched_by=["text"],
        page_start=7,
        page_end=8,
    )

    class _Search:
        async def search(self, query: str, **_kwargs: Any) -> Any:
            return SimpleNamespace(
                query=query,
                result_number=8,
                file_results=[hit],
                memory_results=[],
                summary_results=[],
                history_results=[],
            )

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(search_service=_Search(), file_search_top_k=None)

    return asyncio.run(
        AgentToolRegistry(scope).execute(
            "search_knowledge",
            {"query": "ledger"},
            call_id="call-1",
            max_chars=8000,
            tools_version=tools_version,
        )
    )


def test_search_knowledge_source_pages_are_gated() -> None:
    frozen = _search_outcome("archive-tools-v29")
    current = _search_outcome(TOOLS_VERSION)
    assert frozen.status == current.status == "ok"
    assert "pages=" not in frozen.content
    assert 'pages="7-8"' in current.content
    assert current.content.replace(' pages="7-8"', "") == frozen.content
    assert frozen.data["file_results"][0]["page_start"] == 7
