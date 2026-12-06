"""read_file chunk ranges, verbatim text, and reserved text-job file ids.

Every read_file chunk window, page window, and grep hit states its chunk number
out of the file's total and its character range. For a plain-text file the
range indexes the decoded stored original and the text shown is exactly that
slice (``verbatim``), so it can be copied into ``text_edit`` as ``old_str``.
An id always reads its own version; the id a text job reserves (``text_edit``
returns it at once) reads the job's text chunked on the fly with the profile
the job recorded, so its numbering is the one indexing later stores. The job
lease is fenced so a retry or a stale worker never deletes or republishes a
version another run owns. Files indexed before ranges were recorded read their
stored chunks until the background backfill records the ranges.
"""

import asyncio
import html
import random
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.database.session import maintenance_session, user_session
from app.module.agent.domain.tool_catalog import tool_definitions
from app.module.agent.domain.xml_domain import cdata_text
from app.module.agent.service.tool_registry import AgentToolRegistry, chunk_position
from app.module.knowledge.dependencies import (
    build_chunk_range_backfill,
    build_file_service,
    build_text_edit_service,
)
from app.module.knowledge.domain.chunk_range_domain import (
    derive_char_ranges,
    grep_drafts,
    verbatim_snippet,
)
from app.module.knowledge.domain.chunking_domain import (
    CHARS,
    TOKENS,
    ChunkMeasure,
    _split_long_unit,
    chunk_char_spans,
    chunk_text,
    locate_chunks,
)
from app.module.knowledge.exception.domain_error import (
    FileRecordNotFoundError,
    TextEditNoMatchError,
)
from app.module.knowledge.repository.ingest_job_repository import IngestJobRepository
from app.module.knowledge.schema.file_schema import (
    ChunkGrepHitSchema,
    ChunkSchema,
    FileChunksSchema,
    FileGrepSchema,
    FilePageLocationSchema,
    FileSchema,
)
from app.module.knowledge.service.chunk_range_backfill import ChunkRangeBackfill
from tests.conftest import UserClient
from tests.helpers import create_text


def _compact(value: str) -> str:
    return "".join(value.split())


def _sentences(count: int, word: str = "ledger") -> str:
    return " ".join(
        f"Sentence {number} of the {word} notes the tide, the lamp, and the weather."
        for number in range(1, count + 1)
    )


# --- the pure ranges --------------------------------------------------------------------


def test_every_chunk_knows_its_range_in_the_original_text() -> None:
    source = "  \x00" + _sentences(120) + "\r\n\r\nA second paragraph.\r\nWith a CRLF line.\rEnd.  "
    for unit, size, overlap in (("chars", 600, 80), ("chars", 400, 0), ("tokens", 120, 20)):
        drafts = chunk_text(source, size=size, overlap=overlap, unit=unit)  # type: ignore[arg-type]
        assert len(drafts) > 3
        for draft in drafts:
            assert draft.char_start is not None and draft.char_end is not None
            covered = source[draft.char_start : draft.char_end].replace("\x00", "")
            assert _compact(covered) == _compact(draft.content)
        starts = [draft.char_start for draft in drafts]
        # Offsets index the text as given: the leading spaces and NUL count.
        assert starts == sorted(set(starts)) and starts[0] == 3
        assert drafts[-1].char_end == len(source.rstrip())
        assert source[drafts[-1].char_end - 4 : drafts[-1].char_end] == "End."


def test_repetitive_text_is_placed_exactly() -> None:
    source = ("abab " * 400 + "\n") * 3
    drafts = chunk_text(source, size=300, overlap=60, unit="chars")
    stride = [(draft.char_start, draft.char_end) for draft in drafts]
    for draft in drafts:
        assert _compact(source[draft.char_start : draft.char_end]) == _compact(draft.content)
    # Every chunk starts later than the one before: no two land on one place.
    assert [start for start, _end in stride] == sorted({start for start, _end in stride})


def test_a_single_300kb_line_is_chunked_by_size() -> None:
    line = "".join(f'<path d="M{i} {i * 3}L{i + 7} {i * 2}"/>' for i in range(12_000))[:300_000]
    assert "\n" not in line and len(line) == 300_000
    drafts = chunk_text(line, size=2_000, overlap=200, unit="chars")
    assert len(drafts) > 140
    assert all(len(draft.content) <= 2_000 for draft in drafts)
    assert (drafts[0].char_start, drafts[0].char_end) == (0, 2_000)
    assert drafts[1].char_start == 1_800  # the 200-character overlap
    assert drafts[-1].char_end == 300_000
    for draft in drafts:
        assert _compact(line[draft.char_start : draft.char_end]) == _compact(draft.content)


def test_ranges_derived_from_stored_chunks_are_deterministic() -> None:
    drafts = chunk_text(_sentences(80), size=500, overlap=60, unit="chars")
    contents = [(draft.index, draft.content) for draft in drafts]
    expected = {draft.index: (draft.char_start, draft.char_end) for draft in drafts}
    ranges = derive_char_ranges(contents, "chars:500:60:v1")
    # Sentences are joined by single spaces, which the chunks keep as single
    # line breaks, so the rebuilt text has the original coordinates.
    assert ranges == expected
    assert derive_char_ranges(contents, "chars:500:60:v1") == ranges
    # Without a recognised profile the overlap is found by matching.
    assert derive_char_ranges(contents, None) == ranges
    assert derive_char_ranges([], None) == {}
    assert chunk_char_spans("", ["missing"]) == [None]
    # Placed in a raw original, the ranges index that original.
    raw = "\r\n  " + _sentences(80).replace(". ", ".\r\n")
    raw_drafts = chunk_text(raw, size=500, overlap=60, unit="chars")
    located = derive_char_ranges(
        [(draft.index, draft.content) for draft in raw_drafts],
        "chars:500:60:v1",
        original=raw,
    )
    assert located == {draft.index: (draft.char_start, draft.char_end) for draft in raw_drafts}
    assert locate_chunks(raw, ["not in it at all"]) == [None]


