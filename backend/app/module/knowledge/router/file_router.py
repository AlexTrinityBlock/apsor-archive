"""HTTP adapters for files, chunk reads, inline content, and downloads."""

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Header,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse

from app.module.knowledge.dependencies import (
    get_chat_upload_service,
    get_file_service,
    get_ingest_job_service,
    get_trash_service,
    get_upload_file_service,
    get_upload_limit,
)
from app.module.knowledge.domain.thumbnail_domain import thumbnail_version
from app.module.knowledge.exception.domain_error import FileRangeNotSatisfiableError
from app.module.knowledge.schema.file_schema import (
    ChatUploadFolderSchema,
    ChatUploadSchema,
    FileChunksSchema,
    FileCopySchema,
    FileMoveSchema,
    FilePreviewTextSchema,
    FileReingestSchema,
    FileRenameSchema,
    FileSchema,
    FileTextCreateSchema,
    FileTextUpdateSchema,
    IngestJobListSchema,
    IngestJobSchema,
    LibraryDeleteResultSchema,
    LibraryDeleteSchema,
)
from app.module.knowledge.schema.ingest_settings_schema import UploadLimitSchema
from app.module.knowledge.service.chat_upload_service import ChatUploadService
from app.module.knowledge.service.file_service import FileOriginal, FileService
from app.module.knowledge.service.ingest_job_service import IngestJobService
from app.module.knowledge.service.trash_service import TrashService
from app.shared.byte_stream import STREAM_CHUNK_BYTES, ByteStream
from app.shared.spooled_file import bounded_chunks

router = APIRouter(prefix="/files", tags=["files"])

_BYTE_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)


def content_disposition(disposition: str, file_name: str) -> str:
    """Build a header-safe inline or attachment disposition for a file name."""
    encoded = quote(file_name, safe="")
    fallback = "".join(
        character if 0x20 <= ord(character) <= 0x7E and character not in {'"', "\\"} else "_"
        for character in file_name
    )
    return f"{disposition}; filename=\"{fallback or 'file'}\"; filename*=UTF-8''{encoded}"


# Inline originals can contain active markup. Everything except PDF gets a
# sandboxed CSP; PDF is left without `sandbox` so the browser's own PDF viewer
# can still open it, while the in-app viewer fetches bytes through PDF.js.
def _content_security_policy(mime_type: str) -> str:
    normalized = mime_type.split(";", 1)[0].strip().lower()
    if normalized == "application/pdf":
        return "default-src 'none'; frame-ancestors 'self'"
    return "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"


def _http_date(value: datetime) -> str:
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return format_datetime(moment.astimezone(UTC), usegmt=True)


def _cache_headers(original: FileOriginal) -> dict[str, str]:
    return {
        "Content-Disposition": content_disposition("inline", original.file_name),
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
        "Content-Security-Policy": _content_security_policy(original.mime_type),
        "Cache-Control": "private, max-age=0, must-revalidate",
        "ETag": f'W/"{original.content_hash}"',
        "Last-Modified": _http_date(original.updated_at),
    }


def upload_chunks(file: UploadFile, limit: int) -> AsyncIterator[bytes]:
    """Read a spooled upload in bounded chunks, never past ``limit + 1`` bytes.

    Reading one byte past the limit is what lets the consumer tell "exactly at
    the limit" from "too large" without ever buffering the whole body; the
    reported size of an oversized upload is therefore ``limit + 1``, as before.
    """
    return bounded_chunks(file.read, limit, STREAM_CHUNK_BYTES)


def stream_response(
    stream: ByteStream,
    *,
    media_type: str,
    headers: dict[str, str],
    status_code: int = status.HTTP_200_OK,
) -> StreamingResponse:
    """Send an opened storage stream with an exact ``Content-Length``.

    The stream is closed by the response background task as well, so an
    aborted download releases its file handle or object-store body promptly.
    """
    headers["Content-Length"] = str(stream.content_length)
    cleanup = BackgroundTasks()
    cleanup.add_task(stream.aclose)
    return StreamingResponse(
        stream,
        status_code=status_code,
        media_type=media_type,
        headers=headers,
        background=cleanup,
    )


