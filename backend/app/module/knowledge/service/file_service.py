"""File Library orchestration: multimodal intake, chunk reads, and paths."""

import asyncio
import hashlib
import json
import logging
import mimetypes
import zipfile
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any, Literal, TypeVar, cast
from uuid import uuid4

import pypdfium2 as pdfium
from pptx import Presentation
from pptx.shapes.group import GroupShape
from pypdf import PdfReader
from sqlalchemy.exc import IntegrityError

from app.infrastructure.files.storage_errors import (
    StorageError,
    StorageObjectMissingError,
    StorageRangeNotSatisfiableError,
    StorageUnavailableError,
)
from app.module.knowledge.domain.card_preview_domain import (
    CARD_SPREADSHEET_MAX_BYTES,
    LIBRARY_TEXT_MAX_CHARS,
    LIBRARY_TEXT_MAX_LINES,
    TablePreview,
    card_preview_kind,
)
from app.module.knowledge.domain.chunk_range_domain import (
    CharRange,
    derive_char_ranges,
    grep_drafts,
    verbatim_slice,
    verbatim_snippet,
)
from app.module.knowledge.domain.chunking_domain import (
    ChunkDraft,
    chunk_text,
    reassemble_chunks,
)
from app.module.knowledge.domain.file_index_domain import SearchLimits
from app.module.knowledge.domain.file_text_domain import (
    ChunkRow,
    ChunkSpan,
    FileText,
    build_file_text,
    seams,
)
from app.module.knowledge.domain.grep_domain import grep_hit
from app.module.knowledge.domain.ingest_progress_domain import (
    PHASE_CHUNKING,
    PHASE_PARSING,
    ProgressTracker,
)
from app.module.knowledge.domain.page_span_domain import (
    PAGE_INDEX_VERSION,
    PageSpan,
    chunk_with_pages,
    spans_from_chunks,
    spans_from_pieces,
    strip_spans,
)
from app.module.knowledge.domain.path_domain import (
    MAX_PATH_LENGTH,
    InvalidPathValueError,
    extension,
    file_name,
    normalize_directory_path,
    normalize_file_path,
    normalize_fuzzy_search,
    parent_directory,
    path_segments,
)
from app.module.knowledge.domain.share_domain import (
    FOLDER_DOWNLOAD_MAX_BYTES,
    FOLDER_DOWNLOAD_MAX_FILES,
    archive_member_name,
)
from app.module.knowledge.domain.spreadsheet_domain import (
    SPREADSHEET_EXTENSIONS,
    SPREADSHEET_MAX_TEXT_CHARS,
)
from app.module.knowledge.domain.system_folder_domain import refuse_system_folders
from app.module.knowledge.domain.text_decode_domain import decode_text_bytes
from app.module.knowledge.domain.thumbnail_domain import (
    GENERATOR_VERSION as THUMBNAIL_GENERATOR_VERSION,
)
from app.module.knowledge.domain.thumbnail_domain import (
    SNAPSHOT_TEXT_HEAD_BYTES,
    ThumbnailRenderError,
    is_thumbnail_candidate,
    min_ready_version_for,
    thumbnail_version,
)
from app.module.knowledge.domain.vision_prompt_domain import (
    RenderedVisionPrompt,
    VisionPromptMode,
    render_vision_prompt,
    vision_mode_for_extension,
)
from app.module.knowledge.exception.domain_error import (
    AiNotConfiguredError,
    AiProviderError,
    ChatUsageLimitExceededError,
    EmptyContentError,
    FileContentUnavailableError,
    FileIndexingError,
    FileRangeNotSatisfiableError,
    FileRecordNotFoundError,
    FileStorageUnavailableError,
    FileThumbnailNotFoundError,
    FileTooLargeError,
    FileVersionCleanedUpError,
    FileVersionConflictError,
    FileVersionReplacedError,
    FolderCopyTooLargeError,
    FolderDownloadTooLargeError,
    IngestSourceStaleError,
    IngestTargetChangedError,
    InvalidChunkWindowError,
    InvalidPathError,
    KnowledgeError,
    MoveBusyError,
    PathNotFoundError,
    ReservedFileAlreadyPublishedError,
    ReservedFileWriteFailedError,
    TooManyChunksError,
    TreePathConflictError,
    UnsupportedFileTypeError,
    VisionExtractionError,
)
from app.module.knowledge.model.chunk_model import SOURCE_FILE, ChunkModel
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_thumbnail_model import (
    THUMBNAIL_STATUS_FAILED,
    THUMBNAIL_STATUS_NONE,
    THUMBNAIL_STATUS_READY,
)
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.model.ingest_job_model import (
    INGEST_ACTIVE_STATUSES,
    INGEST_STATUS_FAILED,
    FileIngestJobModel,
)
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.chat_usage_quota_protocol import (
    ChatUsageQuotaProtocol,
)
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.protocol.file_repository_protocol import FileRepositoryProtocol
from app.module.knowledge.protocol.file_storage_protocol import FileStorageProtocol
from app.module.knowledge.protocol.file_thumbnail_repository_protocol import (
    FileThumbnailRepositoryProtocol,
    ThumbnailBytes,
    ThumbnailMeta,
)
from app.module.knowledge.protocol.folder_repository_protocol import FolderRepositoryProtocol
from app.module.knowledge.protocol.ingest_progress_protocol import IngestProgressProtocol
from app.module.knowledge.protocol.text_generator_protocol import TextGeneratorProtocol
from app.module.knowledge.protocol.vision_extractor_protocol import (
    DocumentAnalysis,
    VisionExtractorProtocol,
)
from app.module.knowledge.repository.ingest_job_repository import IngestJobRepository
from app.module.knowledge.schema.file_schema import (
    ChunkGrepHitSchema,
    ChunkSchema,
    ChunkSpanSchema,
    DirectorySchema,
    FileBriefSchema,
    FileCardPreviewSchema,
    FileChunksSchema,
    FileGrepSchema,
    FilePageLocationSchema,
    FilePreviewTextSchema,
    FileSchema,
    FileTablePreviewSchema,
    FileTextReadSchema,
    FileThumbnailSchema,
    FolderMutationSchema,
    PathFileSchema,
    PathListingSchema,
    SystemFolderRole,
)
from app.module.knowledge.service.cache_keys import user_version_scope
from app.module.knowledge.service.card_preview import (
    delimited_card_preview,
    spreadsheet_card_preview,
    text_card_preview,
)
from app.module.knowledge.service.chunk_contextualizer import ChunkContextualizer
from app.module.knowledge.service.docx_pages import docx_paged_text
from app.module.knowledge.service.folder_chain import ensure_folder_chain
from app.module.knowledge.service.indexer_service import IndexerService
from app.module.knowledge.service.pdfium_lock import PDFIUM_RENDER_LOCK
from app.module.knowledge.service.spreadsheet_extractor import extract_spreadsheet_text
from app.module.knowledge.service.thumbnail_renderer import (
    ThumbnailRenderer,
    render_thumbnail,
)
from app.module.knowledge.service.zip_stream import ZipEntry
from app.shared.byte_stream import (
    ByteStream,
    SavedObject,
    StreamLimitExceeded,
    iterate_bytes,
)
from app.shared.cpu_runner import CpuRunner
from app.shared.file_grep import parse_grep_terms
from app.shared.spooled_file import (
    BinarySource,
    SpooledFile,
    file_chunks,
    native_source,
    open_binary,
    read_binary,
    source_size,
    spool_stream,
)
from app.shared.text.read_slice import read_text
from app.shared.text.windows import WINDOW_SHAPE, WINDOW_STRIDE_CHARS
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

IngestCheckpoint = Callable[[], Awaitable[None]]
T = TypeVar("T")

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".pptx"} | set(SPREADSHEET_EXTENSIONS)
MARKDOWN_EXTENSIONS = {".md", ".markdown"}
TEXT_EXTENSIONS = {
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".json",
    ".jsonl",
    ".toml",
    ".ini",
    ".env",
    ".log",
    # Markup, style, script, and config sources are stored and indexed as
    # plain text. HTML and SVG are never rendered same-origin: the inline
    # content endpoint sends a sandbox CSP and the viewer uses a sandboxed,
    # network-less srcdoc frame (docs/security.md).
    ".html",
    ".htm",
    ".svg",
    ".xml",
    ".css",
    ".js",
    ".yaml",
    ".yml",
}
ALLOWED_EXTENSIONS = TEXT_EXTENSIONS | DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS

# PDFium documents are not thread-safe, even across separate documents. The
# extraction pool may render two scanned PDFs on different threads, so the whole
# document lifetime is serialized by one process-wide lock shared with the
# thumbnail renderer.
_PDFIUM_RENDER_LOCK = PDFIUM_RENDER_LOCK
FOLDER_COPY_MAX_FILES = 300
FOLDER_COPY_MAX_BYTES = 256 * 1024 * 1024

DOCUMENT_ANALYSIS_PROMPT = (
    "You analyze a document before it enters a personal knowledge library. "
    "Return JSON with the keys: has_meaningful_text (boolean), use_vision "
    "(boolean), document_type (short string such as pdf, docx, pptx, text, "
    "json, spreadsheet, image, scanned_pdf), title (short string), summary (1 "
    "to 2 sentences), tags (3 to 6 short strings), and language. Set use_vision "
    "to true only when the extracted text is empty, garbled, or clearly not the "
    "document's main content and a vision pass over its pages or images could "
    "recover it. For plain text files and spreadsheets use_vision must be false. "
    "Do not invent content."
)


@dataclass(frozen=True)
class PublishBase:
    """The current file id a job expects at its path when it publishes (``None``: free)."""

    file_id: int | None


# Busy paths a move refusal names.
MOVE_BUSY_PATHS_LIMIT = 20
# How long a move tries to take the file-tree lock before it reports busy.
MOVE_TREE_LOCK_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True)
class ExtractedDocument:
    """Text plus structured metadata produced by one extraction pass."""

    text: str
    document_type: str
    extraction_method: str
    ai_summary: str | None
    ai_tags: list[str]
    vision_prompt_sha256: str | None = None
    vision_prompt_mode: str | None = None
    vision_description_language: str | None = None
    # Character ranges of ``text`` and the page or slide they came from
    # (PDF, scanned PDF, PPTX, DOCX); empty for formats without pages.
    page_spans: tuple[PageSpan, ...] = ()


@dataclass(frozen=True)
class ReingestSource:
    """One locked current file original that a re-ingest job may re-extract."""

    file_id: int
    path: str
    file_name: str
    extension: str
    mime_type: str
    size_bytes: int
    content_hash: str
    storage_key: str
    storage_backend: str | None
    created_at: datetime
    version: int


@dataclass(frozen=True)
class FileOriginal:
    """Where one file version's original lives, plus its HTTP validators.

    No bytes are loaded: callers open the original as a stream (optionally a
    byte range) through ``FileService.open_original``.
    """

    file_id: int
    file_name: str
    mime_type: str
    content_hash: str
    updated_at: datetime
    storage_key: str
    storage_backend: str | None


def directory_schema(folder: FolderModel) -> DirectorySchema:
    """One folder as the Library, the pickers, and the agent see it."""
    return DirectorySchema(
        id=folder.id,
        path=folder.path,
        name=folder.name,
        depth=folder.depth,
        system_role=cast(SystemFolderRole | None, folder.system_role),
    )


def _grep_hit_schema(
    row: ChunkModel,
    terms: list[str],
    snippet_chars: int,
    char_range: CharRange | None = None,
    original: str | None = None,
) -> ChunkGrepHitSchema:
    """One stored hit; with ``original`` the snippet is cut verbatim from it."""
    snippet, count, hit_terms = grep_hit(row.content, terms, snippet_chars)
    snippet_start: int | None = None
    snippet_end: int | None = None
    if original is not None and char_range is not None:
        snippet, snippet_start, snippet_end = verbatim_snippet(
            original, char_range[0], char_range[1], hit_terms or terms, snippet_chars
        )
    return ChunkGrepHitSchema(
        chunk=row.chunk_index,
        page_start=row.page_start,
        page_end=row.page_end,
        char_start=_range_start(char_range),
        char_end=_range_end(char_range),
        snippet=snippet,
        snippet_char_start=snippet_start,
        snippet_char_end=snippet_end,
        match_count=count,
        terms=hit_terms,
    )


def _draft_grep_hit_schema(
    draft: ChunkDraft,
    terms: list[str],
    snippet_chars: int,
    text: str,
) -> ChunkGrepHitSchema:
    """One hit in text chunked just now; the snippet is cut verbatim from ``text``."""
    _snippet, count, hit_terms = grep_hit(draft.content, terms, snippet_chars)
    start = draft.char_start if draft.char_start is not None else 0
    end = draft.char_end if draft.char_end is not None else len(text)
    snippet, snippet_start, snippet_end = verbatim_snippet(
        text, start, end, hit_terms or terms, snippet_chars
    )
    return ChunkGrepHitSchema(
        chunk=draft.index,
        char_start=draft.char_start,
        char_end=draft.char_end,
        snippet=snippet,
        snippet_char_start=snippet_start,
        snippet_char_end=snippet_end,
        match_count=count,
        terms=hit_terms,
    )


@dataclass(frozen=True)
class _LiveText:
    """Text not indexed yet: its decoded original and the chunks cut from it now."""

    text: str
    drafts: list[ChunkDraft]

    def slice(self, draft: ChunkDraft) -> str:
        """The draft's exact text in the original."""
        if draft.char_start is None or draft.char_end is None:
            return draft.content
        return self.text[draft.char_start : draft.char_end]


@dataclass(frozen=True)
class _ReservedFile:
    """The file a queued text job will publish under an id it reserved."""

    id: int
    raw_file_path: str
    file_name: str
    updated_at: datetime


def _range_start(char_range: CharRange | None) -> int | None:
    return char_range[0] if char_range is not None else None


def _range_end(char_range: CharRange | None) -> int | None:
    return char_range[1] if char_range is not None else None


def _span_schema(span: ChunkSpan) -> ChunkSpanSchema:
    return ChunkSpanSchema(
        chunk=span.chunk,
        offset_start=span.start,
        offset_end=span.end,
        page_start=span.page_start,
        page_end=span.page_end,
    )


def _live_file_text(live: _LiveText) -> FileText:
    """Text not indexed yet, with the windows cut from it now (always verbatim)."""
    return FileText(
        text=live.text,
        spans=tuple(
            ChunkSpan(draft.index, draft.char_start, draft.char_end)
            for draft in live.drafts
            if draft.char_start is not None and draft.char_end is not None
        ),
        verbatim=True,
    )


def file_text_read(
    *,
    file_id: int,
    raw_file_path: str,
    file_name: str,
    file_text: FileText,
    total_chunks: int,
    indexed: bool,
    offset: int | None,
    chunk: int | None,
    length: int,
    is_current: bool = True,
) -> FileTextReadSchema:
    """Slice a file's text from ``offset`` or from chunk ``chunk``'s first character."""
    chunk_span = None
    if chunk is not None:
        if chunk < 1 or chunk > total_chunks:
            raise InvalidChunkWindowError(
                f"chunk {chunk} is outside this file's chunks 1-{total_chunks} "
                f"({len(file_text.text):,} chars); read by offset (0 to "
                f"{len(file_text.text):,}) instead."
            )
        located = file_text.chunk_span(chunk)
        if located is None:
            raise InvalidChunkWindowError(
                f"chunk {chunk} could not be placed in this file's text; read it by offset instead."
            )
        chunk_span = _span_schema(located)
        offset = located.start
    if offset is None:
        raise InvalidChunkWindowError("Pass exactly one of offset and chunk.")
    read = read_text(file_text.text, offset=offset, length=length)
    found = seams(file_text.spans, read.offset_start, read.offset_end)
    return FileTextReadSchema(
        file_id=file_id,
        raw_file_path=raw_file_path,
        file_name=file_name,
        total_chunks=total_chunks,
        indexed=indexed,
        verbatim=file_text.verbatim,
        is_current=is_current,
        text=read.text,
        total_chars=read.total_chars,
        offset_start=read.offset_start,
        offset_end=read.offset_end,
        show_char_length=read.show_char_length,
        requested_char_length=read.requested_char_length,
        truncated=read.truncated,
        next_offset=read.next_offset,
        notes=list(read.notes),
        spans=[_span_schema(span) for span in found.spans],
        seam_offsets=list(found.seam_offsets),
        overlap_prev_chars=found.overlap_prev_chars,
        overlap_next_chars=found.overlap_next_chars,
        chunk_start=found.chunk_start,
        chunk_end=found.chunk_end,
        page_start=found.page_start,
        page_end=found.page_end,
        chunk_span=chunk_span,
    )