def test_verbatim_snippet_is_an_exact_window() -> None:
    original = "head  <b>x</b> &  " + "y" * 300 + "  The PLUM   tree & <i>more</i>" + "z" * 300
    start = original.index("The PLUM") - 40
    snippet, first, last = verbatim_snippet(original, start, len(original), ["plum"], 60)
    assert snippet == original[first:last] and last - first == 60
    assert "PLUM   tree" in snippet
    # CDATA keeps it unescaped; a literal ]]> is split across two sections.
    assert cdata_text("a<b>&c") == "<![CDATA[a<b>&c]]>"
    assert cdata_text("x]]>y") == "<![CDATA[x]]]]><![CDATA[>y]]>"


def test_grep_on_drafts_is_literal_and_case_insensitive() -> None:
    drafts = chunk_text(_sentences(40) + " The PLUM tree.", size=400, overlap=40, unit="chars")
    found = grep_drafts(drafts, ["plum tree"])
    assert [draft.index for draft in found] == [drafts[-1].index]
    assert grep_drafts(drafts, ["pl.m"]) == []


def test_chunk_position_shape() -> None:
    assert chunk_position(3, 12, 4_000, 6_000, 23_456) == (
        "chunk 3/12 · chars 4,001–6,000 of 23,456"
    )
    assert chunk_position(1, 1, 0, 17, None) == "chunk 1/1 · chars 1–17"
    assert chunk_position(2, 5, None, None, 900) == "chunk 2/5"


def test_read_file_description_mentions_ranges_and_latest_text() -> None:
    description = next(
        item["function"]["description"]
        for item in tool_definitions()
        if item["function"]["name"] == "read_file"
    )
    assert "chunk 3/12 · chars 4,001–6,000 of 23,456" in description
    assert 'verbatim="true"' in description and "CDATA" in description
    assert "text_edit" in description and "its own version" in description
    assert 'indexed="false"' in description


# --- the rendered tool result (window, page, grep) --------------------------------------


def _file_schema() -> FileSchema:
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
        total_chunks=12,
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
    """Twelve chunks of 2,000 characters each; the file's text is 23,456 long."""

    def __init__(self, *, indexed: bool = True) -> None:
        self.indexed = indexed

    def _chunk(self, number: int) -> ChunkSchema:
        return ChunkSchema(
            chunk=number,
            content=f"Chunk {number} text.",
            char_count=2_000,
            token_count=4,
            is_current=True,
            page_start=number,
            page_end=number,
            char_start=(number - 1) * 2_000,
            char_end=number * 2_000,
        )

    async def read_chunks(
        self, file_id: int, *, chunk: int, chunk_range: int, from_chunk: bool = False
    ) -> FileChunksSchema:
        start = chunk if from_chunk else max(1, chunk - chunk_range)
        end = min(12, chunk + chunk_range)
        return FileChunksSchema(
            file_id=file_id,
            raw_file_path="/papers/report.pdf",
            file_name="report.pdf",
            update_time=datetime(2026, 1, 1, tzinfo=UTC),
            total_chunks=12,
            chunk_start=start,
            chunk_end=end,
            total_chars=23_456,
            indexed=self.indexed,
            chunks=[self._chunk(number) for number in range(start, end + 1)],
        )

    async def locate_page(self, file_id: int, page: int) -> FilePageLocationSchema:
        return FilePageLocationSchema(
            file_id=file_id, page=page, chunk=page, first_page=1, last_page=12
        )

    async def grep_chunks(self, file_id: int, *, query: str, limit: int) -> FileGrepSchema:
        return FileGrepSchema(
            file_id=file_id,
            raw_file_path="/papers/report.pdf",
            file_name="report.pdf",
            total_chunks=12,
            query=query,
            terms=[query],
            matches=[
                ChunkGrepHitSchema(
                    chunk=3,
                    snippet="the plum tree",
                    match_count=1,
                    terms=[query],
                    char_start=4_000,
                    char_end=6_000,
                )
            ],
            has_more=False,
            total_chars=23_456,
            indexed=self.indexed,
        )

    async def get_file(self, file_id: int) -> FileSchema:
        return _file_schema()


def _run(arguments: dict[str, Any], files: _Files | None = None) -> Any:
    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(file_service=files or _Files())

    return asyncio.run(
        AgentToolRegistry(scope).execute(
            "read_file",
            {"file_id": 9, **arguments},
            call_id="call-1",
            max_chars=8000,
        )
    )


def test_window_page_and_grep_results_state_the_ranges() -> None:
    window = _run({"chunk": 3, "chunk_range": 1})
    assert window.status == "ok", window.content
    assert 'total_chars="23456"' in window.content
    assert 'range="chunk 3/12 · chars 4,001–6,000 of 23,456"' in window.content
    assert 'range="chunk 2/12 · chars 2,001–4,000 of 23,456"' in window.content
    assert "indexed=" not in window.content
    assert window.data["total_chars"] == 23_456
    assert window.data["chunks"][1]["char_start"] == 4_000

    page = _run({"page": 5, "chunk_range": 0})
    assert page.status == "ok", page.content
    assert 'range="chunk 5/12 · chars 8,001–10,000 of 23,456"' in page.content

    grep = _run({"grep": "plum"})
    assert grep.status == "ok", grep.content
    assert '<match chunk="3" range="chunk 3/12 · chars 4,001–6,000 of 23,456"' in grep.content
    assert 'total_chars="23456"' in grep.content
    assert grep.data["matches"][0]["char_end"] == 6_000

    unindexed = _run({"chunk": 1, "chunk_range": 0}, _Files(indexed=False))
    assert 'indexed="false"' in unindexed.content
    assert unindexed.data["indexed"] is False