def _etag_matches(if_none_match: str, content_hash: str) -> bool:
    tag = f'"{content_hash}"'
    return any(
        candidate.strip() in {tag, f"W/{tag}", "*"} for candidate in if_none_match.split(",")
    )


def _byte_range(range_header: str, size: int) -> tuple[int, int] | None:
    """Resolve one RFC 7233 byte range; ``None`` means the range was invalid."""
    match = _BYTE_RANGE.fullmatch(range_header.strip())
    if match is None:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if size == 0:
        return None
    if not first:
        suffix = int(last)
        if suffix <= 0:
            return None
        start = max(0, size - suffix)
        return start, size - 1
    start = int(first)
    if start >= size:
        return None
    if not last:
        return start, size - 1
    end = min(int(last), size - 1)
    if end < start:
        return None
    return start, end


@router.post(
    "",
    response_model=FileSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="uploadFile",
    deprecated=True,
)
async def upload_file(
    path: Annotated[str, Form(min_length=1, max_length=1024)],
    file: Annotated[UploadFile, File()],
    occurred_at: Annotated[datetime | None, Form()] = None,
    file_service: FileService = Depends(get_upload_file_service),
) -> FileSchema:
    """Upload one file and extract it inside the API request.

    Deprecated: extraction belongs to the dedicated ingestion worker. Clients
    should use ``POST /files/async`` (``uploadFileAsync``) and follow the job.
    The route stays for existing scripts and tests until it is removed.
    """
    # The body is streamed to a temporary file under the limit, extracted from
    # that file, and streamed into storage; it is never buffered whole.
    return await file_service.ingest_upload(
        path=path,
        chunks=upload_chunks(file, file_service.max_upload_bytes),
        content_type=file.content_type,
        occurred_at=occurred_at,
    )


@router.post(
    "/text",
    response_model=FileSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createTextFile",
)
async def create_text_file(
    payload: FileTextCreateSchema,
    file_service: FileService = Depends(get_file_service),
) -> FileSchema:
    """Create a text file directly; useful for the UI editor and automation."""
    return await file_service.ingest_text(
        path=payload.path,
        content=payload.content,
        occurred_at=payload.occurred_at,
    )


@router.post(
    "/async",
    response_model=IngestJobSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="uploadFileAsync",
)
async def upload_file_async(
    path: Annotated[str, Form(min_length=1, max_length=1024)],
    file: Annotated[UploadFile, File()],
    occurred_at: Annotated[datetime | None, Form()] = None,
    ingest_job_service: IngestJobService = Depends(get_ingest_job_service),
) -> IngestJobSchema:
    """Store one upload and return immediately with a durable job.

    The synchronous ``POST /files`` endpoint remains available for clients that
    need the fully indexed file in the same response.
    """
    # The body is streamed to storage in chunks (multipart on object storage)
    # and never buffered whole; the limit is enforced while streaming.
    return await ingest_job_service.enqueue_upload_stream(
        path=path,
        chunks=upload_chunks(file, ingest_job_service.file_service.max_upload_bytes),
        content_type=file.content_type,
        occurred_at=occurred_at,
    )


@router.post(
    "/text/async",
    response_model=IngestJobSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="createTextFileAsync",
)
async def create_text_file_async(
    payload: FileTextCreateSchema,
    ingest_job_service: IngestJobService = Depends(get_ingest_job_service),
) -> IngestJobSchema:
    """Queue direct text without waiting for chunking and embedding."""
    return await ingest_job_service.enqueue_text(
        path=payload.path,
        content=payload.content,
        occurred_at=payload.occurred_at,
    )


