"""LLM-facing tool facade that renders the same services as compact XML.

The JSON API is the application contract. These endpoints exist because an LLM
tool call benefits from a small, explicit payload with stable tags and no
pagination metadata it does not need.
"""

from collections.abc import Sequence
from html import escape as html_escape

from fastapi import APIRouter, Depends, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse

from app.module.knowledge.dependencies import (
    get_file_service,
    get_memory_service,
    get_search_service,
    get_shared_file_reader,
    get_timeline_service,
)
from app.module.knowledge.exception.domain_error import (
    FileRecordNotFoundError,
    OffsetChunkConflictError,
)
from app.module.knowledge.schema.memory_schema import MemoryCreateSchema, MemorySchema
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.file_share_service import SharedWithMeService
from app.module.knowledge.service.memory_service import MemoryService
from app.module.knowledge.service.search_service import SearchService
from app.module.knowledge.service.timeline_service import TimelineService
from app.shared.text.read_slice import (
    CHUNK_RANGE_REMOVED,
    MEMORY_RANGE_RENAMED,
    MEMORY_WALK_MAX,
    OFFSET_CHUNK_CONFLICT,
    READ_MAX_CHARS,
    ReadCoordinates,
    coordinate_fields,
    read_text,
)

router = APIRouter(prefix="/tools", tags=["tools"])


def _escape(value: str) -> str:
    """Escape XML text without importing the vulnerable SAX parser package."""
    return html_escape(value, quote=False)


def _quoteattr(value: str) -> str:
    """Quote and escape an XML attribute value."""
    return f'"{html_escape(value, quote=True)}"'


def _response(lines: list[str]) -> PlainTextResponse:
    return PlainTextResponse("\n".join(lines))


@router.get("/search_knowledge", operation_id="toolSearchKnowledge")
async def search_knowledge_tool(
    query: str = Query(min_length=1, max_length=200),
    result_number: int = Query(default=2, ge=1, le=20),
    include_history: bool = False,
    search_service: SearchService = Depends(get_search_service),
) -> PlainTextResponse:
    """Return the search_knowledge tool payload as XML."""
    result = await search_service.search(
        query,
        result_number=result_number,
        include_history=include_history,
    )
    lines = [
        (
            f"<search_result query={_quoteattr(result.query)} "
            f'result_number="{result.result_number}" '
            f'text_candidates="{result.stats.text_candidates}" '
            f'vector_candidates="{result.stats.vector_candidates}" '
            f'merged="{result.stats.merged}" '
            f'deduplicated="{result.stats.deduplicated}" '
            f'history_selected="{result.stats.history_selected}">'
        )
    ]
    for file_result in result.file_results:
        shared = file_result.shared
        shared_attrs = (
            f'shared="read-only" share_id="{shared.share_id}" '
            f"owner={_quoteattr(shared.owner.display_name or shared.owner.username)} "
            if shared is not None
            else ""
        )
        lines.append(
            f'<file_result file_id="{file_result.file_id}" {shared_attrs}'
            f"raw_file_path={_quoteattr(file_result.raw_file_path)} "
            f'update_time="{file_result.update_time.isoformat()}" '
            f'chunk="{file_result.chunk}" score="{file_result.score}" '
            f'matched_by="{",".join(file_result.matched_by)}">'
            f"{_escape(file_result.content)}</file_result>"
        )
    for memory_result in result.memory_results:
        lines.append(
            f'<memory_result memory_id="{memory_result.memory_id}" '
            f'chunk="{memory_result.chunk}" '
            f'memory_chars="{memory_result.memory_chars}" '
            f'update_time="{memory_result.update_time.isoformat()}" '
            f'status="{memory_result.status}" score="{memory_result.score}" '
            f'matched_by="{",".join(memory_result.matched_by)}">'
            f"{_escape(memory_result.content)}</memory_result>"
        )
    for summary_result in result.summary_results:
        lines.append(
            f'<memory_summary_result memory_summary_id="{summary_result.memory_summary_id}" '
            f'chunk="{summary_result.chunk}" '
            f'summary_chars="{summary_result.summary_chars}" '
            f'update_time="{summary_result.update_time.isoformat()}" '
            f'period_start="{summary_result.period_start.isoformat()}" '
            f'period_end="{summary_result.period_end.isoformat()}" '
            f'score="{summary_result.score}" '
            f'matched_by="{",".join(summary_result.matched_by)}">'
            f"{_escape(summary_result.content)}</memory_summary_result>"
        )
    for history_result in result.history_results:
        lines.append(
            f'<history_message id="{history_result.entry_id}" '
            f'chunk="{history_result.chunk}" '
            f'score="{history_result.score}" '
            f'matched_by="{",".join(history_result.matched_by)}">'
            f"{_escape(history_result.content)}</history_message>"
        )
    lines.append("</search_result>")
    return _response(lines)