# --- the real read path ------------------------------------------------------------------


def _chunks(client: TestClient, file_id: int, chunk: int = 1, chunk_range: int = 25) -> Any:
    response = client.get(
        f"/api/v1/files/{file_id}/chunks/{chunk}", params={"chunk_range": chunk_range}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _all_chunks(client: TestClient, file_id: int) -> tuple[Any, list[dict[str, Any]]]:
    first = _chunks(client, file_id, 1, 0)
    rows: list[dict[str, Any]] = []
    chunk = 1
    while chunk <= first["total_chunks"]:
        window = _chunks(client, file_id, chunk, 25)
        rows.extend(item for item in window["chunks"] if item["chunk"] >= chunk)
        chunk = window["chunk_end"] + 1
    return first, rows


def _shape(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(item["chunk"], item["content"], item["char_start"], item["char_end"]) for item in rows]


def _run_worker(client: TestClient) -> None:
    assert client.portal is not None
    client.portal.call(client.app.state.ingest_worker.run_once)


def _current_id(client: TestClient, path: str) -> int:
    folder, name = path.rsplit("/", 1)
    listing = client.get("/api/v1/paths", params={"path": folder or "/", "path_depth": 1})
    assert listing.status_code == 200, listing.text
    files = listing.json()["files"]
    return next(int(item["file_id"]) for item in files if item["file_name"] == name)


def test_indexed_chunks_store_their_ranges(client: TestClient, owner_engine: Engine) -> None:
    created = create_text(client, "/Notes/ranges.md", _sentences(200))
    file_id = int(created["id"])  # type: ignore[call-overload]
    first, rows = _all_chunks(client, file_id)
    assert first["indexed"] is True and len(rows) == first["total_chunks"] > 3
    assert first["total_chars"] == len(_sentences(200))
    for row in rows:
        assert _compact(_sentences(200)[row["char_start"] : row["char_end"]]) == _compact(
            row["content"]
        )
    with owner_engine.begin() as connection:
        stored = connection.execute(
            text(
                "SELECT count(*) FROM chunk WHERE source_kind = 'file' AND source_id = :id "
                "AND char_start IS NOT NULL"
            ),
            {"id": file_id},
        ).scalar_one()
    assert stored == len(rows)


def test_files_indexed_before_ranges_read_unchanged(
    client: TestClient, owner_engine: Engine
) -> None:
    created = create_text(client, "/Notes/legacy.md", _sentences(150, "harbour"))
    file_id = int(created["id"])  # type: ignore[call-overload]
    _first, before = _all_chunks(client, file_id)
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE chunk SET char_start = NULL, char_end = NULL "
                "WHERE source_kind = 'file' AND source_id = :id"
            ),
            {"id": file_id},
        )
    first, after = _all_chunks(client, file_id)
    # Same chunks and numbers; no range is rebuilt on the request path, and
    # the stored chunk text is shown until the backfill records the ranges.
    assert first["indexed"] is True and first["total_chars"] is None
    assert first["verbatim"] is False
    assert [item["chunk"] for item in after] == [item["chunk"] for item in before]
    assert all(item["char_start"] is None for item in after)

    state = client.app.state
    backfill = build_chunk_range_backfill(state, state.db)
    assert client.portal is not None
    assert client.portal.call(backfill.drain) == len(before)
    assert client.portal.call(backfill.drain) == 0  # idempotent
    first, filled = _all_chunks(client, file_id)
    assert _shape(filled) == _shape(before) and first["verbatim"] is True
    plain = client.get(
        "/api/v1/tools/read_file", params={"file_id": file_id, "chunk": 2, "chunk_range": 0}
    )
    assert plain.status_code == 200, plain.text
    assert f'char_start="{before[1]["char_start"]}"' in plain.text


def test_a_queued_text_job_is_read_now_with_the_indexers_numbering(
    client: TestClient,
) -> None:
    created = create_text(client, "/Notes/plan.md", "The first draft of the plan.")
    old_id = int(created["id"])  # type: ignore[call-overload]
    new_text = _sentences(160, "garden") + " The quince hedge goes by the gate."
    queued = client.post(
        "/api/v1/files/text/async", json={"path": "/Notes/plan.md", "content": new_text}
    )
    assert queued.status_code == 202, queued.text
    reserved = int(queued.json()["target_file_id"])
    assert reserved != old_id

    # The current id keeps reading its own text; citations to it stay valid.
    old_first, old_rows = _all_chunks(client, old_id)
    assert old_first["indexed"] is True and "first draft" in old_rows[0]["content"]
    # Before the worker runs, the reserved id reads the queued text.
    live_first, live = _all_chunks(client, reserved)
    assert live_first["indexed"] is False and live_first["total_chunks"] > 3
    assert live_first["verbatim"] is True
    assert live_first["total_chars"] == len(new_text)
    assert "first draft" not in " ".join(item["content"] for item in live)

    _run_worker(client)
    new_id = _current_id(client, "/Notes/plan.md")
    assert new_id == reserved
    indexed_first, indexed = _all_chunks(client, new_id)
    assert indexed_first["indexed"] is True
    assert indexed_first["total_chunks"] == live_first["total_chunks"]
    assert indexed_first["total_chars"] == live_first["total_chars"]
    assert _shape(indexed) == _shape(live)
    # The superseded version reads its own stored text again.
    old_first, old_rows = _all_chunks(client, old_id)
    assert old_first["indexed"] is True and "first draft" in old_rows[0]["content"]