@router.post(
    "/chat-uploads",
    response_model=ChatUploadSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="uploadChatFile",
)
async def upload_chat_file(
    file: Annotated[UploadFile, File()],
    service: ChatUploadService = Depends(get_chat_upload_service),
) -> ChatUploadSchema:
    """Save one chat-composer upload in the chat-upload folder and queue its ingest.

    The same types and size limit as a Library upload apply. The returned
    ``file_id`` is reserved at once, so a message can name the file before the
    worker has indexed it. The folder is the ``chat_upload`` system folder
    (``/Chat uploads``), created on the first upload.
    """
    return await service.upload(
        file_name=file.filename,
        chunks=upload_chunks(file, service.file_service.max_upload_bytes),
        content_type=file.content_type,
    )


@router.get(
    "/upload-limit",
    response_model=UploadLimitSchema,
    operation_id="getUploadLimit",
)
async def get_upload_limit_route(
    max_upload_bytes: int = Depends(get_upload_limit),
) -> UploadLimitSchema:
    """Return the per-file upload limit, for the client's pre-check and copy.

    Root sets it in Settings; every signed-in account uploads under it.
    """
    return UploadLimitSchema(max_upload_bytes=max_upload_bytes)


@router.get(
    "/chat-uploads/folder",
    response_model=ChatUploadFolderSchema,
    operation_id="getChatUploadFolder",
)
async def get_chat_upload_folder(
    service: ChatUploadService = Depends(get_chat_upload_service),
) -> ChatUploadFolderSchema:
    """Return the account's chat-upload folder, or ``null`` before the first upload."""
    return ChatUploadFolderSchema(folder=await service.folder())


@router.get(
    "/ingest-jobs",
    response_model=IngestJobListSchema,
    operation_id="listIngestJobs",
)
async def list_ingest_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ingest_job_service: IngestJobService = Depends(get_ingest_job_service),
) -> IngestJobListSchema:
    """List active and recent ingestion jobs, newest first."""
    return await ingest_job_service.list_jobs(limit=limit, offset=offset)


@router.get(
    "/ingest-jobs/{job_id}",
    response_model=IngestJobSchema,
    operation_id="getIngestJob",
)
async def get_ingest_job(
    job_id: int,
    ingest_job_service: IngestJobService = Depends(get_ingest_job_service),
) -> IngestJobSchema:
    """Return one job's status and chunking/embedding progress."""
    return await ingest_job_service.get_job(job_id)


@router.post(
    "/ingest-jobs/{job_id}/retry",
    response_model=IngestJobSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="retryIngestJob",
)
async def retry_ingest_job(
    job_id: int,
    ingest_job_service: IngestJobService = Depends(get_ingest_job_service),
) -> IngestJobSchema:
    """Return a failed job to the queue when its attempt budget allows."""
    return await ingest_job_service.retry_job(job_id)


@router.post(
    "/{file_id}/move",
    response_model=FileSchema,
    status_code=status.HTTP_200_OK,
    operation_id="moveFile",
)
async def move_file(
    file_id: int,
    payload: FileMoveSchema,
    file_service: FileService = Depends(get_file_service),
) -> FileSchema:
    """Move a current file to another logical path without re-indexing."""
    return await file_service.move_file(file_id, path=payload.path)


@router.post(
    "/{file_id}/copy",
    response_model=FileSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="copyFile",
)
async def copy_file(
    file_id: int,
    payload: FileCopySchema,
    file_service: FileService = Depends(get_file_service),
) -> FileSchema:
    """Copy a current file into a new record and index fresh chunks."""
    return await file_service.copy_file(file_id, path=payload.path)


@router.post(
    "/{file_id}/rename",
    response_model=FileSchema,
    status_code=status.HTTP_200_OK,
    operation_id="renameFile",
)
async def rename_file(
    file_id: int,
    payload: FileRenameSchema,
    file_service: FileService = Depends(get_file_service),
) -> FileSchema:
    """Rename a current file without changing its parent folder."""
    return await file_service.rename_file(file_id, file_name_value=payload.file_name)