@router.get("/read_file", operation_id="toolReadFile")
async def read_file_tool(
    file_id: int,
    offset: int | None = Query(
        default=None,
        description=(
            "0-based character index into the file's text to start at; continue a "
            "truncated read with offset=next_offset. At most one of offset and chunk."
        ),
    ),
    chunk: int | None = Query(
        default=None, ge=1, description="Start at this chunk's first character (default 1)."
    ),
    show_char_length: int = Query(
        default=READ_MAX_CHARS,
        ge=1,
        description=f"Characters to return, at most {READ_MAX_CHARS} (a larger value is clamped).",
    ),
    chunk_range: str | None = Query(default=None, include_in_schema=False),
    file_service: FileService = Depends(get_file_service),
    shared_reader: SharedWithMeService = Depends(get_shared_file_reader),
) -> PlainTextResponse:
    """Return one contiguous slice of a file's text as XML, as the read_file tool does.

    Like the agent's tool, a file another account shared with the caller
    falls back to the shared-with-me reader: the same slice of its text,
    marked ``shared="read-only"`` with the owner and the share.
    """
    _refuse_retired("chunk_range", chunk_range, CHUNK_RANGE_REMOVED)
    if offset is not None and chunk is not None:
        raise OffsetChunkConflictError(OFFSET_CHUNK_CONFLICT)
    start = None if offset is not None else (chunk or 1)
    shared: dict[str, object] = {}
    try:
        result = await file_service.read_text(
            file_id, offset=offset, chunk=start, length=show_char_length
        )
    except FileRecordNotFoundError:
        text = await shared_reader.read_shared_text(file_id)
        if text is None:
            raise
        result = await text.read_text(file_id, offset=offset, chunk=start, length=show_char_length)
        shared = {
            "shared": "read-only",
            "owner": text.shared.owner.display_name or text.shared.owner.username,
            "share": text.shared.share_name,
        }
    attributes = {
        "file_id": result.file_id,
        "raw_file_path": result.raw_file_path,
        **shared,
        "mode": "offset" if offset is not None else "chunk",
        **_coordinates(result, result.notes),
        "total_chunks": result.total_chunks,
        "chunk_start": result.chunk_start,
        "chunk_end": result.chunk_end,
        "verbatim": "true" if result.verbatim else None,
    }
    lines = [f"<file{_attributes(attributes)}>"]
    for span in result.spans:
        lines.append(
            f'<chunk index="{span.chunk}" offset_start="{span.offset_start}" '
            f'offset_end="{span.offset_end}" />'
        )
    lines.append(f"<text>{_escape(result.text)}</text>")
    lines.append("</file>")
    return _response(lines)