def _agent_read(client: TestClient, account: UserClient, arguments: dict[str, Any]) -> Any:
    """Run read_file through the registry with the account's real file service."""
    state = client.app.state

    @asynccontextmanager
    async def scope() -> Any:
        async with state.db.user_session(account.user_id, account.role) as session:
            files = await build_file_service(state, session, user_id=account.user_id)
            yield SimpleNamespace(file_service=files)

    async def run() -> Any:
        return await AgentToolRegistry(scope).execute(
            "read_file",
            arguments,
            call_id="call-1",
            max_chars=60_000,
        )

    assert client.portal is not None
    return client.portal.call(run)


def test_read_file_right_after_text_edit_sees_the_new_text(
    client: TestClient,
    root_account: UserClient,
) -> None:
    line = "".join(f'<rect x="{i}" y="{i * 2}" width="7" height="9"/>' for i in range(9_000))
    svg = ("<svg>" + line)[:299_970] + '<g id="quince"/></svg>'
    assert "\n" not in svg and 299_990 <= len(svg) <= 300_000
    created = create_text(client, "/Art/shapes.svg", "<svg></svg>")
    old_id = int(created["id"])  # type: ignore[call-overload]

    state = client.app.state
    clock = iter(range(1000))

    async def no_drain(_seconds: float) -> None:
        return None

    writer = build_text_edit_service(
        state, state.db, user_id=root_account.user_id, role=root_account.role
    )
    writer.sleep = no_drain
    writer.clock = lambda: float(next(clock))
    writer.wait_seconds = 1
    assert client.portal is not None
    result = client.portal.call(partial(writer.edit, None, "<svg></svg>", svg, file_id=old_id))
    assert result.status == "indexing" and result.previous_file_id == old_id
    reserved = result.file_id
    assert reserved is not None and reserved != old_id

    window = _agent_read(client, root_account, {"file_id": reserved, "chunk": 1, "chunk_range": 0})
    assert window.status == "ok", window.content
    assert 'indexed="false"' in window.content and 'verbatim="true"' in window.content
    total = window.data["total_chunks"]
    assert total > 100 and window.data["total_chars"] == len(svg)
    assert f'range="chunk 1/{total} · chars 1–' in window.content
    # The SVG is shown as written: unescaped, inside CDATA.
    assert "<![CDATA[<svg><rect x=" in window.content
    old = _agent_read(client, root_account, {"file_id": old_id, "chunk": 1, "chunk_range": 0})
    assert "<rect" not in old.content

    tail = _agent_read(client, root_account, {"file_id": reserved, "grep": 'id="quince"'})
    assert tail.status == "ok", tail.content
    assert tail.data["matches"], tail.content
    hit = tail.data["matches"][0]
    assert hit["chunk"] >= total - 2 and hit["char_end"] is not None
    assert f"of {len(svg):,}" in tail.content

    live_first, live = _all_chunks(client, reserved)
    _run_worker(client)
    new_id = _current_id(client, "/Art/shapes.svg")
    assert new_id == reserved
    indexed_first, indexed = _all_chunks(client, new_id)
    assert indexed_first["indexed"] is True and live_first["indexed"] is False
    assert _shape(indexed) == _shape(live)
    after = _agent_read(client, root_account, {"file_id": new_id, "grep": 'id="quince"'})
    assert after.data["matches"][0]["chunk"] == hit["chunk"]
    assert "indexed=" not in after.content


# --- overlapping neighbours and the active profile ---------------------------------------


def test_overlapping_neighbours_are_stated() -> None:
    assert chunk_position(4, 9, 5_200, 7_000, 9_000, overlap=120) == (
        "chunk 4/9 · chars 5,201–7,000 of 9,000 (overlaps the previous chunk by 120 chars)"
    )

    class _Overlapping(_Files):
        def _chunk(self, number: int) -> ChunkSchema:
            chunk = super()._chunk(number)
            start = max(0, (number - 1) * 2_000 - 150)
            return chunk.model_copy(update={"char_start": start})

    window = _run({"chunk": 3, "chunk_range": 1}, _Overlapping())
    assert window.status == "ok", window.content
    assert "<range_note>Neighbouring chunks overlap" in window.content
    # The first chunk of the window has no previous chunk in it to compare with.
    assert 'range="chunk 2/12 · chars 1,851–4,000 of 23,456"' in window.content
    assert (
        'range="chunk 3/12 · chars 3,851–6,000 of 23,456 '
        '(overlaps the previous chunk by 150 chars)"'
    ) in window.content
    grep = _run({"grep": "plum"}, _Overlapping())
    assert "<range_note>" in grep.content


def test_live_chunks_use_the_active_profile(client: TestClient) -> None:
    content = _sentences(120, "orchard")
    created = create_text(client, "/Notes/profile.md", content)
    file_id = int(created["id"])  # type: ignore[call-overload]
    _first, stored = _all_chunks(client, file_id)
    # A queued job with the same text is chunked now with the indexer's profile.
    queued = client.post(
        "/api/v1/files/text/async",
        json={"path": "/Notes/profile.md", "content": content + " "},
    )
    assert queued.status_code == 202, queued.text
    live_first, live = _all_chunks(client, int(queued.json()["target_file_id"]))
    assert live_first["indexed"] is False
    assert _shape(live) == _shape(stored)
    # Neighbouring ranges overlap (or touch); they never leave a gap.
    for previous, current in pairwise(live):
        assert current["char_start"] <= previous["char_end"]