@router.post(
    "/{file_id}/reingest",
    response_model=IngestJobSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="reingestFile",
)
async def reingest_file(
    file_id: int,
    payload: FileReingestSchema,
    ingest_job_service: IngestJobService = Depends(get_ingest_job_service),
) -> IngestJobSchema:
    """Re-extract a current image, PDF, or DOCX with the current vision prompts.

    The job creates a new file version only after extraction and indexing
    succeed; the previous version stays current until then.
    """
    return await ingest_job_service.enqueue_reingest(
        file_id,
        expected_version=payload.expected_version,
    )


@router.post(
    "/batch-delete",
    response_model=LibraryDeleteResultSchema,
    status_code=status.HTTP_200_OK,
    operation_id="deleteLibrarySelection",
)
async def delete_library_selection(
    payload: LibraryDeleteSchema,
    trash_service: TrashService = Depends(get_trash_service),
) -> LibraryDeleteResultSchema:
    """Move selected files and whole folders to the paper basket.

    Each selected file and each top-level folder becomes one basket entry
    (``trash_entry_ids``); restore them to undo. Nothing is erased.
    """
    outcome = await trash_service.move_to_trash(
        file_ids=payload.file_ids,
        folder_paths=payload.folder_paths,
    )
    return LibraryDeleteResultSchema(
        deleted_file_ids=outcome.deleted_file_ids,
        deleted_folder_paths=outcome.deleted_folder_paths,
        deleted_files=len(outcome.deleted_file_ids),
        deleted_folders=outcome.deleted_folders,
        trash_entry_ids=[entry.id for entry in outcome.entries],
    )


@router.get("/{file_id}", response_model=FileSchema, operation_id="getFile")
async def get_file(
    file_id: int,
    file_service: FileService = Depends(get_file_service),
) -> FileSchema:
    return await file_service.get_file(file_id)


@router.get(
    "/{file_id}/chunks/{chunk}",
    response_model=FileChunksSchema,
    operation_id="readFile",
)
async def read_file(
    file_id: int,
    chunk: int,
    chunk_range: int = Query(default=1, ge=0, le=25),
    file_service: FileService = Depends(get_file_service),
) -> FileChunksSchema:
    """Read one chunk and its neighbors (the read_file tool)."""
    return await file_service.read_chunks(
        file_id,
        chunk=chunk,
        chunk_range=chunk_range,
    )


@router.get("/{file_id}/content", operation_id="getFileContent")
async def get_file_content(
    file_id: int,
    range_header: Annotated[str | None, Header(alias="Range")] = None,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
    file_service: FileService = Depends(get_file_service),
) -> Response:
    """Serve the stored original inline, with byte-range support for viewers."""
    # The body is streamed from storage in chunks. A range is resolved against
    # the stored size and read with the backend's native range support (a seek
    # on local disk, an HTTP ``Range`` on object storage), so a viewer paging
    # through a large PDF never makes the API load the whole file.
    original = await file_service.get_original(file_id)
    headers = _cache_headers(original)

    if if_none_match and _etag_matches(if_none_match, original.content_hash):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    if range_header is None:
        stream = await file_service.open_original(original)
        return stream_response(stream, media_type=original.mime_type, headers=headers)

    size = await file_service.original_size(original)
    resolved = _byte_range(range_header, size)
    if resolved is None:
        headers["Content-Range"] = f"bytes */{size}"
        return Response(
            status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
            headers=headers,
        )

    start, end = resolved
    try:
        stream = await file_service.open_original(original, start=start, end=end)
    except FileRangeNotSatisfiableError as exc:
        # The object changed size between the size probe and the ranged read
        # (or the store rejected the range itself): answer like the probe.
        headers["Content-Range"] = f"bytes */{exc.size if exc.size is not None else size}"
        return Response(
            status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
            headers=headers,
        )
    headers["Content-Range"] = f"bytes {stream.start}-{stream.end}/{stream.total_size}"
    return stream_response(
        stream,
        status_code=status.HTTP_206_PARTIAL_CONTENT,
        media_type=original.mime_type,
        headers=headers,
    )