@router.get("/read_timeline", operation_id="toolReadTimeline")
async def read_timeline_tool(
    year: int = Query(ge=1900, le=2200),
    month: int = Query(ge=1, le=12),
    day: int = Query(ge=1, le=31),
    day_range: int = Query(default=1, ge=1, le=366),
    include_history: bool = False,
    timeline_service: TimelineService = Depends(get_timeline_service),
) -> PlainTextResponse:
    """Return a sparse timeline as XML."""
    result = await timeline_service.get_timeline(
        year=year,
        month=month,
        day=day,
        day_range=day_range,
        include_history=include_history,
    )
    range_label = f"{result.range_start.date()} ~ {result.range_end.date()}"
    lines = [
        (
            f"<timeline range={_quoteattr(range_label)} "
            f'sampled="{result.sampled}" total="{result.total}" '
            f'skipped="{result.skipped}" truncated="{str(result.truncated).lower()}">'
        )
    ]
    for item in result.events:
        if item.kind == "memory" and item.memory_id is not None:
            lines.append(
                f'<memory_result memory_id="{item.memory_id}" '
                f'time="{item.time.isoformat()}" anchor="{item.anchor}" '
                f'status="{item.status or "active"}">{_escape(item.content)}</memory_result>'
            )
        elif item.kind == "summary" and item.memory_summary_id is not None:
            lines.append(
                f'<memory_summary_result summary_id="{item.memory_summary_id}" '
                f'time="{item.time.isoformat()}" anchor="{item.anchor}">'
                f"{_escape(item.content)}</memory_summary_result>"
            )
        elif item.kind == "file_update" and item.file_id is not None:
            lines.append(
                f'<file_update file_id="{item.file_id}" '
                f"raw_file_path={_quoteattr(item.raw_file_path or '')} "
                f'time="{item.time.isoformat()}" anchor="{item.anchor}" '
                f'action="{item.action or "updated"}" />'
            )
    for skip in result.skips:
        lines.append(
            f'<skip file_number="{skip.file_number}" '
            f'memory_number="{skip.memory_number}" '
            f'summary_number="{skip.summary_number}" '
            f'from="{skip.from_time.isoformat()}" to="{skip.to_time.isoformat()}" />'
        )
    lines.append("</timeline>")
    return _response(lines)


@router.get("/read_path", operation_id="toolReadPath")
async def read_path_tool(
    path: str = Query(default="/", min_length=1, max_length=1024),
    path_depth: int = Query(default=1, ge=1, le=10),
    fuzzy_search: str | None = Query(default=None, max_length=120),
    file_service: FileService = Depends(get_file_service),
) -> PlainTextResponse:
    """Return a directory listing or fuzzy path matches as XML."""
    result = await file_service.list_path(
        path=path,
        path_depth=path_depth,
        fuzzy_search=fuzzy_search,
    )
    lines = [f"<path_result path={_quoteattr(result.path)}>"]
    for directory in result.directories:
        lines.append(
            f"<dir path={_quoteattr(directory.path)} name={_quoteattr(directory.name)} "
            f'depth="{directory.depth}" />'
        )
    for file in result.files:
        lines.append(
            f'<file file_id="{file.file_id}" '
            f"raw_file_path={_quoteattr(file.raw_file_path)} "
            f'total_chunks="{file.total_chunks}" size_bytes="{file.size_bytes}" '
            f'update_time="{file.update_time.isoformat()}" />'
        )
    lines.append("</path_result>")
    return _response(lines)


@router.post("/save_memory", operation_id="toolSaveMemory")
async def save_memory_tool(
    payload: MemoryCreateSchema,
    memory_service: MemoryService = Depends(get_memory_service),
) -> PlainTextResponse:
    """Create a memory and render the supersession result as XML."""
    result = await memory_service.save_memory(
        content=payload.content,
        supersedes=payload.supersedes,
        occurred_at=payload.occurred_at,
        source=payload.source,
    )
    lines = [
        f'<memory_add memory_id="{result.memory.memory_id}" '
        f'time="{result.memory.update_time.isoformat()}" '
        f'status="{result.memory.status}" />'
    ]
    for memory in result.deprecated:
        lines.append(
            f'<memory id="{memory.memory_id}" status="deprecated" '
            f'superseded_by="{result.memory.memory_id}">'
            f"[deprecated: superseded by {result.memory.memory_id}] "
            f"{_escape(memory.content)}</memory>"
        )
    if result.summary is not None:
        lines.append(
            f'<memory_summary summary_id="{result.summary.memory_summary_id}" '
            f'generator="{result.summary.generator}" '
            f'period_start="{result.summary.period_start.isoformat()}" '
            f'period_end="{result.summary.period_end.isoformat()}">'
            f"{_escape(result.summary.content)}</memory_summary>"
        )
    return _response(lines)