def test_long_unit_split_matches_the_repeated_cut() -> None:
    """The one-pass split of a long unit equals cutting the remainder again and again."""

    def repeated(value: str, size: int, measure: ChunkMeasure) -> list[str]:
        pieces: list[str] = []
        remaining = value
        while measure.of(remaining) > size:
            head = measure.head(remaining, size)
            pieces.append(head)
            remaining = remaining[len(head) :]
        if remaining:
            pieces.append(remaining)
        return pieces

    generator = random.Random(7)
    alphabet = 'abcdefghij0123 ,.;<>/="中文かな한글 \t'
    for _trial in range(200):
        value = "".join(generator.choice(alphabet) for _ in range(generator.randint(1, 2_000)))
        cases = ((CHARS, generator.randint(1, 300)), (TOKENS, generator.randint(1, 90)))
        for measure, size in cases:
            assert _split_long_unit(value, size, measure) == repeated(value, size, measure)


# --- a brand-new file written with text_edit --------------------------------------------


def _indexing_writer(client: TestClient, account: UserClient) -> Any:
    """The production writer with a wait that never lets the worker run."""
    state = client.app.state
    clock = iter(range(1000))

    async def no_drain(_seconds: float) -> None:
        return None

    writer = build_text_edit_service(state, state.db, user_id=account.user_id, role=account.role)
    writer.sleep = no_drain
    writer.clock = lambda: float(next(clock))
    writer.wait_seconds = 1
    return writer


def test_text_edit_create_returns_an_id_read_file_opens_at_once(
    client: TestClient,
    root_account: UserClient,
) -> None:
    content = _sentences(150, "manuscript") + " The last line names the quince."
    writer = _indexing_writer(client, root_account)
    assert client.portal is not None
    result = client.portal.call(writer.edit, "/Drafts/book.md", "", content)
    assert result.action == "created" and result.status == "indexing"
    assert result.previous_file_id is None and result.file_id is not None
    file_id = result.file_id

    # The tool result names the id while the job is still queued.
    from app.module.agent.service.tool_registry import _text_edit_result

    rendered, data, _resource = _text_edit_result(result)
    assert f'ref="file:{file_id} /Drafts/book.md"' in rendered and data["file_id"] == file_id
    assert "read_file with this file_id" in rendered

    # Before the worker runs, read_file on that id reads the new text.
    window = _agent_read(client, root_account, {"file_id": file_id, "chunk": 1, "chunk_range": 0})
    assert window.status == "ok", window.content
    assert 'indexed="false"' in window.content and "Sentence 1 of the manuscript" in window.content
    total = window.data["total_chunks"]
    assert total > 3 and window.data["total_chars"] == len(content)
    assert f'range="chunk 1/{total} · chars 1–' in window.content
    tail = _agent_read(client, root_account, {"file_id": file_id, "chunk": total, "chunk_range": 0})
    assert "names the quince" in tail.content
    assert f"of {len(content):,}" in tail.content
    grep = _agent_read(client, root_account, {"file_id": file_id, "grep": "quince"})
    assert grep.data["matches"][0]["chunk"] == total
    shown = _agent_read(
        client, root_account, {"file_id": file_id, "chunk": 1, "show_user_file": True}
    )
    assert shown.status == "ok", shown.content
    assert '<not_shown_to_user reason="indexing"/>' in shown.content
    live_first, live = _all_chunks(client, file_id)
    assert live_first["indexed"] is False and live_first["file_id"] == file_id

    # After indexing the same id is the published file, with the same numbering.
    _run_worker(client)
    assert _current_id(client, "/Drafts/book.md") == file_id
    indexed_first, indexed = _all_chunks(client, file_id)
    assert indexed_first["indexed"] is True
    assert indexed_first["total_chunks"] == total
    assert _shape(indexed) == _shape(live)
    after = _agent_read(client, root_account, {"file_id": file_id, "grep": "quince"})
    assert after.data["matches"][0]["chunk"] == total and "indexed=" not in after.content

    # An edit of it reserves the next version's id the same way.
    edited = client.portal.call(
        partial(
            writer.edit,
            None,
            "names the quince.",
            "names the quince and the plum.",
            file_id=file_id,
        )
    )
    assert edited.status == "indexing" and edited.previous_file_id == file_id
    assert edited.file_id is not None and edited.file_id != file_id
    new_tail = _agent_read(
        client, root_account, {"file_id": edited.file_id, "grep": "quince and the plum"}
    )
    assert new_tail.data["matches"], new_tail.content
    _run_worker(client)
    assert _current_id(client, "/Drafts/book.md") == edited.file_id


def test_a_reserved_id_is_private_to_its_account(
    client: TestClient,
    root_account: UserClient,
    user_client_factory: Any,
) -> None:
    writer = _indexing_writer(client, root_account)
    assert client.portal is not None
    result = client.portal.call(writer.edit, "/Private/plan.md", "", "Root's private plan.")
    assert result.file_id is not None
    other = user_client_factory()
    response = other.client.get(f"/api/v1/files/{result.file_id}/chunks/1")
    assert response.status_code == 404
    assert response.json()["error"] == "file_not_found"


# --- verbatim text that text_edit accepts -------------------------------------------------