@router.get(
    "/{file_id}/thumbnail",
    operation_id="getFileThumbnail",
    responses={
        200: {
            "description": "The tiny WebP thumbnail of one file version.",
            "content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}},
        },
        304: {"description": "The cached thumbnail is still current."},
    },
)
async def get_file_thumbnail(
    file_id: int,
    v: Annotated[str | None, Query(max_length=64)] = None,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
    file_service: FileService = Depends(get_file_service),
) -> Response:
    """Serve a file's WebP thumbnail.

    A file id never changes its bytes, so a request whose ``v`` matches the
    current thumbnail version may be cached as immutable. Any other request
    revalidates with the strong ETag. ``Vary: Cookie`` keeps shared browsers
    from reusing one account's cached image for another session.
    """
    thumbnail = await file_service.read_thumbnail(file_id)
    current = v is not None and v == thumbnail_version(thumbnail.sha256)
    headers = {
        "ETag": f'"{thumbnail.sha256}"',
        "Cache-Control": (
            "private, max-age=31536000, immutable"
            if current
            else "private, max-age=0, must-revalidate"
        ),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Vary": "Cookie",
    }
    if if_none_match and _etag_matches(if_none_match, thumbnail.sha256):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=thumbnail.data, media_type="image/webp", headers=headers)


@router.get(
    "/{file_id}/preview-text",
    response_model=FilePreviewTextSchema,
    operation_id="getFilePreviewText",
)
async def get_file_preview_text(
    file_id: int,
    response: Response,
    file_service: FileService = Depends(get_file_service),
) -> FilePreviewTextSchema:
    """The first lines of one owned text or Markdown file for its library tile.

    Bounded (24 lines, 600 characters, cut on a line boundary) with a
    ``truncated`` flag. Other formats return ``text: null``. Only the caller's
    own files resolve; any other id is ``404 file_record_not_found``.
    """
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Vary"] = "Cookie"
    return await file_service.preview_text(file_id)


@router.put(
    "/{file_id}/content",
    response_model=FileSchema,
    status_code=status.HTTP_200_OK,
    operation_id="updateFileContent",
)
async def update_file_content(
    file_id: int,
    payload: FileTextUpdateSchema,
    file_service: FileService = Depends(get_file_service),
) -> FileSchema:
    """Update an existing Markdown file, creating a new version and reindexing it."""
    return await file_service.update_markdown_content(
        file_id,
        content=payload.content,
        expected_version=payload.expected_version,
    )


@router.get("/{file_id}/download", operation_id="downloadFile")
async def download_file(
    file_id: int,
    file_service: FileService = Depends(get_file_service),
) -> Response:
    # Streamed from storage; the original is never loaded whole.
    original = await file_service.get_original(file_id)
    stream = await file_service.open_original(original)
    return stream_response(
        stream,
        media_type=original.mime_type,
        headers={
            "Content-Disposition": content_disposition("attachment", original.file_name),
            "X-Content-Type-Options": "nosniff",
            # Defense in depth for HTML/SVG originals: if a browser ever renders
            # the attachment instead of saving it, it runs in an opaque,
            # script-less sandbox and loads nothing.
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT, operation_id="deleteFile")
async def delete_file(
    file_id: int,
    trash_service: TrashService = Depends(get_trash_service),
) -> Response:
    """Move one current file to the paper basket; its chunks leave search."""
    await trash_service.move_to_trash(file_ids=[file_id], folder_paths=[])
    return Response(status_code=status.HTTP_204_NO_CONTENT)