def _check_chunk(chunk: int, total: int) -> None:
    if chunk > total:
        raise InvalidChunkWindowError(f"chunk {chunk} exceeds the file's {total} chunks.")


class FileService:
    """Coordinate one owner's file storage, extraction, folders, and indexing."""

    def __init__(
        self,
        *,
        user_id: int,
        file_repository: FileRepositoryProtocol,
        folder_repository: FolderRepositoryProtocol,
        chunk_repository: ChunkRepositoryProtocol,
        indexer: IndexerService,
        storage: FileStorageProtocol,
        cache: CacheProtocol,
        text_generator: TextGeneratorProtocol,
        vision_extractor: VisionExtractorProtocol,
        vision_description_language: str,
        vision_image_prompt: str,
        vision_document_prompt: str,
        search_limits: SearchLimits,
        max_chunks: int,
        max_upload_bytes: int,
        max_text_bytes: int,
        vision_max_pages: int,
        pdf_text_threshold: int,
        chat_quota: ChatUsageQuotaProtocol | None = None,
        cpu_runner: CpuRunner | None = None,
        progress_tracker: ProgressTracker | None = None,
        thumbnail_repository: FileThumbnailRepositoryProtocol | None = None,
        thumbnail_renderer: ThumbnailRenderer | None = None,
        contextualizer: ChunkContextualizer | None = None,
        ingest_job_repository: IngestJobRepository | None = None,
    ) -> None:
        self.contextualizer = contextualizer
        # Finds a queued or running job whose text is newer than the index,
        # so read_file serves it; ``None`` reads the index only.
        self.ingest_job_repository = ingest_job_repository
        self.user_id = user_id
        self.file_repository = file_repository
        self.folder_repository = folder_repository
        self.chunk_repository = chunk_repository
        self.indexer = indexer
        self.storage = storage
        self.cache = cache
        self.text_generator = text_generator
        self.vision_extractor = vision_extractor
        self.vision_description_language = vision_description_language
        self._vision_prompts: dict[VisionPromptMode, RenderedVisionPrompt] = {
            "image": render_vision_prompt(
                vision_image_prompt,
                vision_description_language,
                mode="image",
            ),
            "document": render_vision_prompt(
                vision_document_prompt,
                vision_description_language,
                mode="document",
            ),
        }
        self.search_limits = search_limits
        self.max_chunks = max_chunks
        self.max_upload_bytes = max_upload_bytes
        self.max_text_bytes = max_text_bytes
        self.vision_max_pages = vision_max_pages
        self.pdf_text_threshold = pdf_text_threshold
        self.chat_quota = chat_quota
        self.cpu_runner: CpuRunner = cpu_runner or asyncio.to_thread
        self.progress_tracker = progress_tracker
        self.thumbnail_repository = thumbnail_repository
        self.thumbnail_renderer: ThumbnailRenderer = thumbnail_renderer or render_thumbnail

    async def _run_cpu(
        self,
        func: Callable[..., T],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Run parsing or chunking on the caller-supplied bounded executor."""
        return cast(T, await self.cpu_runner(func, *args, **kwargs))

    @property
    def storage_backend(self) -> str:
        """Backend that a new original for this service must be written to."""
        return self.storage.default_backend

    async def bump_index_version(self) -> None:
        """Invalidate the owner's cached library listings after a tree change."""
        await self._bump_index_version()

    async def _bump_index_version(self) -> None:
        """Invalidate only the acting owner's search/timeline/stats caches."""
        await self.cache.bump_version(user_version_scope(self.user_id))

    async def _storage_save(self, key: str, data: bytes) -> None:
        """Write a small in-memory original (direct text) as a chunk stream."""
        await self._storage_save_stream(key, iterate_bytes(data))

    async def _storage_save_stream(self, key: str, chunks: AsyncIterator[bytes]) -> SavedObject:
        """Stream a new original into storage; provider failures become a safe 503."""
        try:
            return await self.storage.save_stream(
                key,
                chunks,
                backend=self.storage.default_backend,
            )
        except FileContentUnavailableError:
            # The source stream's own "original missing" error passes through.
            raise
        except (StorageUnavailableError, StorageError, OSError) as exc:
            raise FileStorageUnavailableError() from exc

    async def store_new_original(self, data: bytes, *, suffix: str) -> tuple[str, str]:
        """Persist exact bytes as a new original and return its key and backend."""
        storage_key = self._new_storage_key(suffix)
        await self._storage_save(storage_key, data)
        return storage_key, self.storage.default_backend

    async def _storage_open(
        self,
        key: str,
        *,
        backend: str | None,
        file_id: int,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream:
        """Open one original as a chunk stream with the same error mapping as reads."""
        try:
            return await self.storage.open_stream(key, backend=backend, start=start, end=end)
        except (StorageObjectMissingError, FileNotFoundError) as exc:
            raise FileContentUnavailableError(file_id) from exc
        except StorageRangeNotSatisfiableError as exc:
            raise FileRangeNotSatisfiableError(file_id, exc.size) from exc
        except (StorageUnavailableError, StorageError, OSError) as exc:
            raise FileStorageUnavailableError() from exc

    @staticmethod
    async def _mapped_chunks(stream: ByteStream, file_id: int) -> AsyncGenerator[bytes]:
        """Re-raise a failure in the middle of a stored stream as a domain error."""
        try:
            async for chunk in stream:
                yield chunk
        except (StorageObjectMissingError, FileNotFoundError) as exc:
            raise FileContentUnavailableError(file_id) from exc
        except (StorageUnavailableError, StorageError, OSError) as exc:
            raise FileStorageUnavailableError() from exc
        finally:
            await stream.aclose()

    @asynccontextmanager
    async def spool_original(
        self,
        key: str,
        *,
        backend: str | None,
        file_id: int,
        suffix: str = "",
    ) -> AsyncIterator[SpooledFile]:
        """Stream one stored original into a temporary file for a parser.

        The object is read in bounded chunks and written to disk; parsers then
        open the file by path. The temporary file is removed when the context
        exits, whatever the outcome.
        """
        stream = await self._storage_open(key, backend=backend, file_id=file_id)
        try:
            async with spool_stream(
                self._mapped_chunks(stream, file_id),
                suffix=suffix,
            ) as spooled:
                yield spooled
        finally:
            await stream.aclose()

    async def _storage_delete_quietly(self, key: str, *, backend: str | None) -> None:
        """Best-effort cleanup that never masks the original ingestion failure."""
        try:
            await self.storage.delete(key, backend=backend)
        except Exception:
            logger.warning("Could not delete stored object %s from %s", key, backend)

    @staticmethod
    def _thumbnail_schema(meta: ThumbnailMeta | None) -> FileThumbnailSchema | None:
        if meta is None:
            return None
        return FileThumbnailSchema(
            version=thumbnail_version(meta.sha256),
            width=meta.width,
            height=meta.height,
        )

    async def _thumbnail_meta(self, file_ids: Sequence[int]) -> dict[int, ThumbnailMeta]:
        if self.thumbnail_repository is None or not file_ids:
            return {}
        return await self.thumbnail_repository.meta_for(file_ids)

    async def _file_schema(self, file: FileModel) -> FileSchema:
        """Map one file row with its ready thumbnail metadata, if any."""
        metas = await self._thumbnail_meta([file.id])
        return self._to_schema(file, metas.get(file.id))

    async def _path_file_schemas(self, files: Sequence[FileModel]) -> list[PathFileSchema]:
        metas = await self._thumbnail_meta([file.id for file in files])
        return [self._path_file_schema(file, metas.get(file.id)) for file in files]

    @classmethod
    def _to_schema(cls, file: FileModel, thumbnail: ThumbnailMeta | None = None) -> FileSchema:
        return FileSchema(
            id=file.id,
            raw_file_path=file.raw_file_path,
            file_name=file.file_name,
            extension=file.extension,
            mime_type=file.mime_type,
            size_bytes=file.size_bytes,
            version=file.version,
            supersedes_file_id=file.supersedes_file_id,
            is_current=file.is_current,
            total_chunks=file.total_chunks,
            has_original=file.storage_key is not None,
            ai_summary=file.ai_summary,
            ai_tags=list(file.ai_tags),
            document_type=file.document_type,
            extraction_method=file.extraction_method,
            vision_prompt_sha256=file.vision_prompt_sha256,
            vision_prompt_mode=cast(
                Literal["image", "document"] | None,
                file.vision_prompt_mode,
            ),
            vision_description_language=file.vision_description_language,
            created_at=file.created_at,
            updated_at=file.updated_at,
            deleted_at=file.deleted_at,
            thumbnail=cls._thumbnail_schema(thumbnail),
        )

    @classmethod
    def _path_file_schema(
        cls,
        file: FileModel,
        thumbnail: ThumbnailMeta | None = None,
    ) -> PathFileSchema:
        return PathFileSchema(
            file_id=file.id,
            raw_file_path=file.raw_file_path,
            file_name=file.file_name,
            total_chunks=file.total_chunks,
            size_bytes=file.size_bytes,
            has_original=file.storage_key is not None,
            update_time=file.updated_at,
            thumbnail=cls._thumbnail_schema(thumbnail),
        )

    @staticmethod
    def _normalized_path(raw: str) -> str:
        try:
            return normalize_file_path(raw)
        except InvalidPathValueError as exc:
            raise InvalidPathError(str(exc)) from exc

    @classmethod
    def normalize_path(cls, raw: str) -> str:
        """Validate and normalize one logical file path."""
        return cls._normalized_path(raw)

    @staticmethod
    def _normalized_directory(raw: str) -> str:
        try:
            normalized = normalize_directory_path(raw)
        except InvalidPathValueError as exc:
            raise InvalidPathError(str(exc)) from exc
        if normalized == "/":
            raise InvalidPathError("A folder path must include a folder name.")
        return normalized

    @staticmethod
    def _directory_schema(folder: FolderModel) -> DirectorySchema:
        return directory_schema(folder)

    def _new_storage_key(self, suffix: str) -> str:
        return self.new_storage_key(self.user_id, suffix)

    @classmethod
    def new_storage_key(cls, user_id: int, suffix: str) -> str:
        """Return an opaque key under the owner's top-level storage directory."""
        return f"users/{user_id}/files/{uuid4().hex[:2]}/{uuid4().hex}{suffix}"

    @staticmethod
    def _pdf_text(source: BinarySource, tracker: ProgressTracker | None = None) -> str:
        """Extract PDF text synchronously; callers run this in a thread."""
        return FileService._pdf_paged_text(source, tracker)[0]

    @staticmethod
    def _pdf_paged_text(
        source: BinarySource,
        tracker: ProgressTracker | None = None,
    ) -> tuple[str, list[PageSpan]]:
        """Extract PDF text and each page's character range; runs in a thread.

        One page is one progress unit. The tracker is advanced only after a
        page's text has been read, so the reporter never reports a page that is
        still being decoded. Pages without text are left out of the text but
        keep their number, so spans name the real page.
        """
        try:
            # pypdf reads pages lazily from the open file, so it stays open
            # for the whole extraction.
            with open_binary(source) as stream:
                reader = PdfReader(stream)
                total = len(reader.pages)
                if tracker is not None:
                    tracker.begin(PHASE_PARSING, total, "page")
                pages: list[str] = []
                for page in reader.pages:
                    pages.append(page.extract_text() or "")
                    if tracker is not None:
                        tracker.advance()
        except Exception:
            return "", []
        parts: list[str] = []
        spans: list[PageSpan] = []
        offset = 0
        for number, page_text in enumerate(pages, start=1):
            if not page_text.strip():
                continue
            if parts:
                offset += 2
            spans.append(PageSpan(offset, offset + len(page_text), number, number))
            parts.append(page_text)
            offset += len(page_text)
        return "\n\n".join(parts), spans

    @staticmethod
    def _decode_source(source: BinarySource) -> str:
        """Decode a text original; decoding needs the complete buffer."""
        return FileService._decode_text(read_binary(source))

    @staticmethod
    def _decode_text(data: bytes) -> str:
        """Decode a text original (``text_decode_domain``); binary bytes are refused."""
        text = decode_text_bytes(data)
        if text is None:
            raise EmptyContentError()
        return text

    @staticmethod
    def _heuristic_analysis(
        text: str,
        *,
        file_name_value: str,
        document_type: str,
    ) -> DocumentAnalysis:
        cleaned = text.strip()
        return DocumentAnalysis(
            has_meaningful_text=len(cleaned) >= 40,
            use_vision=False,
            document_type=document_type,
            title=file_name_value,
            summary=cleaned[:240],
            tags=[],
            language="",
        )

    async def _analyze_text(
        self,
        text: str,
        *,
        file_name_value: str,
        document_type: str,
    ) -> DocumentAnalysis:
        """Use structured AI output to judge whether the text is usable."""
        if not self.text_generator.configured or not text.strip():
            return self._heuristic_analysis(
                text,
                file_name_value=file_name_value,
                document_type=document_type,
            )
        user_prompt = (
            f"Filename: {file_name_value}\n"
            f"Declared type: {document_type}\n"
            f"Extracted text sample:\n{text[:5000]}"
        )
        try:
            completion = await self.text_generator.complete_json(
                DOCUMENT_ANALYSIS_PROMPT,
                user_prompt,
            )
            body = json.loads(completion.text)
        except (
            AiProviderError,
            ChatUsageLimitExceededError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            logger.warning("Document analysis failed; using heuristics: %s", exc)
            return self._heuristic_analysis(
                text,
                file_name_value=file_name_value,
                document_type=document_type,
            )
        raw_tags = body.get("tags")
        tags = (
            [str(tag).strip() for tag in raw_tags if str(tag).strip()]
            if isinstance(raw_tags, list)
            else []
        )
        return DocumentAnalysis(
            has_meaningful_text=bool(body.get("has_meaningful_text", len(text.strip()) >= 40)),
            use_vision=bool(body.get("use_vision", False)),
            document_type=str(body.get("document_type") or document_type),
            title=str(body.get("title") or file_name_value),
            summary=str(body.get("summary") or text[:240]),
            tags=tags[:6],
            language=str(body.get("language") or ""),
        )

    @staticmethod
    def _render_pdf_pages(source: BinarySource, max_pages: int) -> list[bytes]:
        """Render PDF pages to PNG bytes; callers run this in a thread.

        PDFium is not thread-safe across threads, even for different documents,
        so document creation, page rendering, PNG encoding, and close all run
        under the module-level lock. Two scanned PDFs in the extraction pool
        therefore render one after the other instead of concurrently.
        """
        images: list[bytes] = []
        with _PDFIUM_RENDER_LOCK:
            # A path lets PDFium load the document from disk itself.
            pdf = pdfium.PdfDocument(native_source(source))
            try:
                for index in range(min(len(pdf), max_pages)):
                    bitmap = pdf[index].render(scale=2.0)
                    image = bitmap.to_pil()
                    buffer = BytesIO()
                    image.save(buffer, format="PNG")
                    images.append(buffer.getvalue())
            finally:
                pdf.close()
        return images

    @staticmethod
    def _compose_vision_text(
        *,
        text: str,
        tables: Sequence[str],
        description: str,
    ) -> str:
        """Compose the indexed text from OCR, tables, and the description."""
        sections: list[str] = []
        if text.strip():
            sections.append("## Visible text\n" + text.strip())
        if tables:
            sections.append(
                "## Tables\n"
                + "\n\n".join(table.strip() for table in tables if table.strip())
            )
        if description.strip():
            sections.append("## Visual description\n" + description.strip())
        return "\n\n".join(sections)

    async def _vision_allowed(self) -> bool:
        """Check the same chat allowance that agent runs consume."""
        if self.chat_quota is None:
            return True
        return await self.chat_quota.chat_allowed()

    async def _record_vision_usage(self, usage: dict[str, int]) -> None:
        if self.chat_quota is None or not usage:
            return
        try:
            await self.chat_quota.record_chat_usage(usage)
        except Exception:
            logger.warning("Vision usage could not be recorded", exc_info=True)

    async def _vision_pdf(
        self,
        source: BinarySource,
    ) -> tuple[str, str | None, list[str], str, RenderedVisionPrompt]:
        """Render up to N PDF pages and extract text, tables, and a layout note."""
        text, summary, tags, document_type, rendered, _pieces = await self._vision_pdf_pages(
            source
        )
        return text, summary, tags, document_type, rendered

    async def _vision_pdf_pages(
        self,
        source: BinarySource,
    ) -> tuple[str, str | None, list[str], str, RenderedVisionPrompt, list[tuple[str, int]]]:
        """``_vision_pdf`` plus the per-page pieces in composition order.

        The pieces (every page's text, then its tables, then its layout note,
        each list in page order) let the caller locate each rendered page in
        the composed text.
        """
        rendered = self._vision_prompts["document"]
        texts: list[str] = []
        tables: list[str] = []
        descriptions: list[str] = []
        text_pieces: list[tuple[str, int]] = []
        table_pieces: list[tuple[str, int]] = []
        description_pieces: list[tuple[str, int]] = []
        captions: list[str] = []
        summary: str | None = None
        tags: list[str] = []
        document_type = "scanned_pdf"
        try:
            pages = await self._run_cpu(
                self._render_pdf_pages,
                source,
                self.vision_max_pages,
            )
            # Rendering stays coarse; one rendered page is one vision unit.
            if self.progress_tracker is not None:
                self.progress_tracker.begin(PHASE_PARSING, len(pages), "page")
            for number, page in enumerate(pages, start=1):
                if not await self._vision_allowed():
                    logger.warning(
                        "Vision extraction stopped: chat usage allowance exhausted"
                    )
                    break
                vision = await self.vision_extractor.extract(
                    page,
                    "image/png",
                    system_prompt=rendered.system_prompt,
                    mode="document",
                )
                await self._record_vision_usage(vision.usage)
                if self.progress_tracker is not None:
                    self.progress_tracker.advance()
                if vision.text.strip():
                    texts.append(vision.text.strip())
                    text_pieces.append((vision.text, number))
                page_tables = [table for table in vision.tables if table.strip()]
                tables.extend(page_tables)
                table_pieces.extend((table, number) for table in page_tables)
                if vision.description.strip():
                    descriptions.append(vision.description.strip())
                    description_pieces.append((vision.description, number))
                if vision.caption.strip():
                    captions.append(vision.caption.strip())
                summary = summary or vision.summary or None
                tags.extend(vision.tags)
                document_type = vision.document_type or document_type
        except VisionExtractionError:
            raise
        except Exception as exc:
            raise EmptyContentError() from exc
        composed = self._compose_vision_text(
            text="\n\n".join(texts),
            tables=tables,
            description="\n\n".join(descriptions),
        )
        return (
            composed or "\n\n".join(captions),
            summary,
            list(dict.fromkeys(tags))[:8],
            document_type,
            rendered,
            [*text_pieces, *table_pieces, *description_pieces] if composed else [],
        )

    @staticmethod
    def _docx_text(source: BinarySource, tracker: ProgressTracker | None = None) -> str:
        """Read paragraphs and table rows, one progress unit per rendered line."""
        return docx_paged_text(source, tracker)[0]

    @staticmethod
    def _docx_paged_text(
        source: BinarySource,
        tracker: ProgressTracker | None = None,
    ) -> tuple[str, list[PageSpan]]:
        """DOCX text plus approximate page spans (``docx_pages``).

        DOCX is text-only when vision is unnecessary; the paragraph/row count is
        known after the document parses, so the render stays coarse while the
        per-unit advances are exact.
        """
        return docx_paged_text(source, tracker)

    @staticmethod
    def _docx_images(source: BinarySource) -> list[tuple[bytes, str]]:
        images: list[tuple[bytes, str]] = []
        with open_binary(source) as stream, zipfile.ZipFile(stream) as archive:
            for name in archive.namelist():
                if not name.startswith("word/media/"):
                    continue
                suffix = extension(name)
                if suffix not in IMAGE_EXTENSIONS:
                    continue
                mime = {
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".png": "image/png",
                    ".webp": "image/webp",
                }[suffix]
                images.append((archive.read(name), mime))
        return images

    @staticmethod
    def _pptx_shape_lines(shape: Any) -> list[str]:
        """Read one shape's text frame or table, recursing into groups.

        Slide shapes are visited in their XML tree order, so the extracted text
        is deterministic for the same deck. A group's children are read in place
        of the group itself; the group frame has no text of its own.
        """
        if isinstance(shape, GroupShape):
            lines: list[str] = []
            for child in shape.shapes:
                lines.extend(FileService._pptx_shape_lines(child))
            return lines
        if getattr(shape, "has_table", False):
            rows: list[str] = []
            for row in shape.table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    rows.append(" | ".join(cells))
            return rows
        if getattr(shape, "has_text_frame", False):
            return [
                paragraph.text.strip()
                for paragraph in shape.text_frame.paragraphs
                if paragraph.text.strip()
            ]
        return []

    @staticmethod
    def _pptx_notes_lines(slide: Any) -> list[str]:
        """Read speaker notes when the slide has a valid notes text frame."""
        try:
            if not slide.has_notes_slide:
                return []
            notes_frame = slide.notes_slide.notes_text_frame
        except Exception:
            return []
        if notes_frame is None:
            return []
        return [
            paragraph.text.strip()
            for paragraph in notes_frame.paragraphs
            if paragraph.text.strip()
        ]

    @staticmethod
    def _pptx_text(source: BinarySource, tracker: ProgressTracker | None = None) -> str:
        """Read slide text frames, tables, grouped shapes, and speaker notes."""
        return FileService._pptx_paged_text(source, tracker)[0]

    @staticmethod
    def _pptx_paged_text(
        source: BinarySource,
        tracker: ProgressTracker | None = None,
    ) -> tuple[str, list[PageSpan]]:
        """Read the deck's text and each slide's character range.

        One slide is one progress unit. The slide count is known once the
        presentation parses; every slide advances the tracker even when it
        contributes no text, and a slide's ``[Slide N]`` marker is emitted only
        when that slide produced content. A slide's span covers its marker and
        its lines, so a chunk that starts mid-slide still knows its slide.
        """
        with open_binary(source) as stream:
            presentation = Presentation(stream)
        slides = list(presentation.slides)
        if tracker is not None:
            tracker.begin(PHASE_PARSING, len(slides), "slide")
        parts: list[str] = []
        spans: list[PageSpan] = []
        offset = 0
        for index, slide in enumerate(slides, start=1):
            lines: list[str] = []
            for shape in slide.shapes:
                lines.extend(FileService._pptx_shape_lines(shape))
            lines.extend(FileService._pptx_notes_lines(slide))
            if lines:
                block = [f"[Slide {index}]", *lines]
                if parts:
                    offset += 1
                length = len("\n".join(block))
                spans.append(PageSpan(offset, offset + length, index, index))
                parts.extend(block)
                offset += length
            if tracker is not None:
                tracker.advance()
        return "\n".join(parts), spans

    @staticmethod
    def _pptx_images(source: BinarySource) -> list[tuple[bytes, str]]:
        """Read embedded PPTX media in package order, mirroring DOCX media."""
        images: list[tuple[bytes, str]] = []
        with open_binary(source) as stream, zipfile.ZipFile(stream) as archive:
            for name in archive.namelist():
                if not name.startswith("ppt/media/"):
                    continue
                suffix = extension(name)
                if suffix not in IMAGE_EXTENSIONS:
                    continue
                mime = {
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".png": "image/png",
                    ".webp": "image/webp",
                }[suffix]
                images.append((archive.read(name), mime))
        return images

    async def _vision_images(
        self,
        images: list[tuple[bytes, str]],
        *,
        default_document_type: str = "docx",
    ) -> tuple[str, str | None, list[str], str, RenderedVisionPrompt]:
        """Extract text, tables, and visual descriptions from document media."""
        rendered = self._vision_prompts["image"]
        texts: list[str] = []
        tables: list[str] = []
        descriptions: list[str] = []
        captions: list[str] = []
        summary: str | None = None
        tags: list[str] = []
        document_type = default_document_type
        for data, mime_type in images[: self.vision_max_pages]:
            if not await self._vision_allowed():
                logger.warning(
                    "Vision extraction stopped: chat usage allowance exhausted"
                )
                break
            vision = await self.vision_extractor.extract(
                data,
                mime_type,
                system_prompt=rendered.system_prompt,
                mode="image",
            )
            await self._record_vision_usage(vision.usage)
            if vision.text.strip():
                texts.append(vision.text.strip())
            tables.extend(table for table in vision.tables if table.strip())
            if vision.description.strip():
                descriptions.append(vision.description.strip())
            if vision.caption.strip():
                captions.append(vision.caption.strip())
            summary = summary or vision.summary or None
            tags.extend(vision.tags)
            document_type = vision.document_type or document_type
        composed = self._compose_vision_text(
            text="\n\n".join(texts),
            tables=tables,
            description="\n\n".join(descriptions),
        )
        return (
            composed or "\n\n".join(captions),
            summary,
            list(dict.fromkeys(tags))[:8],
            document_type,
            rendered,
        )

    async def _extract_document(
        self,
        path: str,
        source: BinarySource,
        *,
        force_vision: bool = False,
    ) -> ExtractedDocument:
        """Extract text; use vision when required or explicitly forced.

        ``source`` is normally a spooled temporary file: PDF, DOCX, PPTX,
        spreadsheet, and thumbnail parsers open it by path. Only plain text
        (which must be decoded whole) and images sent to a vision provider are
        read into memory. ``force_vision`` is used by re-ingest so a text-based
        PDF or DOCX still applies the current prompt. Images are always
        extracted with vision when a provider is configured.
        """
        suffix = extension(path)
        file_name_value = file_name(path)
        if suffix in TEXT_EXTENSIONS:
            text = await self._run_cpu(self._decode_source, source)
            analysis = await self._analyze_text(
                text,
                file_name_value=file_name_value,
                document_type=suffix.lstrip(".") or "text",
            )
            return ExtractedDocument(
                text=text,
                document_type=analysis.document_type,
                extraction_method="text",
                ai_summary=analysis.summary or None,
                ai_tags=analysis.tags,
            )
        if suffix in SPREADSHEET_EXTENSIONS:
            # Keep the extractor's output below the per-file chunk ceiling so a
            # large workbook is visibly truncated instead of failing after a
            # full extraction with too_many_chunks.
            spreadsheet_max_chars = max(
                1,
                min(
                    SPREADSHEET_MAX_TEXT_CHARS,
                    (max(1, self.max_chunks) - 1) * WINDOW_STRIDE_CHARS,
                ),
            )
            text = await self._run_cpu(
                extract_spreadsheet_text,
                source,
                suffix,
                spreadsheet_max_chars,
            )
            if not text.strip():
                raise EmptyContentError()
            analysis = await self._analyze_text(
                text,
                file_name_value=file_name_value,
                document_type="spreadsheet",
            )
            return ExtractedDocument(
                text=text,
                document_type=analysis.document_type or "spreadsheet",
                extraction_method="text",
                ai_summary=analysis.summary or None,
                ai_tags=analysis.tags,
            )
        if suffix == ".pdf":
            text, text_spans = await self._run_cpu(
                self._pdf_paged_text, source, self.progress_tracker
            )
            analysis = await self._analyze_text(
                text,
                file_name_value=file_name_value,
                document_type="pdf",
            )
            needs_vision = (
                force_vision
                or not analysis.has_meaningful_text
                or analysis.use_vision
                or len(text.strip()) < self.pdf_text_threshold
            )
            if needs_vision and self.vision_extractor.configured:
                (
                    vision_text,
                    summary,
                    tags,
                    document_type,
                    rendered,
                    pieces,
                ) = await self._vision_pdf_pages(source)
                stripped, stripped_spans = strip_spans(text, text_spans)
                combined = "\n\n".join(part for part in (stripped, vision_text) if part)
                if not combined:
                    raise EmptyContentError()
                vision_start = len(stripped) + 2 if stripped else 0
                return ExtractedDocument(
                    text=combined,
                    page_spans=(
                        *stripped_spans,
                        *spans_from_pieces(combined, pieces, start=vision_start),
                    ),
                    document_type=document_type or "scanned_pdf",
                    extraction_method="mixed" if text.strip() else "vision",
                    ai_summary=summary or analysis.summary or None,
                    ai_tags=list(dict.fromkeys([*analysis.tags, *tags]))[:8],
                    vision_prompt_sha256=rendered.sha256,
                    vision_prompt_mode=rendered.mode,
                    vision_description_language=rendered.description_language,
                )
            if not text.strip():
                raise EmptyContentError()
            return ExtractedDocument(
                text=text,
                page_spans=tuple(text_spans),
                document_type=analysis.document_type,
                extraction_method="text",
                ai_summary=analysis.summary or None,
                ai_tags=analysis.tags,
            )
        if suffix == ".docx":
            try:
                text, text_spans = await self._run_cpu(
                    self._docx_paged_text, source, self.progress_tracker
                )
            except Exception as exc:
                raise EmptyContentError() from exc
            analysis = await self._analyze_text(
                text,
                file_name_value=file_name_value,
                document_type="docx",
            )
            needs_vision = (
                force_vision or not analysis.has_meaningful_text or analysis.use_vision
            )
            if needs_vision and self.vision_extractor.configured:
                images = await self._run_cpu(self._docx_images, source)
                if images:
                    (
                        vision_text,
                        summary,
                        tags,
                        document_type,
                        rendered,
                    ) = await self._vision_images(images)
                    stripped, stripped_spans = strip_spans(text, text_spans)
                    combined = "\n\n".join(part for part in (stripped, vision_text) if part)
                    if combined:
                        return ExtractedDocument(
                            text=combined,
                            page_spans=tuple(stripped_spans),
                            document_type=document_type or "docx",
                            extraction_method="mixed" if text.strip() else "vision",
                            ai_summary=summary or analysis.summary or None,
                            ai_tags=list(dict.fromkeys([*analysis.tags, *tags]))[:8],
                            vision_prompt_sha256=rendered.sha256,
                            vision_prompt_mode=rendered.mode,
                            vision_description_language=rendered.description_language,
                        )
            if not text.strip():
                raise EmptyContentError()
            return ExtractedDocument(
                text=text,
                page_spans=tuple(text_spans),
                document_type=analysis.document_type,
                extraction_method="text",
                ai_summary=analysis.summary or None,
                ai_tags=analysis.tags,
            )
        if suffix == ".pptx":
            try:
                text, text_spans = await self._run_cpu(
                    self._pptx_paged_text, source, self.progress_tracker
                )
            except Exception as exc:
                raise EmptyContentError() from exc
            analysis = await self._analyze_text(
                text,
                file_name_value=file_name_value,
                document_type="pptx",
            )
            needs_vision = (
                force_vision or not analysis.has_meaningful_text or analysis.use_vision
            )
            if needs_vision and self.vision_extractor.configured:
                images = await self._run_cpu(self._pptx_images, source)
                if images:
                    (
                        vision_text,
                        summary,
                        tags,
                        document_type,
                        rendered,
                    ) = await self._vision_images(
                        images,
                        default_document_type="pptx",
                    )
                    stripped, stripped_spans = strip_spans(text, text_spans)
                    combined = "\n\n".join(part for part in (stripped, vision_text) if part)
                    if combined:
                        return ExtractedDocument(
                            text=combined,
                            page_spans=tuple(stripped_spans),
                            document_type=document_type or "pptx",
                            extraction_method="mixed" if text.strip() else "vision",
                            ai_summary=summary or analysis.summary or None,
                            ai_tags=list(dict.fromkeys([*analysis.tags, *tags]))[:8],
                            vision_prompt_sha256=rendered.sha256,
                            vision_prompt_mode=rendered.mode,
                            vision_description_language=rendered.description_language,
                        )
            if not text.strip():
                raise EmptyContentError()
            return ExtractedDocument(
                text=text,
                page_spans=tuple(text_spans),
                document_type=analysis.document_type,
                extraction_method="text",
                ai_summary=analysis.summary or None,
                ai_tags=analysis.tags,
            )
        if suffix in IMAGE_EXTENSIONS:
            if not self.vision_extractor.configured:
                # Local-first uploads must not depend on a vision provider. The
                # filename still gives the image a useful searchable caption.
                stem = file_name_value.rsplit(".", 1)[0]
                label = " ".join(stem.replace("_", " ").replace("-", " ").split())
                return ExtractedDocument(
                    text=f"{label or 'Untitled'} image",
                    document_type="image",
                    extraction_method="filename",
                    ai_summary=None,
                    ai_tags=[],
                )
            rendered = self._vision_prompts["image"]
            # The provider receives the image inline, so it is read whole here.
            image_bytes = await self._run_cpu(read_binary, source)
            vision = await self.vision_extractor.extract(
                image_bytes,
                {
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".png": "image/png",
                    ".webp": "image/webp",
                }[suffix],
                system_prompt=rendered.system_prompt,
                mode="image",
            )
            text = self._compose_vision_text(
                text=vision.text,
                tables=vision.tables,
                description=vision.description,
            ) or vision.caption.strip()
            if not text:
                raise EmptyContentError()
            return ExtractedDocument(
                text=text,
                document_type=vision.document_type or "image",
                extraction_method="vision",
                ai_summary=vision.summary or None,
                ai_tags=vision.tags,
                vision_prompt_sha256=rendered.sha256,
                vision_prompt_mode=rendered.mode,
                vision_description_language=rendered.description_language,
            )
        raise UnsupportedFileTypeError(suffix)

    async def _ensure_folder_chain(self, directory: str) -> FolderModel | None:
        """Create every missing folder in ``directory`` and return the leaf folder."""
        folder, _created = await ensure_folder_chain(
            directory,
            user_id=self.user_id,
            folder_repository=self.folder_repository,
            file_repository=self.file_repository,
        )
        return folder

    async def _ensure_parent_folder(self, path: str) -> int | None:
        folder = await self._ensure_folder_chain(parent_directory(path))
        return folder.id if folder is not None else None

    def _chunk_progress_callback(self) -> Callable[[int, int], None] | None:
        """Adapt the shared tracker to ``chunk_text``'s thread callback.

        The chunker runs in the extraction pool. The tracker is lock-protected
        and performs no I/O, so reporting from that thread is safe.
        """
        tracker = self.progress_tracker
        if tracker is None:
            return None

        def report(done: int, total: int) -> None:
            if done == 0:
                tracker.begin(PHASE_CHUNKING, total, "chunk")
            else:
                tracker.advance_to(done)

        return report

    async def _ingest(
        self,
        *,
        path: str,
        original: BinarySource | None,
        size_bytes: int,
        content_hash: str,
        text: str,
        mime_type: str,
        storage_key: str | None,
        storage_backend: str | None,
        occurred_at: datetime | None,
        ai_summary: str | None = None,
        ai_tags: list[str] | None = None,
        document_type: str = "text",
        extraction_method: str = "text",
        vision_prompt_sha256: str | None = None,
        vision_prompt_mode: str | None = None,
        vision_description_language: str | None = None,
        publish: bool = True,
        progress: IngestProgressProtocol | None = None,
        checkpoint: IngestCheckpoint | None = None,
        page_spans: Sequence[PageSpan] = (),
        page_index_version: int | None = PAGE_INDEX_VERSION,
        file_id: int | None = None,
        staging_token: str | None = None,
        text_is_original: bool = True,
    ) -> FileSchema:
        """Chunk, stage or publish a file version, and index its chunks.

        ``original`` is the stored original as a spooled file (or a small
        buffer) for the thumbnail renderer; ``None`` means "render from the
        stored object only if no reusable thumbnail exists", which a copy uses.
        ``size_bytes``/``content_hash`` describe the stored original.

        The synchronous API keeps ``publish=True``: old rows stop being current
        before the new version is inserted. The durable worker passes
        ``publish=False`` so a crash or embedding failure never exposes a
        partial file; ``publish_pending`` flips the staged rows visible once
        the job succeeds.

        ``file_id`` (a text job's reserved id) is checked first: a row an
        earlier attempt of the same job staged and never published is
        replaced, while a row already published means the job's version
        exists, and ``ReservedFileAlreadyPublishedError`` ends the retry
        without publishing its text a second time.
        """
        if file_id is not None:
            await self._claim_reserved_id(file_id)
        drafts = await self._run_cpu(
            chunk_with_pages,
            text,
            page_spans,
            on_progress=self._chunk_progress_callback(),
        )
        if not drafts:
            raise EmptyContentError()
        if len(drafts) > self.max_chunks:
            raise TooManyChunksError(len(drafts), self.max_chunks)
        if not text_is_original:
            # The text was rebuilt from another version's chunks, so offsets
            # into it are not offsets into this version's stored original;
            # the range backfill places these chunks in the original later.
            drafts = [
                draft.model_copy(update={"char_start": None, "char_end": None})
                for draft in drafts
            ]
        if progress is not None:
            await progress.chunked(len(drafts))

        existing = await self.file_repository.get_current_by_path(path)
        if await self.folder_repository.get_by_path(path) is not None:
            raise TreePathConflictError(path)

        if publish and existing is not None:
            await self.file_repository.mark_not_current(existing)
            await self.chunk_repository.mark_source_not_current(SOURCE_FILE, existing.id)

        timestamp = occurred_at or utcnow()
        try:
            resolved_backend = (
                self.storage.backend_name(storage_backend) if storage_key is not None else None
            )
        except StorageError as exc:
            raise FileStorageUnavailableError() from exc
        file = await self.file_repository.add(
            FileModel(
                **({"id": file_id} if file_id is not None else {}),
                user_id=self.user_id,
                raw_file_path=path,
                file_name=file_name(path),
                extension=extension(path),
                mime_type=mime_type,
                size_bytes=size_bytes,
                content_hash=content_hash,
                storage_key=storage_key,
                storage_backend=resolved_backend,
                ai_summary=ai_summary,
                ai_tags=ai_tags or [],
                document_type=document_type,
                extraction_method=extraction_method,
                vision_prompt_sha256=vision_prompt_sha256,
                vision_prompt_mode=vision_prompt_mode,
                vision_description_language=vision_description_language,
                version=existing.version + 1 if existing is not None else 1,
                supersedes_file_id=existing.id if existing is not None else None,
                is_current=publish,
                staging_token=None if publish else (staging_token or str(uuid4())),
                total_chunks=len(drafts),
                chunk_profile=WINDOW_SHAPE,
                page_index_version=page_index_version,
                created_at=timestamp,
                updated_at=timestamp,
            )
        )

        await self._ensure_parent_folder(path)
        thumbnail = await self._create_thumbnail(file, original)

        if checkpoint is not None:
            await checkpoint()
        if progress is not None:
            await progress.file_created(file.id)
        contexts = await self._chunk_contexts(path, drafts, progress)
        if contexts is not None and checkpoint is not None:
            # Context generation can take minutes; do not hold the staged
            # file's transaction open across it any longer than needed.
            await checkpoint()
        await self.indexer.index_chunks(
            source_kind=SOURCE_FILE,
            source_id=file.id,
            drafts=drafts,
            is_current=publish,
            progress=progress.embedded if progress is not None else None,
            checkpoint=checkpoint,
            contexts=contexts,
        )
        if publish:
            await self._bump_index_version()
        return self._to_schema(file, thumbnail)

    async def _chunk_contexts(
        self,
        path: str,
        drafts: Sequence[ChunkDraft],
        progress: IngestProgressProtocol | None,
    ) -> list[str | None] | None:
        """Generate contextual-retrieval contexts when this service has them.

        Only the durable worker's file service carries a contextualizer, so
        request-path writes (text, Markdown updates, copies) index plain text
        and are left for ``apsor-archive recontextualize``.
        """
        contextualizer = self.contextualizer
        if contextualizer is None or not contextualizer.configured:
            return None
        result = await contextualizer.contextualize(
            path,
            [draft.content for draft in drafts],
            progress=progress.contextualized if progress is not None else None,
        )
        if result.generated == 0:
            return None
        return result.contexts

    async def _create_thumbnail(
        self,
        file: FileModel,
        source: BinarySource | None,
    ) -> ThumbnailMeta | None:
        """Render or reuse the thumbnail for a freshly inserted file version.

        A thumbnail is decorative: any render failure is recorded as a
        ``failed`` row and never fails the ingestion. The row is written in the
        same transaction as the file, so a discarded staged file drops it too.
        """
        repository = self.thumbnail_repository
        if repository is None or not is_thumbnail_candidate(file.extension):
            return None
        reusable = await repository.find_reusable(
            content_hash=file.content_hash,
            extension=file.extension,
            generator_version=min_ready_version_for(file.extension),
            exclude_file_id=file.id,
        )
        if reusable is not None and await repository.clone(
            source_file_id=reusable,
            target_file_id=file.id,
        ):
            return (await repository.meta_for([file.id])).get(file.id)
        if source is None:
            return await self._render_thumbnail_from_storage(file, decorative=True)
        return await self._render_and_store_thumbnail(file, source)

    async def _render_thumbnail_from_storage(
        self,
        file: FileModel,
        *,
        decorative: bool = False,
    ) -> ThumbnailMeta | None:
        """Spool the stored original to a temporary file and render from it.

        A missing original is recorded as a failure. With ``decorative`` (a
        copy that just wrote the object), an unavailable backend only skips the
        thumbnail; otherwise it propagates so the backfill retries later.
        """
        if not file.storage_key:
            return None
        try:
            async with self.spool_original(
                file.storage_key,
                backend=file.storage_backend,
                file_id=file.id,
                suffix=file.extension,
            ) as spooled:
                return await self._render_and_store_thumbnail(file, spooled.path)
        except FileContentUnavailableError:
            await self._store_thumbnail_failure(file.id, "original_missing")
            return None
        except FileStorageUnavailableError:
            if not decorative:
                raise
            logger.warning("Thumbnail skipped for file_id=%s: storage unavailable", file.id)
            return None

    async def _render_and_store_thumbnail(
        self,
        file: FileModel,
        source: BinarySource,
    ) -> ThumbnailMeta | None:
        repository = self.thumbnail_repository
        if repository is None:
            return None
        try:
            rendered = await self._run_cpu(self.thumbnail_renderer, source, file.extension)
        except asyncio.CancelledError:
            raise
        except ThumbnailRenderError as exc:
            await self._store_thumbnail_failure(file.id, exc.code)
            return None
        except Exception:
            logger.warning("Thumbnail render failed for file_id=%s", file.id, exc_info=True)
            await self._store_thumbnail_failure(file.id, "render_failed")
            return None
        if rendered is None:
            await repository.upsert(
                file_id=file.id,
                status=THUMBNAIL_STATUS_NONE,
                data=None,
                width=None,
                height=None,
                sha256=None,
                generator_version=THUMBNAIL_GENERATOR_VERSION,
                error_code=None,
            )
            return None
        digest = hashlib.sha256(rendered.data).hexdigest()
        await repository.upsert(
            file_id=file.id,
            status=THUMBNAIL_STATUS_READY,
            data=rendered.data,
            width=rendered.width,
            height=rendered.height,
            sha256=digest,
            generator_version=THUMBNAIL_GENERATOR_VERSION,
            error_code=None,
        )
        return ThumbnailMeta(
            file_id=file.id,
            width=rendered.width,
            height=rendered.height,
            sha256=digest,
        )

    async def _store_thumbnail_failure(self, file_id: int, code: str) -> None:
        if self.thumbnail_repository is None:
            return
        await self.thumbnail_repository.upsert(
            file_id=file_id,
            status=THUMBNAIL_STATUS_FAILED,
            data=None,
            width=None,
            height=None,
            sha256=None,
            generator_version=THUMBNAIL_GENERATOR_VERSION,
            error_code=code[:64],
        )

    async def backfill_thumbnail(self, file_id: int) -> bool:
        """Create or refresh one file's thumbnail; returns whether work ran.

        Used by the worker backfill for files ingested before thumbnails
        existed. A missing original is recorded as a failure so the backfill
        stops retrying it after the attempt limit.
        """
        if self.thumbnail_repository is None:
            return False
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.deleted_at is not None or not file.storage_key:
            return False
        if not is_thumbnail_candidate(file.extension):
            return False
        reusable = await self.thumbnail_repository.find_reusable(
            content_hash=file.content_hash,
            extension=file.extension,
            generator_version=min_ready_version_for(file.extension),
            exclude_file_id=file.id,
        )
        if reusable is not None and await self.thumbnail_repository.clone(
            source_file_id=reusable,
            target_file_id=file.id,
        ):
            return True
        await self._render_thumbnail_from_storage(file)
        return True

    async def read_thumbnail(self, file_id: int) -> ThumbnailBytes:
        """Return one file's ready WebP thumbnail bytes and hash."""
        file = await self.file_repository.get_by_id(file_id)
        if file is None:
            raise await self._missing_file(file_id)
        if self.thumbnail_repository is None:
            raise FileThumbnailNotFoundError(file_id)
        thumbnail = await self.thumbnail_repository.get_ready(file_id)
        if thumbnail is None:
            raise FileThumbnailNotFoundError(file_id)
        return thumbnail

    async def ingest_extracted(
        self,
        *,
        path: str,
        original: SpooledFile,
        extracted: ExtractedDocument,
        mime_type: str,
        storage_key: str | None,
        storage_backend: str | None = None,
        occurred_at: datetime | None,
        publish: bool = True,
        progress: IngestProgressProtocol | None = None,
        checkpoint: IngestCheckpoint | None = None,
        file_id: int | None = None,
        staging_token: str | None = None,
    ) -> FileSchema:
        """Persist an already-extracted document through the shared pipeline.

        ``file_id`` is the id a text job reserved for this version; the row is
        inserted with it so a reader that already holds the id keeps it.
        ``staging_token`` marks a
        staged (``publish=False``) row as this attempt's own.
        """
        return await self._ingest(
            path=path,
            original=original.path,
            size_bytes=original.size,
            content_hash=original.sha256,
            text=extracted.text,
            mime_type=mime_type,
            storage_key=storage_key,
            storage_backend=storage_backend,
            occurred_at=occurred_at,
            ai_summary=extracted.ai_summary,
            ai_tags=extracted.ai_tags,
            document_type=extracted.document_type,
            extraction_method=extracted.extraction_method,
            vision_prompt_sha256=extracted.vision_prompt_sha256,
            vision_prompt_mode=extracted.vision_prompt_mode,
            vision_description_language=extracted.vision_description_language,
            publish=publish,
            progress=progress,
            checkpoint=checkpoint,
            page_spans=extracted.page_spans,
            file_id=file_id,
            staging_token=staging_token,
        )

    async def publish_pending(
        self,
        file_id: int,
        *,
        expected_current_file_id: int | None = None,
        staging_token: str | None = None,
        expected_base: PublishBase | None = None,
    ) -> FileSchema:
        """Make a staged file version and its chunks current at once.

        ``expected_base`` is the move fence of an upload or text job: the
        current file at the path when the job was enqueued (``None`` inside
        it when the path was free). If another file is current there now (one
        was moved onto the path) or the expected one is gone (it was moved
        away), publication fails with ``ingest_target_changed``: the job's
        version never hides a moved file, and a moved file never silently
        loses its edit.

        ``expected_current_file_id`` is the re-ingest race guard: if a newer
        upload became current while the job was running, publication fails with
        ``ingest_source_stale`` and the newer file stays current. With
        ``staging_token`` only the row that attempt staged is published: a row
        another attempt staged, or one already published, is refused.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None:
            raise FileRecordNotFoundError(file_id)
        if staging_token is not None and file.staging_token != staging_token:
            raise FileRecordNotFoundError(file_id)
        if file.is_current:
            return await self._file_schema(file)

        existing = await self.file_repository.get_current_by_path_for_update(
            file.raw_file_path
        )
        if expected_current_file_id is not None and (
            existing is None or existing.id != expected_current_file_id
        ):
            raise IngestSourceStaleError(expected_current_file_id)
        if expected_base is not None and (
            existing.id if existing is not None else None
        ) != expected_base.file_id:
            raise IngestTargetChangedError(file.raw_file_path)
        if existing is not None and existing.id != file.id:
            await self.file_repository.mark_not_current(existing)
            await self.chunk_repository.mark_source_not_current(SOURCE_FILE, existing.id)

        await self._ensure_parent_folder(file.raw_file_path)
        now = utcnow()
        file.is_current = True
        file.staging_token = None
        file.updated_at = now
        await self.chunk_repository.mark_source_current(SOURCE_FILE, file.id)
        await self.file_repository.flush()
        await self._bump_index_version()
        return await self._file_schema(file)

    async def discard_pending(self, file_id: int, *, staging_token: str | None = None) -> bool:
        """Delete a staged, never-published file and its chunks after a failed job.

        Returns true only when a staged row was removed. Only a row that still
        carries a staging token is a candidate: a published version (current
        or superseded by a newer one) never is, so a late worker error or a
        retry cannot erase a version anyone could see. With ``staging_token``
        the row must also be that attempt's own.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.is_current or file.staging_token is None:
            return False
        if staging_token is not None and file.staging_token != staging_token:
            return False
        await self.chunk_repository.delete_source(SOURCE_FILE, file.id)
        await self.file_repository.delete(file)
        return True

    async def _claim_reserved_id(self, file_id: int) -> None:
        """Make a text job's reserved id free for this attempt's staged row.

        The id was reserved for exactly one job, so a row under it was written
        by an earlier attempt of the same job. A row still staged was never
        published and is replaced; a published one means the job is done.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None:
            return
        if file.staging_token is None:
            raise ReservedFileAlreadyPublishedError(file_id)
        if self.ingest_job_repository is not None:
            await self.ingest_job_repository.detach_file(file_id)
        await self.chunk_repository.delete_source(SOURCE_FILE, file.id)
        await self.file_repository.delete(file)
        await self.file_repository.flush()

    @staticmethod
    def _reingest_source(file: FileModel) -> ReingestSource:
        if file.storage_key is None:  # pragma: no cover - callers validate first
            raise FileContentUnavailableError(file.id)
        return ReingestSource(
            file_id=file.id,
            path=file.raw_file_path,
            file_name=file.file_name,
            extension=file.extension,
            mime_type=file.mime_type,
            size_bytes=file.size_bytes,
            content_hash=file.content_hash,
            storage_key=file.storage_key,
            storage_backend=file.storage_backend,
            created_at=file.created_at,
            version=file.version,
        )

    @staticmethod
    def _require_visionable_source(file: FileModel) -> None:
        if vision_mode_for_extension(file.raw_file_path) is None:
            raise UnsupportedFileTypeError(file.extension)

    async def get_reingest_source(
        self,
        file_id: int,
        *,
        expected_version: int,
    ) -> ReingestSource:
        """Lock and validate a current file that can be re-ingested."""
        file = await self.file_repository.get_current_for_update(file_id)
        if file is None or file.deleted_at is not None or not file.is_current:
            raise FileRecordNotFoundError(file_id)
        if file.version != expected_version:
            raise FileVersionConflictError(file_id, expected_version, file.version)
        if file.storage_key is None:
            raise FileContentUnavailableError(file_id)
        self._require_visionable_source(file)
        if not self.vision_extractor.configured:
            raise AiNotConfiguredError()
        return self._reingest_source(file)

    async def get_reingest_source_by_file_id(
        self,
        file_id: int,
        *,
        expected_path: str | None = None,
        require_vision: bool = True,
    ) -> ReingestSource:
        """Re-validate a re-ingest source when the worker processes the job.

        ``require_vision=False`` is the page re-index: it extracts like a fresh
        upload, so a missing vision provider is not an error by itself.
        """
        file = await self.file_repository.get_current_for_update(file_id)
        if (
            file is None
            or file.deleted_at is not None
            or not file.is_current
            or file.storage_key is None
            or (expected_path is not None and file.raw_file_path != expected_path)
            or vision_mode_for_extension(file.raw_file_path) is None
        ):
            raise IngestSourceStaleError(file_id)
        if require_vision and not self.vision_extractor.configured:
            raise AiNotConfiguredError()
        return self._reingest_source(file)

    def spool_reingest_source(
        self,
        source: ReingestSource,
    ) -> AbstractAsyncContextManager[SpooledFile]:
        """Spool the shared source original without owning or deleting it."""
        return self.spool_original(
            source.storage_key,
            backend=source.storage_backend,
            file_id=source.file_id,
            suffix=source.extension,
        )

    async def extract_upload(
        self,
        *,
        path: str,
        source: BinarySource,
        force_vision: bool = False,
    ) -> ExtractedDocument:
        """Validate and extract one uploaded document for a queued job."""
        normalized = self._normalized_path(path)
        suffix = extension(normalized)
        if suffix not in ALLOWED_EXTENSIONS:
            raise UnsupportedFileTypeError(suffix)
        size = await self._run_cpu(source_size, source)
        if size > self.max_upload_bytes:
            raise FileTooLargeError(size, self.max_upload_bytes)
        return await self._extract_document(normalized, source, force_vision=force_vision)

    async def prepare_job_document(
        self,
        *,
        source_kind: str,
        path: str,
        source: BinarySource,
        force_vision: bool = False,
    ) -> ExtractedDocument:
        """Extract the payload referenced by a durable ingestion job."""
        if source_kind == "text":
            text = await self._run_cpu(self._decode_source, source)
            return ExtractedDocument(
                text=text,
                document_type=extension(path).lstrip(".") or "text",
                extraction_method="text",
                ai_summary=None,
                ai_tags=[],
            )
        return await self.extract_upload(path=path, source=source, force_vision=force_vision)

    async def ingest_text(
        self,
        *,
        path: str,
        content: str,
        occurred_at: datetime | None = None,
    ) -> FileSchema:
        """Create or version a text file and index it."""
        normalized = self._normalized_path(path)
        encoded = content.encode("utf-8")
        if len(encoded) > self.max_text_bytes:
            raise FileTooLargeError(len(encoded), self.max_text_bytes)
        mime_type = mimetypes.guess_type(normalized)[0] or "text/plain"
        storage_key, storage_backend = await self.store_new_original(
            encoded,
            suffix=extension(normalized),
        )
        try:
            return await self._ingest(
                path=normalized,
                original=encoded,
                size_bytes=len(encoded),
                content_hash=hashlib.sha256(encoded).hexdigest(),
                text=content,
                mime_type=mime_type,
                storage_key=storage_key,
                storage_backend=storage_backend,
                occurred_at=occurred_at,
                document_type=extension(normalized).lstrip(".") or "text",
                extraction_method="text",
            )
        except Exception:
            await self._storage_delete_quietly(storage_key, backend=storage_backend)
            raise

    async def update_markdown_content(
        self,
        file_id: int,
        *,
        content: str,
        expected_version: int,
    ) -> FileSchema:
        """Update an existing Markdown file as a new version.

        The previous version and its raw bytes are kept.
        """
        file = await self._require_current_file_for_update(file_id)
        if file.extension not in MARKDOWN_EXTENSIONS:
            raise UnsupportedFileTypeError(file.extension)
        if file.version != expected_version:
            raise FileVersionConflictError(file_id, expected_version, file.version)

        encoded_content = content.encode("utf-8")
        if len(encoded_content) > self.max_text_bytes:
            raise FileTooLargeError(len(encoded_content), self.max_text_bytes)

        storage_key = self._new_storage_key(file.extension)
        await self._storage_save(storage_key, encoded_content)
        mime_type = file.mime_type if file.mime_type.startswith("text/") else "text/markdown"
        try:
            return await self._ingest(
                path=file.raw_file_path,
                original=encoded_content,
                size_bytes=len(encoded_content),
                content_hash=hashlib.sha256(encoded_content).hexdigest(),
                text=content,
                mime_type=mime_type,
                storage_key=storage_key,
                storage_backend=self.storage.default_backend,
                occurred_at=None,
                ai_summary=file.ai_summary,
                ai_tags=list(file.ai_tags),
                document_type=file.document_type,
                extraction_method="text",
            )
        except Exception:
            await self._storage_delete_quietly(
                storage_key,
                backend=self.storage.default_backend,
            )
            raise

    async def ingest_upload(
        self,
        *,
        path: str,
        chunks: AsyncIterator[bytes],
        content_type: str | None,
        occurred_at: datetime | None = None,
    ) -> FileSchema:
        """Create or version an uploaded file and index its extracted text.

        The upload is streamed to a temporary file under the upload limit (the
        first chunk past it fails with ``file_too_large``), extracted from that
        file, and then streamed into storage. The original is never held in
        memory as a whole.
        """
        normalized = self._normalized_path(path)
        suffix = extension(normalized)
        if suffix not in ALLOWED_EXTENSIONS:
            raise UnsupportedFileTypeError(suffix)
        try:
            async with spool_stream(
                chunks,
                suffix=suffix,
                limit=self.max_upload_bytes,
            ) as spooled:
                return await self._ingest_spooled_upload(
                    normalized,
                    spooled,
                    content_type=content_type,
                    occurred_at=occurred_at,
                )
        except StreamLimitExceeded as exc:
            raise FileTooLargeError(exc.seen, self.max_upload_bytes) from None

    async def _ingest_spooled_upload(
        self,
        normalized: str,
        spooled: SpooledFile,
        *,
        content_type: str | None,
        occurred_at: datetime | None,
    ) -> FileSchema:
        suffix = extension(normalized)
        extracted = await self._extract_document(normalized, spooled.path)
        mime_type = (
            content_type or mimetypes.guess_type(normalized)[0] or "application/octet-stream"
        )
        storage_key = self._new_storage_key(suffix)
        saved = await self._storage_save_stream(storage_key, file_chunks(spooled.path))
        try:
            return await self._ingest(
                path=normalized,
                original=spooled.path,
                size_bytes=saved.size,
                content_hash=saved.sha256,
                text=extracted.text,
                mime_type=mime_type,
                storage_key=storage_key,
                storage_backend=self.storage.default_backend,
                occurred_at=occurred_at,
                ai_summary=extracted.ai_summary,
                ai_tags=extracted.ai_tags,
                document_type=extracted.document_type,
                extraction_method=extracted.extraction_method,
                vision_prompt_sha256=extracted.vision_prompt_sha256,
                vision_prompt_mode=extracted.vision_prompt_mode,
                vision_description_language=extracted.vision_description_language,
                page_spans=extracted.page_spans,
            )
        except Exception:
            await self._storage_delete_quietly(
                storage_key,
                backend=self.storage.default_backend,
            )
            raise

    async def create_folder(self, path: str) -> DirectorySchema:
        """Create one folder plus missing ancestors, idempotently."""
        normalized = self._normalized_directory(path)
        occupied_file = await self.file_repository.get_current_by_path(normalized)
        if occupied_file is not None:
            raise TreePathConflictError(normalized)
        existing = await self.folder_repository.get_by_path(normalized)
        if existing is not None:
            return self._directory_schema(existing)

        folder = await self._ensure_folder_chain(normalized)
        if folder is None:  # pragma: no cover - the root path is rejected above
            raise InvalidPathError("A folder path must include a folder name.")
        await self._bump_index_version()
        return self._directory_schema(folder)

    async def rename_folder(self, path: str, *, new_name: str) -> FolderMutationSchema:
        """Rename one folder in place while keeping its whole subtree intact."""
        source_path = self._normalized_directory(path)
        name = new_name.strip()
        # Reject a slash first, otherwise the joined target would be normalized
        # into a valid multi-segment move. Empty names, ".", "..", control
        # characters, and an over-long path are rejected by the normalizer.
        if not name or "/" in name or "\\" in name:
            raise InvalidPathError("A renamed folder must use a single non-empty folder name.")
        parent = parent_directory(source_path)
        target = "/" + name if parent == "/" else f"{parent}/{name}"
        target_path = self._normalized_directory(target)
        return await self._relocate_folder(source_path, target_path)

    async def lock_tree_for_move(self) -> None:
        """Hold the owner's file-tree lock exclusive until the transaction ends.

        A move takes it before any row lock; see :meth:`refuse_busy_move`.
        If an enqueue holds it longer than ``MOVE_TREE_LOCK_TIMEOUT_SECONDS``
        (a large copy into the archive), the move is ``move_busy``.
        """
        jobs = self.ingest_job_repository
        if jobs is None:
            return
        if not await jobs.try_lock_tree_exclusive(timeout_seconds=MOVE_TREE_LOCK_TIMEOUT_SECONDS):
            raise MoveBusyError(())

    async def refuse_busy_move(
        self,
        *,
        files: Sequence[str] = (),
        folders: Sequence[str] = (),
        lock: bool = True,
    ) -> None:
        """Refuse a move while an ingestion job is queued or running for its paths.

        ``files`` are exact paths (a moved file's old and new path); ``folders``
        cover a folder and everything inside it. With ``lock`` the owner's
        file-tree lock is taken exclusive first and held until the transaction
        ends: every enqueue holds it shared, so no job can be queued for these
        paths while the move runs, and the check sees every job queued before.
        Take it before any row lock (the enqueue paths take it first too).
        """
        jobs = self.ingest_job_repository
        if jobs is None:
            return
        if lock:
            await self.lock_tree_for_move()
        busy = await jobs.active_paths(
            exact=list(files),
            under=list(folders),
            limit=MOVE_BUSY_PATHS_LIMIT,
        )
        if busy:
            raise MoveBusyError(tuple(busy))

    async def move_folder(self, path: str, *, target_path: str) -> FolderMutationSchema:
        """Move one folder subtree to a complete destination path."""
        source_path = self._normalized_directory(path)
        target = self._normalized_directory(target_path)
        return await self._relocate_folder(source_path, target)

    async def copy_folder(self, path: str, *, target_path: str) -> FolderMutationSchema:
        """Copy one folder subtree without recomputing chunks or embeddings."""
        source_path = self._normalized_directory(path)
        target = self._normalized_directory(target_path)
        source = await self.folder_repository.get_by_path(source_path)
        if source is None:
            raise PathNotFoundError(source_path)
        if target == source_path or target.startswith(f"{source_path}/"):
            raise InvalidPathError("A folder cannot be copied into itself or its own subtree.")
        if await self._target_is_occupied(target):
            raise TreePathConflictError(target)
        return await self._copy_folder_tree(source, target)

    async def _relocate_folder(
        self,
        source_path: str,
        target_path: str,
    ) -> FolderMutationSchema:
        """Rename/move: update the whole folder subtree and current file paths."""
        source = await self.folder_repository.get_by_path(source_path)
        if source is None:
            raise PathNotFoundError(source_path)
        # A system folder keeps its canonical path: never renamed or moved.
        refuse_system_folders([(source.path, source.system_role)])
        if target_path == source_path:
            return FolderMutationSchema(
                folder=self._directory_schema(source),
                affected_folders=0,
                affected_files=0,
            )
        if target_path.startswith(f"{source_path}/"):
            raise InvalidPathError("A folder cannot be moved into itself or its own subtree.")
        if await self._target_is_occupied(target_path):
            raise TreePathConflictError(target_path)
        # Before the row locks: no job may write inside either subtree.
        await self.refuse_busy_move(folders=[source_path, target_path])

        # Files lock first, then folders. Delete, rename, move, and copy all use
        # this order so concurrent subtree operations cannot form a lock cycle.
        files = await self.file_repository.list_current_for_update(
            file_ids=[],
            folder_paths=[source_path],
        )
        folders = await self.folder_repository.list_for_update([source_path])
        if not any(folder.id == source.id for folder in folders):
            raise PathNotFoundError(source_path)
        refuse_system_folders((folder.path, folder.system_role) for folder in folders)

        target_parent = await self._ensure_folder_chain(parent_directory(target_path))

        # Resolve and validate every new path before mutating any row so an
        # over-long descendant fails without a partially renamed subtree.
        folder_updates: list[tuple[FolderModel, str]] = []
        for folder in sorted(folders, key=lambda item: item.depth):
            new_path = f"{target_path}{folder.path[len(source_path):]}"
            self._check_path_length(new_path)
            folder_updates.append((folder, new_path))
        file_updates: list[tuple[FileModel, str]] = []
        for file in files:
            new_path = f"{target_path}{file.raw_file_path[len(source_path):]}"
            self._check_path_length(new_path)
            file_updates.append((file, new_path))

        now = utcnow()
        for folder, new_path in folder_updates:
            folder.path = new_path
            folder.depth = len(path_segments(new_path))
            folder.updated_at = now
            if folder.id == source.id:
                folder.parent_id = target_parent.id if target_parent is not None else None
                folder.name = file_name(target_path)
        for file, new_path in file_updates:
            # A relocation never versions a file, so the id, chunks, embeddings,
            # and storage key stay attached to the same current row.
            file.raw_file_path = new_path
            file.updated_at = now

        try:
            await self.file_repository.flush()
        except IntegrityError as exc:
            raise TreePathConflictError(target_path) from exc

        await self._bump_index_version()
        return FolderMutationSchema(
            folder=self._directory_schema(source),
            affected_folders=len(folders),
            affected_files=len(files),
        )

    async def _copy_folder_tree(
        self,
        source: FolderModel,
        target_path: str,
    ) -> FolderMutationSchema:
        """Copy folders, files, originals, chunks, and ngrams without re-embedding."""
        files = await self.file_repository.list_current_for_update(
            file_ids=[],
            folder_paths=[source.path],
        )
        folders = await self.folder_repository.list_for_update([source.path])
        if not any(folder.id == source.id for folder in folders):
            raise PathNotFoundError(source.path)

        # Enforce the copy envelope before creating any target folder or writing
        # any original, so an oversized request leaves no partial copy behind.
        total_bytes = sum(file.size_bytes for file in files)
        if len(files) > FOLDER_COPY_MAX_FILES or total_bytes > FOLDER_COPY_MAX_BYTES:
            raise FolderCopyTooLargeError(len(files), total_bytes)

        folder_map: dict[int, FolderModel] = {}
        created_keys: list[tuple[str, str]] = []
        try:
            target_parent = await self._ensure_folder_chain(parent_directory(target_path))
            for old_folder in sorted(folders, key=lambda item: item.depth):
                new_path = f"{target_path}{old_folder.path[len(source.path):]}"
                self._check_path_length(new_path)
                if old_folder.id == source.id:
                    parent = target_parent
                else:
                    parent_id = old_folder.parent_id
                    parent = folder_map[parent_id] if parent_id is not None else None
                    if parent is None:
                        raise InvalidPathError("The source folder tree is incomplete.")
                new_folder = await self.folder_repository.add(
                    FolderModel(
                        user_id=self.user_id,
                        parent_id=parent.id if parent is not None else None,
                        path=new_path,
                        name=file_name(new_path),
                        depth=len(path_segments(new_path)),
                    )
                )
                folder_map[old_folder.id] = new_folder

            # Sorting by path keeps row insertion order deterministic even
            # though the source rows arrive in database order.
            for old_file in sorted(files, key=lambda item: item.raw_file_path):
                new_path = f"{target_path}{old_file.raw_file_path[len(source.path):]}"
                self._check_path_length(new_path)
                if old_file.storage_key is not None:
                    # Stream the original into its copy one chunk at a time.
                    source_stream = await self._storage_open(
                        old_file.storage_key,
                        backend=old_file.storage_backend,
                        file_id=old_file.id,
                    )
                    new_key = self._new_storage_key(old_file.extension)
                    new_backend = self.storage.default_backend
                    try:
                        saved = await self._storage_save_stream(new_key, source_stream)
                    finally:
                        await source_stream.aclose()
                else:
                    # Legacy text-only rows have no original; promote the merged
                    # chunks into a real stored original for the copy.
                    chunks = await self.chunk_repository.get_source_chunks(
                        SOURCE_FILE,
                        old_file.id,
                    )
                    text = self._merge_chunk_contents(chunks, old_file.chunk_profile)
                    if not text:
                        raise EmptyContentError()
                    new_key = self._new_storage_key(old_file.extension)
                    new_backend = self.storage.default_backend
                    saved = await self._storage_save_stream(
                        new_key,
                        iterate_bytes(text.encode("utf-8")),
                    )
                created_keys.append((new_key, new_backend))
                new_file = await self.file_repository.add(
                    FileModel(
                        user_id=self.user_id,
                        raw_file_path=new_path,
                        file_name=old_file.file_name,
                        extension=old_file.extension,
                        mime_type=old_file.mime_type,
                        size_bytes=saved.size,
                        content_hash=saved.sha256,
                        storage_key=new_key,
                        storage_backend=new_backend,
                        ai_summary=old_file.ai_summary,
                        ai_tags=list(old_file.ai_tags),
                        document_type=old_file.document_type,
                        extraction_method=old_file.extraction_method,
                        vision_prompt_sha256=old_file.vision_prompt_sha256,
                        vision_prompt_mode=old_file.vision_prompt_mode,
                        vision_description_language=old_file.vision_description_language,
                        version=1,
                        supersedes_file_id=None,
                        is_current=True,
                        total_chunks=0,
                        chunk_profile=old_file.chunk_profile,
                        page_index_version=old_file.page_index_version,
                    )
                )
                cloned = await self.chunk_repository.clone_current_source(
                    source_id=old_file.id,
                    target_id=new_file.id,
                )
                new_file.total_chunks = cloned
                if self.thumbnail_repository is not None:
                    await self.thumbnail_repository.clone(
                        source_file_id=old_file.id,
                        target_file_id=new_file.id,
                    )

            await self.file_repository.flush()
            await self._bump_index_version()
        except IntegrityError as exc:
            await self._delete_created_originals(created_keys)
            raise TreePathConflictError(target_path) from exc
        except Exception:
            await self._delete_created_originals(created_keys)
            raise

        new_root = folder_map[source.id]
        return FolderMutationSchema(
            folder=self._directory_schema(new_root),
            affected_folders=len(folder_map),
            affected_files=len(files),
        )

    @staticmethod
    def _check_path_length(path: str) -> None:
        if len(path) > MAX_PATH_LENGTH:
            raise InvalidPathError(f"Path exceeds {MAX_PATH_LENGTH} characters.")

    async def _delete_created_originals(self, created: Sequence[tuple[str, str]]) -> None:
        """Best-effort cleanup of originals written for a failed folder copy."""
        for key, backend in created:
            await self._storage_delete_quietly(key, backend=backend)

    async def _require_current_file_for_update(self, file_id: int) -> FileModel:
        """Lock the current file row; shared by update, move, copy, and delete."""
        file = await self.file_repository.get_current_for_update(file_id)
        if file is None or file.deleted_at is not None or not file.is_current:
            raise FileRecordNotFoundError(file_id)
        return file

    @staticmethod
    def _target_file_path(file: FileModel, raw: str) -> str:
        target = FileService._normalized_path(raw)
        if extension(target) != file.extension:
            raise InvalidPathError("A moved or copied file must keep its original extension.")
        return target

    async def _target_is_occupied(self, path: str) -> bool:
        if await self.folder_repository.get_by_path(path) is not None:
            return True
        return await self.file_repository.get_current_by_path(path) is not None

    @staticmethod
    def _merge_chunk_contents(chunks: list[ChunkModel], chunk_profile: str | None) -> str:
        """Rebuild text by removing the overlap the chunks were cut with."""
        contents = [chunk.content for chunk in chunks if chunk.is_current]
        return reassemble_chunks(contents, windowed=chunk_profile == WINDOW_SHAPE)

    async def move_file(self, file_id: int, *, path: str) -> FileSchema:
        """Move one current file in place, preserving its identity and chunks."""
        await self._refuse_busy_file_move(file_id, path)
        file = await self._require_current_file_for_update(file_id)
        target = self._target_file_path(file, path)
        if target == file.raw_file_path:
            return await self._file_schema(file)
        if await self._target_is_occupied(target):
            raise TreePathConflictError(target)

        await self._ensure_parent_folder(target)
        await self.file_repository.update_location(
            file,
            path=target,
            file_name=file_name(target),
        )
        await self._bump_index_version()
        return await self._file_schema(file)

    async def _refuse_busy_file_move(self, file_id: int, raw_target: str) -> None:
        """Take the tree lock, then refuse a file move whose old or new path is busy."""
        if self.ingest_job_repository is None:
            return
        await self.lock_tree_for_move()
        current = await self.file_repository.get_by_id(file_id)
        if current is None or not current.is_current or current.deleted_at is not None:
            return  # the row lock that follows reports it
        try:
            target = self._target_file_path(current, raw_target)
        except KnowledgeError:
            return  # the move itself reports the invalid path
        if target != current.raw_file_path:
            await self.refuse_busy_move(files=[current.raw_file_path, target], lock=False)

    async def rename_file(self, file_id: int, *, file_name_value: str) -> FileSchema:
        """Rename one current file without changing its parent folder or extension."""
        # The tree lock comes before the row lock, as in every move.
        await self.lock_tree_for_move()
        file = await self._require_current_file_for_update(file_id)
        name = file_name_value.strip()
        # Reject a slash first, otherwise the target would be normalized into a
        # valid multi-segment path; empty names, ".", "..", and control characters
        # are rejected by normalize_file_path.
        if not name or "/" in name or "\\" in name:
            raise InvalidPathError("A renamed file must use a single non-empty file name.")

        parent = parent_directory(file.raw_file_path)
        target = f"/{name}" if parent == "/" else f"{parent}/{name}"
        target = self._target_file_path(file, target)
        if target == file.raw_file_path:
            return await self._file_schema(file)
        await self.refuse_busy_move(files=[file.raw_file_path, target], lock=False)
        if await self._target_is_occupied(target):
            raise TreePathConflictError(target)

        await self.file_repository.update_location(
            file,
            path=target,
            file_name=name,
        )
        await self._bump_index_version()
        return await self._file_schema(file)

    async def copy_file(self, file_id: int, *, path: str) -> FileSchema:
        """Copy one current file into a new file record with fresh chunks."""
        source = await self._require_current_file_for_update(file_id)
        target = self._target_file_path(source, path)
        if await self._target_is_occupied(target):
            raise TreePathConflictError(target)

        chunks = await self.chunk_repository.get_source_chunks(SOURCE_FILE, source.id)
        # A plain-text copy is chunked from the source's original (the bytes
        # the copy stores too), so its ranges index its own original and read
        # verbatim; other files are re-chunked from the merged chunk text.
        original = await self._verbatim_original(source)
        text_is_original = original is not None or source.storage_key is None
        text = (
            original
            if original is not None
            else self._merge_chunk_contents(chunks, source.chunk_profile)
        )
        if not text.strip():
            raise EmptyContentError()
        # The copy is re-chunked from the merged text, so its pages come from
        # the source chunks' pages located in that text.
        page_spans = spans_from_chunks(
            text,
            [
                (chunk.content, chunk.page_start, chunk.page_end)
                for chunk in chunks
                if chunk.is_current
            ],
        )

        storage_key = self._new_storage_key(source.extension)
        storage_backend = self.storage.default_backend
        if source.storage_key is not None:
            # Copy the original object to object, one chunk at a time.
            source_stream = await self._storage_open(
                source.storage_key,
                backend=source.storage_backend,
                file_id=source.id,
            )
            try:
                saved = await self._storage_save_stream(storage_key, source_stream)
            finally:
                await source_stream.aclose()
        else:
            # Legacy text-only rows have no original; promote the merged chunks.
            saved = await self._storage_save_stream(
                storage_key,
                iterate_bytes(text.encode("utf-8")),
            )
        try:
            # ``original=None``: the thumbnail is reused from the identical
            # source, or rendered from the new stored object if it must be.
            return await self._ingest(
                path=target,
                original=None,
                size_bytes=saved.size,
                content_hash=saved.sha256,
                text=text,
                mime_type=source.mime_type,
                storage_key=storage_key,
                storage_backend=storage_backend,
                occurred_at=None,
                ai_summary=source.ai_summary,
                ai_tags=list(source.ai_tags),
                document_type=source.document_type,
                extraction_method=source.extraction_method,
                vision_prompt_sha256=source.vision_prompt_sha256,
                vision_prompt_mode=source.vision_prompt_mode,
                vision_description_language=source.vision_description_language,
                page_spans=page_spans,
                # A copy has exactly the source's page knowledge: a source
                # still waiting for the page re-index leaves its copy waiting.
                page_index_version=source.page_index_version,
                text_is_original=text_is_original,
            )
        except Exception:
            await self._storage_delete_quietly(
                storage_key,
                backend=storage_backend,
            )
            raise

    async def _missing_file(self, file_id: int) -> FileRecordNotFoundError:
        """The not-found error for a file id: says so when a storage cleanup removed it."""
        if await self.file_repository.is_cleaned_up_version(file_id):
            return FileVersionCleanedUpError(file_id)
        return FileRecordNotFoundError(file_id)

    async def get_file(self, file_id: int) -> FileSchema:
        """One version of an owned file; a staged, unpublished row is not one yet."""
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            raise await self._missing_file(file_id)
        return await self._file_schema(file)

    async def read_chunks(
        self,
        file_id: int,
        *,
        chunk: int,
        chunk_range: int,
        from_chunk: bool = False,
    ) -> FileChunksSchema:
        """Read a window of one file's chunks.

        The window is ``chunk`` with ``chunk_range`` chunks on each side, or,
        with ``from_chunk`` (a page read), ``chunk`` and the ``chunk_range``
        chunks after it, so the window opens on that chunk. Each chunk carries
        its character range when it is recorded. For a plain-text file the
        content is the exact slice of the stored original at that range (the
        result is ``verbatim``), never the cleaned chunk text the index keeps.

        An id always reads its own version. An id a text job reserved
        (``text_edit`` returns it at once) reads that job's text, cut now into
        the same windows the indexer writes, until the worker publishes
        the version under the same id; a text file without chunks reads its
        stored original the same way.
        """
        if chunk < 1:
            raise InvalidChunkWindowError("chunk must be at least 1.")
        if chunk_range < 0 or chunk_range > 25:
            raise InvalidChunkWindowError("chunk_range must be between 0 and 25.")
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            reserved = await self._reserved_file(file_id)
            if reserved is None:
                raise await self._missing_file(file_id)
            view, live = reserved
            return self._draft_window(view, live, chunk, chunk_range, from_chunk)
        if file.total_chunks == 0:
            original_live = await self._original_text_chunks(file)
            if original_live is not None:
                return self._draft_window(file, original_live, chunk, chunk_range, from_chunk)
            raise InvalidChunkWindowError("This file has no chunks.")
        _check_chunk(chunk, file.total_chunks)
        start = chunk if from_chunk else max(1, chunk - chunk_range)
        end = min(file.total_chunks, chunk + chunk_range)
        chunks = await self.chunk_repository.get_chunk_window(
            SOURCE_FILE,
            file_id,
            start,
            end,
        )
        ranged = bool(chunks) and all(item.char_start is not None for item in chunks)
        original = await self._verbatim_original(file) if ranged else None
        slices = [
            verbatim_slice(original, item.char_start, item.char_end, item.content)
            if original is not None
            else None
            for item in chunks
        ]
        verbatim = original is not None and all(piece is not None for piece in slices)
        if verbatim:
            assert original is not None
            total_chars: int | None = len(original)
        elif ranged:
            total_chars = await self.chunk_repository.max_char_end(SOURCE_FILE, file.id)
        else:
            total_chars = None
        return FileChunksSchema(
            file_id=file.id,
            raw_file_path=file.raw_file_path,
            file_name=file.file_name,
            update_time=file.updated_at,
            total_chunks=file.total_chunks,
            chunk_start=start,
            chunk_end=end,
            total_chars=total_chars,
            verbatim=verbatim,
            chunks=[
                ChunkSchema(
                    chunk=item.chunk_index,
                    content=piece if verbatim and piece is not None else item.content,
                    char_count=item.char_count,
                    token_count=item.token_count,
                    is_current=item.is_current,
                    page_start=item.page_start,
                    page_end=item.page_end,
                    char_start=item.char_start if total_chars is not None else None,
                    char_end=item.char_end if total_chars is not None else None,
                )
                for item, piece in zip(chunks, slices, strict=True)
            ],
        )

    def _draft_window(
        self,
        file: FileModel | _ReservedFile,
        live: _LiveText,
        chunk: int,
        chunk_range: int,
        from_chunk: bool,
    ) -> FileChunksSchema:
        """A verbatim chunk window over text not indexed yet, chunked just now."""
        drafts = live.drafts
        if not drafts:
            raise InvalidChunkWindowError("This file has no chunks.")
        total = len(drafts)
        _check_chunk(chunk, total)
        start = chunk if from_chunk else max(1, chunk - chunk_range)
        end = min(total, chunk + chunk_range)
        return FileChunksSchema(
            file_id=file.id,
            raw_file_path=file.raw_file_path,
            file_name=file.file_name,
            update_time=file.updated_at,
            total_chunks=total,
            chunk_start=start,
            chunk_end=end,
            total_chars=len(live.text),
            indexed=False,
            verbatim=True,
            chunks=[
                ChunkSchema(
                    chunk=draft.index,
                    content=live.slice(draft),
                    char_count=draft.char_count,
                    token_count=draft.token_count,
                    is_current=True,
                    char_start=draft.char_start,
                    char_end=draft.char_end,
                )
                for draft in drafts[start - 1 : end]
            ],
        )

    async def read_text(
        self,
        file_id: int,
        *,
        offset: int | None = None,
        chunk: int | None = None,
        length: int,
    ) -> FileTextReadSchema:
        """Read one contiguous slice of a file version's text.

        Exactly one of ``offset`` (a character index into the file's text)
        and ``chunk`` (start at that chunk's first character) places the
        read; ``length`` characters are returned at most (clamped to
        ``READ_MAX_CHARS``). The text is the same one for every way in, so a
        chunk's ``offset_start`` read again with ``offset`` gives the same
        characters. A reserved id of a text job reads the job's text, and a
        text file without chunks its original, cut now as the indexer would.
        """
        if (offset is None) == (chunk is None):
            raise InvalidChunkWindowError("Pass exactly one of offset and chunk.")
        target, file_text, total_chunks, indexed = await self._file_text(file_id)
        return file_text_read(
            file_id=target.id,
            raw_file_path=target.raw_file_path,
            file_name=target.file_name,
            file_text=file_text,
            total_chunks=total_chunks,
            indexed=indexed,
            offset=offset,
            chunk=chunk,
            length=length,
            # A reserved id is the version a job is about to publish: current.
            is_current=not isinstance(target, FileModel) or bool(target.is_current),
        )

    async def grep_text(
        self,
        file_id: int,
        *,
        query: str,
        limit: int,
        snippet_chars: int = 240,
    ) -> FileGrepSchema:
        """``grep_chunks`` placed in the text ``read_text`` slices.

        Every match's ``char_start``/``char_end`` is its chunk's span in the
        file's text and every snippet is cut exactly from that text, with its
        own 0-based ``snippet_char_start``/``snippet_char_end`` (end
        exclusive): one unit and one text for reads and grep. A chunk that
        could not be placed keeps its snippet without coordinates.
        """
        result = await self.grep_chunks(
            file_id, query=query, limit=limit, snippet_chars=snippet_chars
        )
        if not result.matches:
            return result
        _target, file_text, _total, _indexed = await self._file_text(file_id)
        matches: list[ChunkGrepHitSchema] = []
        for hit in result.matches:
            span = file_text.chunk_span(hit.chunk)
            if span is None:
                matches.append(
                    hit.model_copy(
                        update={
                            "char_start": None,
                            "char_end": None,
                            "snippet_char_start": None,
                            "snippet_char_end": None,
                        }
                    )
                )
                continue
            snippet, start, end = verbatim_snippet(
                file_text.text, span.start, span.end, hit.terms or result.terms, snippet_chars
            )
            matches.append(
                hit.model_copy(
                    update={
                        "char_start": span.start,
                        "char_end": span.end,
                        "snippet": snippet,
                        "snippet_char_start": start,
                        "snippet_char_end": end,
                    }
                )
            )
        return result.model_copy(
            update={
                "matches": matches,
                "total_chars": len(file_text.text),
                "verbatim": file_text.verbatim,
            }
        )

    async def _file_text(
        self,
        file_id: int,
    ) -> tuple[FileModel | _ReservedFile, FileText, int, bool]:
        """A file version's text and its chunks' spans, total chunks, and ``indexed``."""
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            reserved = await self._reserved_file(file_id)
            if reserved is None:
                raise await self._missing_file(file_id)
            view, live = reserved
            return view, _live_file_text(live), len(live.drafts), False
        if file.total_chunks == 0:
            original_live = await self._original_text_chunks(file)
            if original_live is None:
                raise InvalidChunkWindowError("This file has no text.")
            return file, _live_file_text(original_live), len(original_live.drafts), False
        rows = [
            ChunkRow(index, content, first, last)
            for index, content, first, last in await self.chunk_repository.page_rows(
                SOURCE_FILE, file_id
            )
        ]
        original = await self._verbatim_original(file)
        file_text = await self._run_cpu(
            partial(build_file_text, original=original),
            rows,
            file.chunk_profile,
        )
        return file, file_text, file.total_chunks, True

    async def _verbatim_original(
        self,
        file: FileModel,
        *,
        include_deleted: bool = False,
    ) -> str | None:
        """A plain-text file's decoded original, for verbatim slices; else ``None``.

        Only text formats qualify (the index holds extracted text for the
        others). An original that cannot be read now leaves the reader with
        the stored chunk text instead of failing the read.
        """
        if file.extension not in TEXT_EXTENSIONS or not file.storage_key:
            return None
        if file.deleted_at is not None and not include_deleted:
            return None
        try:
            data = await self._read_whole_object(
                file.storage_key,
                backend=file.storage_backend,
                file_id=file.id,
            )
            if data is None:
                return None
            return await self._run_cpu(self._decode_text, data)
        except KnowledgeError:
            return None

    async def _reserved_file(
        self,
        file_id: int,
    ) -> tuple[_ReservedFile, _LiveText] | None:
        """An id a text job reserved and has not published, read from the job's text.

        ``text_edit`` returns the id of the version its job will publish before
        the worker has published it; until then the id resolves through the
        job (owner-scoped, like every job read) and its stored payload, cut
        into the same windows the worker writes. A failed job's id says the
        write failed.
        """
        job = await self._reserved_job(file_id)
        if job is None:
            return None
        if job.status == INGEST_STATUS_FAILED:
            raise ReservedFileWriteFailedError(file_id, job.path, job.error_code)
        if job.status not in INGEST_ACTIVE_STATUSES:
            return None
        if not job.storage_key or extension(job.path) not in TEXT_EXTENSIONS:
            # A reserved upload (a chat upload) of a document or an image: its
            # text exists only once the worker has extracted it.
            raise FileIndexingError(file_id)
        data = await self._read_whole_object(
            job.storage_key,
            backend=job.storage_backend,
            file_id=file_id,
        )
        live = None if data is None else await self._text_chunks(data)
        if live is None:
            return None
        view = _ReservedFile(
            id=file_id,
            raw_file_path=job.path,
            file_name=job.file_name,
            updated_at=job.updated_at,
        )
        return view, live

    async def _reserved_job(self, file_id: int) -> FileIngestJobModel | None:
        jobs = self.ingest_job_repository
        return None if jobs is None else await jobs.for_target(file_id)

    async def reserved_file_status(self, file_id: int) -> str | None:
        """``indexing`` while a text job's reserved id is not published yet, else ``None``.

        Raises the not-found error (saying the write failed, for a failed
        job) when the id names neither a published version nor a live job.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is not None and file.staging_token is None:
            return None
        try:
            reserved = await self._reserved_file(file_id)
        except FileIndexingError:
            return "indexing"
        if reserved is None:
            raise await self._missing_file(file_id)
        return "indexing"

    async def _original_text_chunks(self, file: FileModel) -> _LiveText | None:
        """A text file's stored original chunked now; ``None`` for other files."""
        if file.deleted_at is not None:
            return None
        if file.extension not in TEXT_EXTENSIONS or not file.storage_key:
            return None
        data = await self._read_whole_object(
            file.storage_key,
            backend=file.storage_backend,
            file_id=file.id,
        )
        if data is None:
            return None
        return await self._text_chunks(data)

    async def _text_chunks(self, data: bytes) -> _LiveText | None:
        """Decode and chunk text exactly as the indexer does for a text file.

        The per-file chunk ceiling applies too: text the indexer would refuse
        with ``too_many_chunks`` is refused here, so no number is ever shown
        that indexing would not store.
        """
        try:
            text = await self._run_cpu(self._decode_text, data)
        except EmptyContentError:
            return None
        drafts = await self._run_cpu(chunk_text, text)
        if len(drafts) > self.max_chunks:
            raise TooManyChunksError(len(drafts), self.max_chunks)
        return _LiveText(text=text, drafts=drafts)

    async def _read_whole_object(
        self,
        key: str,
        *,
        backend: str | None,
        file_id: int,
    ) -> bytes | None:
        """A stored object's bytes; ``None`` when it is larger than an upload may be."""
        stream = await self._storage_open(key, backend=backend, file_id=file_id)
        if stream.total_size > self.max_upload_bytes:
            await stream.aclose()
            return None
        buffer = bytearray()
        async with aclosing(self._mapped_chunks(stream, file_id)) as chunks:
            async for piece in chunks:
                buffer.extend(piece)
                if len(buffer) > self.max_upload_bytes:
                    return None
        return bytes(buffer)

    async def backfill_chunk_ranges(self, file_id: int) -> int:
        """Record the ranges of one file's chunks indexed before ranges existed.

        A plain-text file's chunks are located in its decoded original, so
        their ranges index the original like new chunks do; other files'
        chunks, and a text version that never stored an original, are placed
        in the text rebuilt from them. Only rows still
        without a range are written. Returns how many rows were filled.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            return 0
        rows = await self.chunk_repository.source_contents(SOURCE_FILE, file_id)
        if not rows:
            return 0
        # The first row of each index is the chunk its range belongs to; the
        # update matches these ids only (see ``fill_char_ranges``).
        chunk_ids: dict[int, int] = {}
        for chunk_id, index, _content in rows:
            chunk_ids.setdefault(index, chunk_id)
        contents = [(index, content) for _chunk_id, index, content in rows]
        original: str | None = None
        if file.extension in TEXT_EXTENSIONS and file.storage_key:
            # An original that cannot be read now is retried on a later
            # scan. A version that never stored one (``storage_key`` NULL)
            # is placed in the rebuilt text below, like a non-text file.
            # A file in the paper basket keeps its original until it is
            # purged, so its ranges are recorded now, ready for a restore.
            original = await self._verbatim_original(file, include_deleted=True)
            if original is None:
                return 0
        ranges = await self._run_cpu(
            partial(derive_char_ranges, original=original),
            contents,
            file.chunk_profile,
        )
        return await self.chunk_repository.fill_char_ranges(
            SOURCE_FILE,
            file_id,
            {chunk_ids[index]: span for index, span in ranges.items()},
        )

    async def locate_page(self, file_id: int, page: int) -> FilePageLocationSchema:
        """Find the first chunk of one owned file that covers ``page``.

        ``page`` is 1-based in the original document (PDF page, PPTX slide,
        DOCX page as Word last laid it out). A reserved id of a text job not
        indexed yet has no pages.
        """
        if page < 1:
            raise InvalidChunkWindowError("page must be at least 1.")
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            if await self._reserved_file(file_id) is None:
                raise await self._missing_file(file_id)
            return FilePageLocationSchema(
                file_id=file_id,
                page=page,
                chunk=None,
                first_page=None,
                last_page=None,
            )
        location = await self.chunk_repository.locate_page(SOURCE_FILE, file_id, page)
        return FilePageLocationSchema(
            file_id=file.id,
            page=page,
            chunk=location.chunk_index,
            first_page=location.first_page,
            last_page=location.last_page,
        )

    async def grep_chunks(
        self,
        file_id: int,
        *,
        query: str,
        limit: int,
        snippet_chars: int = 240,
    ) -> FileGrepSchema:
        """Find the chunks of one owned file that contain any term of ``query``.

        ``query`` is split by ``parse_grep_terms`` (whitespace-separated terms,
        double-quoted phrases, at most eight). Matching is a case-insensitive
        literal substring test in PostgreSQL (escaped ILIKE, OR'd). ``limit +
        1`` rows are read so ``has_more`` is exact without counting every match.
        Text not indexed yet (a reserved id, a text file without chunks) is
        chunked now and searched with the same literal rule. For a plain-text
        file each snippet is a fixed-width window cut exactly from the stored
        original around the first hit, with its own offsets.
        """
        terms = parse_grep_terms(query)
        if not terms:
            raise InvalidChunkWindowError(
                "grep needs at least one term of two or more characters."
            )
        file = await self.file_repository.get_by_id(file_id)
        target: FileModel | _ReservedFile
        live: _LiveText | None
        if file is None or file.staging_token is not None:
            reserved = await self._reserved_file(file_id)
            if reserved is None:
                raise await self._missing_file(file_id)
            target, live = reserved
        else:
            target = file
            live = await self._original_text_chunks(file) if file.total_chunks == 0 else None
        if live is not None:
            found = grep_drafts(live.drafts, terms)
            return FileGrepSchema(
                file_id=target.id,
                raw_file_path=target.raw_file_path,
                file_name=target.file_name,
                total_chunks=len(live.drafts),
                query=query.strip(),
                terms=terms,
                matches=[
                    _draft_grep_hit_schema(draft, terms, snippet_chars, live.text)
                    for draft in found[:limit]
                ],
                has_more=len(found) > limit,
                total_chars=len(live.text),
                indexed=False,
                verbatim=True,
            )
        assert file is not None
        rows = await self.chunk_repository.grep_source(
            SOURCE_FILE,
            file_id,
            terms,
            limit=limit + 1,
        )
        hit_rows = rows[:limit]
        ranged = bool(hit_rows) and all(row.char_start is not None for row in hit_rows)
        original = await self._verbatim_original(file) if ranged else None
        verbatim = original is not None and all(
            verbatim_slice(original, row.char_start, row.char_end, row.content) is not None
            for row in hit_rows
        )
        if verbatim:
            assert original is not None
            total_chars: int | None = len(original)
        elif ranged:
            total_chars = await self.chunk_repository.max_char_end(SOURCE_FILE, file.id)
        else:
            total_chars = None
        hits = [
            _grep_hit_schema(
                row,
                terms,
                snippet_chars,
                (row.char_start, row.char_end)
                if total_chars is not None
                and row.char_start is not None
                and row.char_end is not None
                else None,
                original if verbatim else None,
            )
            for row in hit_rows
        ]
        return FileGrepSchema(
            file_id=file.id,
            raw_file_path=file.raw_file_path,
            file_name=file.file_name,
            total_chunks=file.total_chunks,
            query=query.strip(),
            terms=terms,
            matches=hits,
            has_more=len(rows) > limit,
            total_chars=total_chars,
            verbatim=verbatim,
        )

    async def list_path(
        self,
        *,
        path: str,
        path_depth: int,
        fuzzy_search: str | None,
    ) -> PathListingSchema:
        try:
            normalized = normalize_directory_path(path)
            fuzzy = normalize_fuzzy_search(fuzzy_search)
        except InvalidPathValueError as exc:
            raise InvalidPathError(str(exc)) from exc
        if path_depth < 1 or path_depth > 10:
            raise InvalidPathError("path_depth must be between 1 and 10.")

        if fuzzy is not None:
            files = await self.file_repository.search_paths(normalized, fuzzy, 50)
            return PathListingSchema(
                path=normalized,
                fuzzy_search=fuzzy,
                directories=[],
                files=await self._path_file_schemas(files),
            )

        folder = None if normalized == "/" else await self.folder_repository.get_by_path(normalized)
        if normalized != "/" and folder is None:
            raise PathNotFoundError(normalized)

        if path_depth == 1:
            children = await self.folder_repository.get_children(
                None if folder is None else folder.id
            )
        else:
            children = await self.folder_repository.list_descendants(
                root_path=normalized,
                root_depth=folder.depth if folder is not None else 0,
                max_depth=path_depth,
                limit=1000,
            )

        directories = [
            self._directory_schema(child) for child in children if child.path != normalized
        ]
        files = await self.file_repository.list_files_in_directory(normalized)
        return PathListingSchema(
            path=normalized,
            fuzzy_search=None,
            directories=directories,
            files=await self._path_file_schemas(files),
        )

    async def is_path_occupied(self, path: str) -> bool:
        """Whether a folder or a current file already sits at ``path``."""
        return await self._target_is_occupied(path)

    async def current_file_at(self, path: str) -> FileSchema | None:
        """The owner's current, non-deleted file at a normalized path, if any."""
        file = await self.file_repository.get_current_by_path(path)
        return await self._file_schema(file) if file is not None else None

    async def is_folder(self, path: str) -> bool:
        """Whether the owner has a folder at a normalized path."""
        return await self.folder_repository.get_by_path(path) is not None

    async def similar_file_paths(self, path: str, *, limit: int) -> list[str]:
        """Current file paths that look like ``path`` (by its file name), best first."""
        query = file_name(path)[:120]
        files = await self.file_repository.search_paths("/", query, limit)
        return [file.raw_file_path for file in files]

    async def require_current_file(self, file_id: int) -> FileSchema:
        """One current, non-deleted file by id, for a tool that changes a file.

        An older version is refused with the id of the version that replaced
        it (``file_version_replaced``); a deleted, unknown, or unpublished id
        is ``file_not_found``. The current version is found in one recursive
        query (``FileRepository.current_in_chain``).
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            raise await self._missing_file(file_id)
        if file.is_current and file.deleted_at is None:
            return await self._file_schema(file)
        if file.is_current:
            raise FileRecordNotFoundError(file_id)
        current = await self.file_repository.current_in_chain(file_id)
        if current is None or current.deleted_at is not None:
            raise FileRecordNotFoundError(file_id)
        raise FileVersionReplacedError(file_id, current.id, current.raw_file_path)

    async def text_edit_target(self, file_id: int) -> str:
        """The path ``text_edit(file_id=...)`` writes: the current file's path.

        An id a text job reserved and has not published yet is its job's path,
        so an edit right after a write waits for that job and then edits the
        version it published. An older version is refused with the current
        version's id.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            job = await self._reserved_job(file_id)
            if job is not None and job.status == INGEST_STATUS_FAILED:
                raise ReservedFileWriteFailedError(file_id, job.path, job.error_code)
            if job is not None and job.status in INGEST_ACTIVE_STATUSES:
                return job.path
            raise await self._missing_file(file_id)
        return (await self.require_current_file(file_id)).raw_file_path

    async def chunk_char_ranges(
        self,
        file_id: int,
        original: str,
    ) -> list[tuple[int, int, int]]:
        """``(chunk, char_start, char_end)`` of one version's chunks, in order.

        The ranges are offsets into ``original``, the text read_file shows for
        that version (a plain-text file's original). Like read_file, a range
        counts only when its slice of ``original`` holds exactly the chunk's
        text (``verbatim_slice``); any other range is left out. A text file
        without chunks is chunked now, as read_file would. Used only to name
        the chunk a text_edit error points at, so any failure gives no ranges.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None or file.staging_token is not None:
            return []
        if file.total_chunks == 0:
            live = await self._original_text_chunks(file)
            if live is None:
                return []
            rows = [
                (draft.index, draft.char_start, draft.char_end, draft.content)
                for draft in live.drafts
            ]
        else:
            rows = await self.chunk_repository.char_ranges(SOURCE_FILE, file_id)
        return [
            (index, start, end)
            for index, start, end, content in rows
            if start is not None
            and end is not None
            and verbatim_slice(original, start, end, content) is not None
        ]

    async def read_original_head(self, file_id: int, limit: int) -> tuple[bytes, bool]:
        """The first ``limit`` bytes of an owned file's original and whether more follow.

        Raises ``file_content_unavailable`` for a legacy row without a stored
        original.
        """
        original = await self.get_original(file_id)
        return await self._original_head(original, limit)

    async def open_stored_original(self, file: FileModel) -> ByteStream:
        """Open the stored original of a row the caller has already authorized.

        The shared-with-me service resolves the row through the recipient share
        policies first; this only maps storage failures to the stable errors.
        The object is resolved now, so a missing original fails before a
        response starts; its bytes are read lazily, one chunk at a time.
        """
        if not file.storage_key:
            raise FileContentUnavailableError(file.id)
        return await self._storage_open(
            file.storage_key,
            backend=file.storage_backend,
            file_id=file.id,
        )

    def zip_entries(
        self,
        *,
        root: str,
        root_name: str,
        folders: Sequence[FolderModel],
        files: Sequence[FileModel],
    ) -> tuple[list[ZipEntry], int]:
        """Build ZIP members for a folder subtree; returns entries and skipped files.

        Files without a stored original (legacy text-only rows) are skipped. The
        member list is bounded before any byte is read.
        """
        stored = [file for file in files if file.storage_key]
        total_bytes = sum(file.size_bytes for file in stored)
        if len(stored) > FOLDER_DOWNLOAD_MAX_FILES or total_bytes > FOLDER_DOWNLOAD_MAX_BYTES:
            raise FolderDownloadTooLargeError(len(stored), total_bytes)
        entries: list[ZipEntry] = []
        for folder in folders:
            entries.append(
                ZipEntry(
                    name=archive_member_name(root, folder.path, root_name),
                    modified=folder.updated_at,
                )
            )
        if not any(folder.path == root for folder in folders):
            entries.insert(0, ZipEntry(name=root_name, modified=utcnow()))
        for file in stored:
            entries.append(
                ZipEntry(
                    name=archive_member_name(root, file.raw_file_path, root_name),
                    modified=file.updated_at,
                    open=partial(self.open_stored_original, file),
                    size=file.size_bytes,
                )
            )
        return entries, len(files) - len(stored)

    async def folder_download(self, path: str) -> tuple[str, list[ZipEntry]]:
        """Resolve one of the owner's folders into streamed ZIP members."""
        normalized = self._normalized_directory(path)
        if normalized == "/":
            root_name = "archive"
            folders = await self.folder_repository.list_descendants(
                root_path="/",
                root_depth=0,
                max_depth=MAX_PATH_LENGTH,
                limit=FOLDER_DOWNLOAD_MAX_FILES * 4,
            )
        else:
            folder = await self.folder_repository.get_by_path(normalized)
            if folder is None:
                raise PathNotFoundError(normalized)
            root_name = folder.name
            folders = await self.folder_repository.list_descendants(
                root_path=normalized,
                root_depth=folder.depth,
                max_depth=MAX_PATH_LENGTH,
                limit=FOLDER_DOWNLOAD_MAX_FILES * 4,
            )
        files = await self.file_repository.list_current_under(normalized)
        entries, _skipped = self.zip_entries(
            root=normalized,
            root_name=root_name,
            folders=folders,
            files=files,
        )
        return root_name, entries

    async def get_original(self, file_id: int) -> FileOriginal:
        """Resolve where a file version's original lives, without reading it.

        Text created through ``POST /files/text`` stores its exact bytes as the
        original. Legacy text-only rows may still have no stored original; their
        content is only available through the indexed chunks. That case keeps
        the existing ``file_content_unavailable`` domain error so callers can
        fall back explicitly instead of receiving an empty body.
        """
        file = await self.file_repository.get_by_id(file_id)
        if file is None:
            raise await self._missing_file(file_id)
        if not file.storage_key:
            raise FileContentUnavailableError(file_id)
        return FileOriginal(
            file_id=file.id,
            file_name=file.file_name,
            mime_type=file.mime_type,
            content_hash=file.content_hash,
            updated_at=file.updated_at,
            storage_key=file.storage_key,
            storage_backend=file.storage_backend,
        )

    async def original_size(self, original: FileOriginal) -> int:
        """Stored size of an original, from the backend rather than the row."""
        try:
            return await self.storage.size(
                original.storage_key,
                backend=original.storage_backend,
            )
        except (StorageObjectMissingError, FileNotFoundError) as exc:
            raise FileContentUnavailableError(original.file_id) from exc
        except (StorageUnavailableError, StorageError, OSError) as exc:
            raise FileStorageUnavailableError() from exc

    async def open_original(
        self,
        original: FileOriginal,
        *,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream:
        """Open an original, or an inclusive byte range of it, as a chunk stream."""
        return await self._storage_open(
            original.storage_key,
            backend=original.storage_backend,
            file_id=original.file_id,
            start=start,
            end=end,
        )

    async def card_preview(self, file_id: int) -> FileCardPreviewSchema | None:
        """Live preview data for a chat file card, or ``None`` for an image card.

        Text files give their first lines and CSV/TSV files and workbooks their
        top-left cells (``card_preview_domain`` holds the bounds). Text and CSV
        read only the first ``SNAPSHOT_TEXT_HEAD_BYTES`` of the original; a
        workbook up to ``CARD_SPREADSHEET_MAX_BYTES`` is spooled and parsed on
        the executor. A missing original, a larger workbook, or a file that
        does not decode returns ``None``, so the card keeps its thumbnail.
        """
        original = await self.get_original(file_id)
        extension = PurePosixPath(original.file_name).suffix.lower()
        kind = card_preview_kind(extension)
        if kind is None:
            return None
        if kind == "spreadsheet":
            table = await self._spreadsheet_card_table(original, extension)
            return None if table is None else FileCardPreviewSchema(table=_table_schema(table))
        head, truncated = await self._original_head(original, SNAPSHOT_TEXT_HEAD_BYTES + 1)
        if kind == "text":
            text = await self._run_cpu(text_card_preview, head, extension, more=truncated)
            if text is None:
                return None
            return FileCardPreviewSchema(text=text.text, text_truncated=text.truncated)
        table = await self._run_cpu(delimited_card_preview, head, extension, truncated=truncated)
        return None if table is None else FileCardPreviewSchema(table=_table_schema(table))

    async def preview_text(self, file_id: int) -> FilePreviewTextSchema:
        """The first lines of one owned text or Markdown file for its library tile.

        The file resolves through the owner-scoped repository, so another
        account's file (including one shared with this account) is
        ``file_record_not_found``. Other formats, ``.env``, a file without a
        stored original, and a file that does not decode return ``text=None``;
        the tile then keeps its image thumbnail. Only the first
        ``SNAPSHOT_TEXT_HEAD_BYTES`` of the original are read.
        """
        original = await self.get_original_or_none(file_id)
        if original is None:
            return FilePreviewTextSchema(file_id=file_id)
        extension = PurePosixPath(original.file_name).suffix.lower()
        if card_preview_kind(extension) != "text":
            return FilePreviewTextSchema(file_id=file_id)
        head, more = await self._original_head(original, SNAPSHOT_TEXT_HEAD_BYTES + 1)
        preview = await self._run_cpu(
            text_card_preview,
            head,
            extension,
            more=more,
            max_chars=LIBRARY_TEXT_MAX_CHARS,
            max_lines=LIBRARY_TEXT_MAX_LINES,
        )
        if preview is None:
            return FilePreviewTextSchema(file_id=file_id)
        return FilePreviewTextSchema(
            file_id=file_id,
            text=preview.text,
            truncated=preview.truncated,
        )

    async def get_original_or_pending(self, file_id: int) -> FileOriginal:
        """``get_original``, or the stored upload a queued job reserved ``file_id`` for.

        A chat upload names its file before the worker publishes it; until
        then the original is the job's payload, which becomes the published
        version's original unchanged. Owner-scoped like every job read.
        """
        try:
            return await self.get_original(file_id)
        except FileRecordNotFoundError:
            job = await self._reserved_job(file_id)
            if job is None or job.status not in INGEST_ACTIVE_STATUSES or not job.storage_key:
                raise
            return FileOriginal(
                file_id=file_id,
                file_name=job.file_name,
                mime_type=job.mime_type,
                content_hash="",
                updated_at=job.updated_at,
                storage_key=job.storage_key,
                storage_backend=job.storage_backend,
            )

    async def file_briefs(self, file_ids: Sequence[int]) -> list[FileBriefSchema]:
        """Name, type, and size of the readable ids among ``file_ids``, in order.

        A published, non-deleted version of the owner counts, and so does an
        id a queued or running upload job reserved (``indexed=False``). A
        deleted, failed, purged, or unknown id is left out.
        """
        ordered = list(dict.fromkeys(file_ids))
        rows = {row.id: row for row in await self.file_repository.list_by_ids(ordered)}
        briefs: list[FileBriefSchema] = []
        for file_id in ordered:
            row = rows.get(file_id)
            if row is not None and row.staging_token is None:
                if row.deleted_at is None:
                    briefs.append(
                        FileBriefSchema(
                            id=row.id,
                            file_name=row.file_name,
                            raw_file_path=row.raw_file_path,
                            mime_type=row.mime_type,
                            size_bytes=row.size_bytes,
                            indexed=True,
                        )
                    )
                continue
            job = await self._reserved_job(file_id)
            if job is not None and job.status in INGEST_ACTIVE_STATUSES:
                briefs.append(
                    FileBriefSchema(
                        id=file_id,
                        file_name=job.file_name,
                        raw_file_path=job.path,
                        mime_type=job.mime_type,
                        size_bytes=job.size_bytes,
                        indexed=False,
                    )
                )
        return briefs

    async def get_original_or_none(self, file_id: int) -> FileOriginal | None:
        """``get_original`` without the stored-original requirement."""
        try:
            return await self.get_original(file_id)
        except FileContentUnavailableError:
            return None

    async def _original_head(self, original: FileOriginal, limit: int) -> tuple[bytes, bool]:
        """The first ``limit`` bytes of an original and whether more follow."""
        stream = await self.open_original(original)
        buffer = bytearray()
        try:
            async with aclosing(self._mapped_chunks(stream, original.file_id)) as chunks:
                async for chunk in chunks:
                    buffer.extend(chunk)
                    if len(buffer) >= limit:
                        break
        finally:
            await stream.aclose()
        return bytes(buffer[:limit]), len(buffer) >= limit

    async def _spreadsheet_card_table(
        self,
        original: FileOriginal,
        extension: str,
    ) -> TablePreview | None:
        stream = await self.open_original(original)
        if stream.total_size > CARD_SPREADSHEET_MAX_BYTES:
            await stream.aclose()
            return None
        try:
            async with spool_stream(
                self._mapped_chunks(stream, original.file_id),
                suffix=extension,
                limit=CARD_SPREADSHEET_MAX_BYTES,
            ) as spooled:
                return await self._run_cpu(spreadsheet_card_preview, spooled.path, extension)
        except StreamLimitExceeded:
            return None


def _table_schema(table: TablePreview) -> FileTablePreviewSchema:
    return FileTablePreviewSchema(
        sheet=table.sheet,
        rows=[list(row) for row in table.rows],
        truncated_rows=table.truncated_rows,
        truncated_cols=table.truncated_cols,
    )