def _element_text(content: str, name: str) -> list[str]:
    """The text of every ``<name ...>`` element, CDATA joined, entities decoded."""
    bodies = re.findall(rf"<{name}\b[^>]*>(.*?)</{name}>", content, re.DOTALL)
    texts: list[str] = []
    for body in bodies:
        if body.startswith("<![CDATA["):
            texts.append("".join(re.findall(r"<!\[CDATA\[(.*?)\]\]>", body, re.DOTALL)))
        else:
            texts.append(html.unescape(body))
    return texts


def test_text_copied_from_read_file_and_grep_works_as_old_str(
    client: TestClient,
    root_account: UserClient,
) -> None:
    long_line = "".join(
        f"w{number:04d}" + ("   " if number % 7 == 0 else " ") for number in range(1_400)
    )
    content = (
        "# Notes\r\n\r\n"
        "  indented   line with  <b>bold</b> & more ]]> tail\n"
        + long_line
        + "\n"
        + _sentences(60, "quarry")
    )
    created = create_text(client, "/Notes/verbatim.md", content)
    file_id = int(created["id"])  # type: ignore[call-overload]
    window = _agent_read(client, root_account, {"file_id": file_id, "chunk": 1, "chunk_range": 2})
    assert window.status == "ok", window.content
    assert 'verbatim="true"' in window.content
    bodies = _element_text(window.content, "chunk")
    assert len(bodies) == len(window.data["chunks"]) >= 2
    for body, item in zip(bodies, window.data["chunks"], strict=True):
        assert body == content[item["char_start"] : item["char_end"]]
    # The long single line spans chunks; its double spaces survive.
    assert "w0007   w0008" in "".join(bodies)
    # The old cleaned chunk text would not have matched.
    assert "<b>bold</b> & more ]]> tail" in bodies[0]

    writer = _indexing_writer(client, root_account)
    assert client.portal is not None
    second = bodies[1]
    edited = client.portal.call(
        partial(writer.edit, None, second, second + "!", file_id=file_id)
    )
    assert edited.status == "indexing"
    _run_worker(client)

    current = _current_id(client, "/Notes/verbatim.md")
    grep = _agent_read(client, root_account, {"file_id": current, "grep": "<b>bold</b>"})
    assert grep.status == "ok", grep.content
    snippets = _element_text(grep.content, "snippet")
    assert snippets and "<b>bold</b> & more ]]>" in snippets[0]
    hit = grep.data["matches"][0]
    assert hit["snippet_char_start"] is not None
    edited = client.portal.call(
        partial(writer.edit, None, snippets[0], "replaced", file_id=current)
    )
    assert edited.status == "indexing"
    _run_worker(client)

    # The whitespace-collapsed text the index keeps is not the file's text.
    latest = _current_id(client, "/Notes/verbatim.md")
    try:
        client.portal.call(partial(writer.edit, None, "w0007 w0008", "x", file_id=latest))
    except TextEditNoMatchError:
        pass
    else:  # pragma: no cover - the assertion below explains the failure
        raise AssertionError("collapsed whitespace must not match the stored file")


# --- the reserved id and the lease fence ---------------------------------------------------


def _enqueue(client: TestClient, path: str, content: str) -> tuple[int, int]:
    queued = client.post("/api/v1/files/text/async", json={"path": path, "content": content})
    assert queued.status_code == 202, queued.text
    body = queued.json()
    return int(body["id"]), int(body["target_file_id"])


def _job(client: TestClient, job_id: int) -> dict[str, Any]:
    response = client.get(f"/api/v1/files/ingest-jobs/{job_id}")
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def _file_row(owner_engine: Engine, file_id: int) -> Any:
    with owner_engine.begin() as connection:
        return connection.execute(
            text("SELECT is_current, staging_token FROM file WHERE id = :id"), {"id": file_id}
        ).one_or_none()


def _chunk_count(owner_engine: Engine, file_id: int) -> int:
    with owner_engine.begin() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM chunk WHERE source_kind = 'file' AND source_id = :id"),
                {"id": file_id},
            ).scalar_one()
        )