@router.get("/read_memory", operation_id="toolReadMemory")
async def read_memory_tool(
    memory_id: int,
    offset: int = Query(
        default=0,
        description=(
            "0-based character index into this memory's text (not its neighbours'); "
            "continue a truncated read with offset=next_offset."
        ),
    ),
    show_char_length: int = Query(
        default=READ_MAX_CHARS,
        ge=1,
        description=f"Characters of each memory, at most {READ_MAX_CHARS} (clamped).",
    ),
    memory_walk: int = Query(
        default=0,
        ge=-MEMORY_WALK_MAX,
        le=MEMORY_WALK_MAX,
        description="Neighbours in time order: negative earlier, positive newer, 0 none.",
    ),
    trace_history: bool = True,
    memory_range: str | None = Query(default=None, include_in_schema=False),
    memory_service: MemoryService = Depends(get_memory_service),
) -> PlainTextResponse:
    """Render a memory, its neighbours, and its chain as XML, as the read_memory tool does."""
    _refuse_retired("memory_range", memory_range, MEMORY_RANGE_RENAMED)
    result = await memory_service.read_memory(
        memory_id,
        before=max(0, -memory_walk),
        after=max(0, memory_walk),
        trace_history=trace_history,
    )
    target = read_text(result.target.content, offset=offset, length=show_char_length)
    lines: list[str] = [
        _neighbour(memory, "before", show_char_length) for memory in result.neighbors_before
    ]
    attributes = {
        "id": result.target.memory_id,
        "target": "true",
        "mode": "offset",
        "time": result.target.update_time.isoformat(),
        "status": result.target.status,
        "superseded_by": result.target.superseded_by_id,
        **_coordinates(target, target.notes),
    }
    lines.append(f"<memory{_attributes(attributes)}>{_escape(target.text)}</memory>")
    lines.extend(_neighbour(memory, "after", show_char_length) for memory in result.neighbors_after)
    for memory in result.chain:
        if memory.memory_id == result.target.memory_id:
            continue
        relation = (
            "superseded_by" if memory.memory_id == result.target.superseded_by_id else "supersedes"
        )
        read = read_text(memory.content, offset=0, length=show_char_length)
        lines.append(
            f'<memory id="{memory.memory_id}" status="{memory.status}" '
            f'relation="{relation}" time="{memory.update_time.isoformat()}" '
            f'total_chars="{read.total_chars}" truncated="{_bool(read.truncated)}">'
            f"{_escape(read.text)}</memory>"
        )
    return _response(lines)


def _neighbour(memory: MemorySchema, direction: str, length: int) -> str:
    read = read_text(memory.content, offset=0, length=length)
    return (
        f'<memory id="{memory.memory_id}" direction="{direction}" '
        f'time="{memory.update_time.isoformat()}" status="{memory.status}" '
        f'total_chars="{read.total_chars}" truncated="{_bool(read.truncated)}">'
        f"{_escape(read.text)}</memory>"
    )


def _refuse_retired(name: str, value: str | None, repair: str) -> None:
    """Answer a retired argument the way the agent tools do: 400 with what replaces it."""
    if value is None:
        return
    raise RequestValidationError(
        [{"type": "extra_forbidden", "loc": ("query", name), "msg": repair, "input": value}]
    )


def _coordinates(read: ReadCoordinates, notes: Sequence[str]) -> dict[str, object]:
    """The shared coordinate attributes of a read (``coordinate_fields``)."""
    return {
        **coordinate_fields(read),
        "truncated": _bool(read.truncated),
        "note": " ".join(notes) or None,
    }


def _attributes(values: dict[str, object]) -> str:
    """`` name="value"`` pairs, escaped, skipping ``None``."""
    return "".join(
        f" {name}={_quoteattr(str(value))}" for name, value in values.items() if value is not None
    )


def _bool(value: bool) -> str:
    return "true" if value else "false"