def test_a_lost_lease_cannot_touch_the_run_that_replaced_it(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    content = _sentences(90, "lantern")
    job_id, reserved = _enqueue(client, "/Notes/lease.md", content)
    state = client.app.state
    worker = state.ingest_worker
    assert client.portal is not None

    async def claim_first() -> tuple[str, int, Any]:
        async with maintenance_session(worker.session_factory) as session:
            job = await IngestJobRepository(session).claim(job_id)
            assert job is not None and job.attempt_token is not None
            return job.attempt_token, job.user_id, job

    token_a, user_id, job = client.portal.call(claim_first)

    async def stage_first() -> None:
        # Attempt A stages its version under the reserved id, then stalls.
        async with user_session(worker.session_factory, user_id, "user") as session:
            files = await build_file_service(state, session, user_id=user_id)
            await files._ingest(
                path=job.path,
                original=None,
                size_bytes=job.size_bytes,
                content_hash="0" * 64,
                text=content,
                mime_type=job.mime_type,
                storage_key=job.storage_key,
                storage_backend=job.storage_backend,
                occurred_at=None,
                publish=False,
                file_id=reserved,
                chunk_profile=job.chunk_profile,
                staging_token=token_a,
            )

    client.portal.call(stage_first)
    assert _file_row(owner_engine, reserved) == (False, token_a)

    async def recover() -> None:
        async with maintenance_session(worker.session_factory) as session:
            requeued = await IngestJobRepository(session).requeue_one(
                job_id, stale_before=datetime.now(UTC) + timedelta(hours=1)
            )
            assert requeued is not None and requeued.attempt_token == token_a

    client.portal.call(recover)
    # Attempt B replaces A's never-published row under the same id.
    client.portal.call(worker.process_job, job_id)
    finished = _job(client, job_id)
    assert finished["status"] == "ready" and finished["file_id"] == reserved
    assert _file_row(owner_engine, reserved) == (True, None)
    total = _chunks(client, reserved, 1, 0)["total_chunks"]
    assert _chunk_count(owner_engine, reserved) == total

    async def stale_attempt() -> None:
        async with user_session(worker.session_factory, user_id, "user") as session:
            files = await build_file_service(state, session, user_id=user_id)
            try:
                await files.publish_pending(reserved, staging_token=token_a)
            except FileRecordNotFoundError:
                pass
            else:  # pragma: no cover
                raise AssertionError("a stale attempt published another run's row")
            assert await files.discard_pending(reserved, staging_token=token_a) is False
        late = await worker.update_job(job_id, user_id, attempt_token=token_a, status="failed")
        assert late is None
        await worker._fail(
            job_id,
            user_id,
            RuntimeError("late failure"),
            worker._runtime(),
            reserved,
            attempt_token=token_a,
        )

    client.portal.call(stale_attempt)
    assert _job(client, job_id)["status"] == "ready"
    assert _file_row(owner_engine, reserved) == (True, None)


def test_a_retry_after_publication_never_republishes(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    job_id, reserved = _enqueue(client, "/Notes/retry.md", _sentences(40, "orchard"))
    _run_worker(client)
    assert _job(client, job_id)["status"] == "ready"

    def fail_after_commit() -> None:
        with owner_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE file_ingest_job SET status = 'failed', error_code = 'late', "
                    "file_id = NULL WHERE id = :id"
                ),
                {"id": job_id},
            )

    def versions() -> int:
        with owner_engine.begin() as connection:
            return int(
                connection.execute(
                    text("SELECT count(*) FROM file WHERE raw_file_path = '/Notes/retry.md'")
                ).scalar_one()
            )

    # Published, then marked failed: the retry finds the version and is done.
    fail_after_commit()
    assert client.post(f"/api/v1/files/ingest-jobs/{job_id}/retry").status_code == 202
    _run_worker(client)
    retried = _job(client, job_id)
    assert retried["status"] == "ready" and retried["file_id"] == reserved
    assert versions() == 1 and _current_id(client, "/Notes/retry.md") == reserved

    # A newer version arrives; a user retry of the old job keeps it current.
    newer = create_text(client, "/Notes/retry.md", "A newer version of the notes.")
    fail_after_commit()
    assert client.post(f"/api/v1/files/ingest-jobs/{job_id}/retry").status_code == 202
    _run_worker(client)
    again = _job(client, job_id)
    assert again["status"] == "ready" and again["file_id"] == reserved
    assert _current_id(client, "/Notes/retry.md") == int(newer["id"])  # type: ignore[call-overload]
    assert versions() == 2
    assert _file_row(owner_engine, reserved) == (False, None)  # kept, not deleted
    assert "orchard" in _chunks(client, reserved, 1, 0)["chunks"][0]["content"]


def test_a_failed_writes_reserved_id_says_the_write_failed(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    job_id, reserved = _enqueue(client, "/Notes/failed.md", _sentences(20))
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE file_ingest_job SET status = 'failed', error_code = 'embedding_failed' "
                "WHERE id = :id"
            ),
            {"id": job_id},
        )
    response = client.get(f"/api/v1/files/{reserved}/chunks/1")
    assert response.status_code == 404 and response.json()["error"] == "file_not_found"
    assert "failed" in response.json()["detail"]
    assert "/Notes/failed.md" in response.json()["detail"]
    agent = _agent_read(client, root_account, {"file_id": reserved, "chunk": 1})
    assert agent.status != "ok" and "failed" in agent.content


def test_the_reserved_id_uses_the_profile_recorded_at_enqueue(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    content = _sentences(120, "willow")
    _job_id, reserved = _enqueue(client, "/Notes/snapshot.md", content)
    with owner_engine.begin() as connection:
        recorded = connection.execute(
            text("SELECT chunk_profile FROM file_ingest_job WHERE target_file_id = :id"),
            {"id": reserved},
        ).scalar_one()
        # The global profile changes after the job was enqueued.
        connection.execute(
            text(
                "UPDATE file_index_config SET chunk_unit = 'chars', chunk_size = 300, "
                "chunk_overlap = 30"
            )
        )
    assert recorded is not None and not recorded.startswith("chars:300:")
    live_first, live = _all_chunks(client, reserved)
    assert live_first["indexed"] is False
    _run_worker(client)
    stored_first, stored = _all_chunks(client, reserved)
    assert stored_first["indexed"] is True
    assert stored_first["total_chunks"] == live_first["total_chunks"]
    assert _shape(stored) == _shape(live)
    with owner_engine.begin() as connection:
        profile = connection.execute(
            text("SELECT chunk_profile FROM file WHERE id = :id"), {"id": reserved}
        ).scalar_one()
    assert profile == recorded

    # The per-file chunk ceiling applies to live chunking too.
    _other_job, limited = _enqueue(client, "/Notes/limited.md", content)
    state = client.app.state

    @asynccontextmanager
    async def scope() -> Any:
        async with state.db.user_session(root_account.user_id, root_account.role) as session:
            files = await build_file_service(state, session, user_id=root_account.user_id)
            files.max_chunks = 2
            yield SimpleNamespace(file_service=files)

    async def run() -> Any:
        return await AgentToolRegistry(scope).execute(
            "read_file",
            {"file_id": limited, "chunk": 1},
            call_id="call-1",
            max_chars=60_000,
        )

    assert client.portal is not None
    refused = client.portal.call(run)
    assert refused.status != "ok" and "chunk" in refused.content


# --- the range backfill ---------------------------------------------------------------------


def _clear_ranges(owner_engine: Engine, file_id: int) -> None:
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE chunk SET char_start = NULL, char_end = NULL "
                "WHERE source_kind = 'file' AND source_id = :id"
            ),
            {"id": file_id},
        )


def test_backfill_never_writes_onto_chunks_re_cut_meanwhile(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    created = create_text(client, "/Notes/recut.md", _sentences(90, "furrow"))
    file_id = int(created["id"])  # type: ignore[call-overload]
    _clear_ranges(owner_engine, file_id)
    state = client.app.state

    async def derive_then_race() -> int:
        async with state.db.user_session(root_account.user_id, root_account.role) as session:
            files = await build_file_service(state, session, user_id=root_account.user_id)
            rows = await files.chunk_repository.source_contents("file", file_id)
            ranges = {chunk_id: (index * 10, index * 10 + 5) for chunk_id, index, _ in rows}
        # An index rebuild re-cuts the file: the chunks it swaps in are new rows.
        with owner_engine.begin() as connection:
            parameters = {"id": file_id}
            connection.execute(
                text(
                    "DELETE FROM chunk_ngram WHERE chunk_id IN (SELECT id FROM chunk "
                    "WHERE source_kind = 'file' AND source_id = :id)"
                ),
                parameters,
            )
            connection.execute(
                text(
                    "UPDATE chunk SET id = id + 1000000 "
                    "WHERE source_kind = 'file' AND source_id = :id"
                ),
                parameters,
            )
        async with state.db.user_session(root_account.user_id, root_account.role) as session:
            files = await build_file_service(state, session, user_id=root_account.user_id)
            return await files.chunk_repository.fill_char_ranges("file", file_id, ranges)

    assert client.portal is not None
    assert client.portal.call(derive_then_race) == 0
    with owner_engine.begin() as connection:
        recorded = connection.execute(
            text(
                "SELECT count(*) FROM chunk WHERE source_kind = 'file' AND source_id = :id "
                "AND char_start IS NOT NULL"
            ),
            {"id": file_id},
        ).scalar_one()
    assert recorded == 0


def test_one_failing_file_does_not_stall_the_backfill(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    broken = int(create_text(client, "/Notes/broken.md", _sentences(30))["id"])  # type: ignore[call-overload]
    healthy = int(create_text(client, "/Notes/healthy.md", _sentences(30, "fern"))["id"])  # type: ignore[call-overload]
    _clear_ranges(owner_engine, broken)
    _clear_ranges(owner_engine, healthy)
    state = client.app.state
    real = build_chunk_range_backfill(state, state.db)

    class _Exploding:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        async def backfill_chunk_ranges(self, file_id: int) -> int:
            if file_id == broken:
                raise RuntimeError("unexpected failure")
            return int(await self.inner.backfill_chunk_ranges(file_id))

    async def factory(session: Any, owner_id: int) -> Any:
        return _Exploding(await real.service_factory(session, owner_id))

    backfill = ChunkRangeBackfill(database=state.db, service_factory=factory, batch_size=1)
    assert client.portal is not None
    filled = client.portal.call(backfill.drain)
    assert filled == _chunks(client, healthy, 1, 0)["total_chunks"]
    assert broken in backfill._skipped
    assert client.portal.call(backfill.drain) == 0  # the broken file is skipped, not retried


def test_a_file_in_the_paper_basket_is_filled_and_restores_verbatim(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file_id = int(create_text(client, "/Notes/basket.md", _sentences(30, "willow"))["id"])  # type: ignore[call-overload]
    _first, before = _all_chunks(client, file_id)
    _clear_ranges(owner_engine, file_id)
    deleted = client.post("/api/v1/files/batch-delete", json={"file_ids": [file_id]})
    assert deleted.status_code == 200, deleted.text
    [entry_id] = deleted.json()["trash_entry_ids"]
    state = client.app.state
    backfill = build_chunk_range_backfill(state, state.db)
    assert client.portal is not None
    # Its original is kept in the basket, so the ranges are recorded now.
    assert client.portal.call(backfill.drain) == len(before)
    assert file_id not in backfill._skipped
    with owner_engine.begin() as connection:
        missing = connection.execute(
            text(
                "SELECT count(*) FROM chunk WHERE source_kind = 'file' AND source_id = :id "
                "AND char_start IS NULL"
            ),
            {"id": file_id},
        ).scalar_one()
    assert missing == 0

    restored = client.post(f"/api/v1/trash/entries/{entry_id}/restore")
    assert restored.status_code == 200, restored.text
    first, rows = _all_chunks(client, file_id)
    assert first["verbatim"] is True
    assert _shape(rows) == _shape(before)


def test_a_text_version_without_a_stored_original_is_placed_in_its_chunks(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file_id = int(create_text(client, "/Notes/no-original.md", _sentences(40, "reed"))["id"])  # type: ignore[call-overload]
    _clear_ranges(owner_engine, file_id)
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE file SET storage_key = NULL, storage_backend = NULL WHERE id = :id"),
            {"id": file_id},
        )
    state = client.app.state
    backfill = build_chunk_range_backfill(state, state.db)
    assert client.portal is not None
    filled = client.portal.call(backfill.drain)
    assert filled == _chunks(client, file_id, 1, 0)["total_chunks"]
    assert file_id not in backfill._skipped
    first, rows = _all_chunks(client, file_id)
    # No original to slice: the stored chunk text is shown with its ranges
    # in the rebuilt text, like any non-text file.
    assert first["verbatim"] is False
    assert all(row["char_start"] is not None for row in rows)
