"""Schemas for files, chunks, and the File Library tree listing."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

IngestJobStatus = Literal[
    "queued",
    "parsing",
    "chunking",
    "embedding",
    "summarizing",
    "ready",
    "failed",
]
IngestSourceKind = Literal["upload", "text", "reingest"]

# Content length cap at Pydantic parse time; the service's max_text_bytes
# (2 MiB) is still the final byte limit.
MAX_TEXT_CONTENT_CHARS = 2_000_000


class FileThumbnailSchema(BaseModel):
    """A ready WebP thumbnail: its cache-busting version and pixel size."""

    model_config = ConfigDict(frozen=True)

    version: str = Field(description="First 16 hex characters of the thumbnail SHA-256.")
    width: int
    height: int


class FileTablePreviewSchema(BaseModel):
    """The top-left cells of a CSV or worksheet for a chat file card (UI only)."""

    model_config = ConfigDict(frozen=True)

    sheet: str | None = None
    rows: list[list[str]]
    truncated_rows: bool
    truncated_cols: bool


class FileCardPreviewSchema(BaseModel):
    """Live preview data for a chat file card: text lines or a small table.

    Agent tool results store it as UI-only card data; it never enters the
    model context or a public API response.
    """

    model_config = ConfigDict(frozen=True)

    text: str | None = None
    text_truncated: bool = False
    table: FileTablePreviewSchema | None = None


class FilePreviewTextSchema(BaseModel):
    """The first lines of a text or Markdown file for its File Library tile."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    text: str | None = Field(
        default=None,
        description=(
            "The file's first lines (at most 24 lines and 600 characters, cut on a "
            "line boundary), or null when the file has no live text preview."
        ),
    )
    truncated: bool = Field(
        default=False,
        description="Whether the file continues past the returned text.",
    )


class FileSchema(BaseModel):
    """File metadata returned by the API."""

    model_config = ConfigDict(frozen=True)

    id: int
    raw_file_path: str
    file_name: str
    extension: str
    mime_type: str
    size_bytes: int
    version: int
    supersedes_file_id: int | None
    is_current: bool
    total_chunks: int
    has_original: bool
    ai_summary: str | None
    ai_tags: list[str]
    document_type: str
    extraction_method: str
    vision_prompt_sha256: str | None
    vision_prompt_mode: Literal["image", "document"] | None
    vision_description_language: str | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
    thumbnail: FileThumbnailSchema | None = None


class FileTextCreateSchema(BaseModel):
    """Create a text file directly; used by the UI and tests."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(min_length=1, max_length=MAX_TEXT_CONTENT_CHARS)
    occurred_at: datetime | None = None


class FileTextUpdateSchema(BaseModel):
    """Update an existing Markdown file; expected_version provides optimistic locking."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MAX_TEXT_CONTENT_CHARS)
    expected_version: int = Field(ge=1)


class IngestJobSchema(BaseModel):
    """Durable ingestion job state and progress for one file path."""

    model_config = ConfigDict(frozen=True)

    id: int
    file_id: int | None
    # The id a text job reserved for the file version it will publish.
    target_file_id: int | None = None
    source_file_id: int | None
    source_kind: IngestSourceKind
    path: str
    file_name: str
    mime_type: str
    size_bytes: int
    occurred_at: datetime | None
    status: IngestJobStatus
    stage: str | None
    progress_pct: int
    stage_done: int | None
    stage_total: int | None
    stage_unit: str | None
    chunks_total: int | None
    chunks_embedded: int | None
    error_code: str | None
    error_detail: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class IngestProgressEventSchema(BaseModel):
    """Compact, pub/sub-safe progress for one job.

    It deliberately omits the archive path, file name, MIME type, size, payload
    storage, and every other archive-content field. ``from_attributes`` lets the
    worker and the SSE snapshot build it directly from either the ORM row or the
    public ``IngestJobSchema``.
    """

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: int
    status: IngestJobStatus
    stage: str | None
    progress_pct: int
    stage_done: int | None
    stage_total: int | None
    stage_unit: str | None
    chunks_total: int | None
    chunks_embedded: int | None
    file_id: int | None
    error_code: str | None
    error_detail: str | None
    updated_at: datetime


class IngestJobListSchema(BaseModel):
    """A page of active and recent ingestion jobs."""

    model_config = ConfigDict(frozen=True)

    total_results: int
    jobs: list[IngestJobSchema]


class FolderCreateSchema(BaseModel):
    """Create one folder and any missing ancestors.

    Empty values reach the service so they become the stable ``invalid_path``
    domain error instead of a generic schema-validation error.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=1024)


# The roles a system folder can carry (``folder.system_role``).
SystemFolderRole = Literal["chat_upload", "downloads"]


class DirectorySchema(BaseModel):
    """One directory in a path listing."""

    model_config = ConfigDict(frozen=True)

    # The folder's stable id (the agent lists it as ``folder:<id> <path>``).
    id: int
    path: str
    name: str
    depth: int
    # Set on the account's system folders (found by role, never by name):
    # pinned first, shown with a localized label, never renamed, moved, or
    # deleted. ``None`` for every ordinary folder.
    system_role: SystemFolderRole | None


class FileBriefSchema(BaseModel):
    """Name, type, and size of one readable file id (a chat upload's reference).

    ``indexed`` is false while the id is reserved by a queued upload whose
    version the worker has not published yet.
    """

    model_config = ConfigDict(frozen=True)

    id: int
    file_name: str
    raw_file_path: str
    mime_type: str
    size_bytes: int
    indexed: bool


class ChatUploadSchema(BaseModel):
    """One file uploaded from the chat composer into the chat-upload folder.

    ``file_id`` is reserved at once, so the message can name the file while
    ``job_id`` is still being ingested.
    """

    model_config = ConfigDict(frozen=True)

    file_id: int
    job_id: int
    folder: DirectorySchema
    path: str
    file_name: str
    mime_type: str
    size_bytes: int


class ChatUploadFolderSchema(BaseModel):
    """The account's chat-upload folder, or ``null`` before the first upload."""

    model_config = ConfigDict(frozen=True)

    folder: DirectorySchema | None


class FolderRenameSchema(BaseModel):
    """Rename one folder in place; the parent folder never changes."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=1024)
    new_name: str = Field(max_length=255)


class FolderMoveSchema(BaseModel):
    """Move one folder subtree to a complete destination path."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=1024)
    target_path: str = Field(max_length=1024)


class FolderCopySchema(BaseModel):
    """Copy one folder subtree to a complete destination path."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=1024)
    target_path: str = Field(max_length=1024)


class FolderMutationSchema(BaseModel):
    """Result of a rename, move, or copy operation."""

    model_config = ConfigDict(frozen=True)

    folder: DirectorySchema
    affected_folders: int
    affected_files: int


class MovedFileSchema(BaseModel):
    """One file a library move carries, by id (internal; not an HTTP contract)."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    from_path: str
    to_path: str


class FileMoveResultSchema(BaseModel):
    """What one ``move_file_directory`` call did, or would do in a preview.

    Internal to the agent tool; not an HTTP contract. ``files`` is capped
    (``files_truncated``); the counts always cover every moved row.
    ``merge_into`` names the existing folder a folder merged into.
    """

    model_config = ConfigDict(frozen=True)

    kind: Literal["file", "folder"]
    from_path: str
    to_path: str
    file_id: int | None = None
    moved_files: int
    moved_folders: int
    merge_into: str | None = None
    created_folders: list[str] = Field(default_factory=list)
    files: list[MovedFileSchema] = Field(default_factory=list)
    files_truncated: bool = False
    # Accounts (display names) that can see the moved items only after, or
    # only before, the move: a folder share covers the destination but not
    # the source, or the other way round. Shares of a file or of a folder that
    # moves along stay with it and never appear here.
    access_gained: list[str] = Field(default_factory=list)
    access_lost: list[str] = Field(default_factory=list)
    # A digest of exactly what the move covers (rows, newest change, access
    # changes): an approval carries it, and the approved call refuses with
    # ``approval_stale`` when it no longer matches.
    fingerprint: str = ""


class FileMoveSchema(BaseModel):
    """Move one current file to another logical path."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=1024)


class FileCopySchema(BaseModel):
    """Copy one current file to a new logical path."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=1024)


class FileRenameSchema(BaseModel):
    """Rename one current file without changing its parent folder."""

    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(min_length=1, max_length=255)


class FileReingestSchema(BaseModel):
    """Re-extract a current vision-capable file as a new version."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class LibraryDeleteSchema(BaseModel):
    """Batch delete selection of current files and whole folder trees."""

    model_config = ConfigDict(extra="forbid")

    file_ids: list[int] = Field(default_factory=list, max_length=1000)
    folder_paths: list[str] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def _require_selection(self) -> Self:
        if not self.file_ids and not self.folder_paths:
            raise ValueError("Select at least one file or folder.")
        return self


class LibraryDeleteResultSchema(BaseModel):
    """Deletion counts and identifiers returned by one atomic batch delete."""

    model_config = ConfigDict(frozen=True)

    deleted_file_ids: list[int]
    deleted_folder_paths: list[str]
    deleted_files: int
    deleted_folders: int
    trash_entry_ids: list[int] = Field(
        default_factory=list,
        description=(
            "The paper basket entries this delete created, one per selected file or "
            "top-level folder; restore them to undo the delete."
        ),
    )


class ChunkSchema(BaseModel):
    """One chunk in a read window."""

    model_config = ConfigDict(frozen=True)

    chunk: int
    content: str
    char_count: int
    token_count: int
    is_current: bool
    # The 1-based pages (PDF page, PPTX slide, DOCX page as last laid out by
    # Word) the chunk's text came from; NULL when unknown.
    page_start: int | None = None
    page_end: int | None = None
    # The half-open ``[char_start, char_end)`` range this chunk covers
    # (0-based): offsets into the file's decoded original for a plain-text
    # file, into the extracted text otherwise; NULL when unknown.
    char_start: int | None = None
    char_end: int | None = None


class ChunkGrepHitSchema(BaseModel):
    """One chunk that contains the searched text, with a snippet around it."""

    model_config = ConfigDict(frozen=True)

    chunk: int
    snippet: str
    match_count: int
    terms: list[str]
    # For a verbatim result, the snippet is exactly ``original[start:end]``
    # around the first hit; NULL for a whitespace-collapsed snippet.
    snippet_char_start: int | None = None
    snippet_char_end: int | None = None
    # The 1-based pages (PDF page, PPTX slide, DOCX page as last laid out by
    # Word) the chunk's text came from; NULL when unknown.
    page_start: int | None = None
    page_end: int | None = None
    # The half-open ``[char_start, char_end)`` range this chunk covers
    # (0-based): offsets into the file's decoded original for a plain-text
    # file, into the extracted text otherwise; NULL when unknown.
    char_start: int | None = None
    char_end: int | None = None


class FileGrepSchema(BaseModel):
    """Chunks of one file that contain a literal substring."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    raw_file_path: str
    file_name: str
    total_chunks: int
    query: str
    terms: list[str]
    matches: list[ChunkGrepHitSchema]
    has_more: bool
    # The length in characters of the text the chunks were cut from; NULL
    # when unknown.
    total_chars: int | None = None
    # False when the chunks were cut just now from the file's latest text
    # because the index does not hold that text yet (an ingestion still
    # running, or a text file without stored chunks). The numbering is the
    # one the indexer will store.
    indexed: bool = True
    # True when every chunk's content (or every snippet) is the exact slice
    # of the file's stored original at its range: no whitespace change, no
    # re-wrapping. A plain-text file's text copied from it matches the file.
    verbatim: bool = False


class FileChunksSchema(BaseModel):
    """The response of the read_file tool."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    raw_file_path: str
    file_name: str
    update_time: datetime
    total_chunks: int
    chunk_start: int
    chunk_end: int
    chunks: list[ChunkSchema]
    # The length in characters of the text the chunks were cut from; NULL
    # when unknown.
    total_chars: int | None = None
    # False when the chunks were cut just now from the file's latest text
    # because the index does not hold that text yet (an ingestion still
    # running, or a text file without stored chunks). The numbering is the
    # one the indexer will store.
    indexed: bool = True
    # True when every chunk's content (or every snippet) is the exact slice
    # of the file's stored original at its range: no whitespace change, no
    # re-wrapping. A plain-text file's text copied from it matches the file.
    verbatim: bool = False


class ChunkSpanSchema(BaseModel):
    """One chunk's half-open ``[offset_start, offset_end)`` in the file's text."""

    model_config = ConfigDict(frozen=True)

    chunk: int
    offset_start: int
    offset_end: int
    page_start: int | None = None
    page_end: int | None = None


class FileTextReadSchema(BaseModel):
    """One contiguous slice of a file version's text (the agent's read_file).

    ``text`` is ``file_text[offset_start:offset_end]``, never chunk text and
    never repeated at a seam. The file's text is a plain-text file's decoded
    original (``verbatim``) or, for every other format, the extracted text
    rebuilt from its windows. The shared coordinate fields follow
    ``app.shared.text.read_slice``; the seam fields follow
    ``file_text_domain.seams``. ``chunk_span`` is the chunk a chunk or page
    read started at, with its own range.
    """

    model_config = ConfigDict(frozen=True)

    file_id: int
    raw_file_path: str
    file_name: str
    total_chunks: int
    indexed: bool = True
    verbatim: bool = False
    # False when this id is an older version of the file (an id reads its own
    # version), so the agent's result can say so.
    is_current: bool = True
    text: str
    total_chars: int
    offset_start: int
    offset_end: int
    show_char_length: int
    requested_char_length: int
    truncated: bool
    next_offset: int | None
    notes: list[str]
    spans: list[ChunkSpanSchema]
    seam_offsets: list[int]
    overlap_prev_chars: int
    overlap_next_chars: int
    chunk_start: int | None
    chunk_end: int | None
    page_start: int | None
    page_end: int | None
    chunk_span: ChunkSpanSchema | None = None


class FilePageLocationSchema(BaseModel):
    """Where one page of the original document starts among a file's chunks.

    ``chunk`` is the lowest chunk whose page range covers ``page`` (``None``
    when none does); ``first_page`` / ``last_page`` are the file's known page
    span, both ``None`` when the file records no pages.
    """

    model_config = ConfigDict(frozen=True)

    file_id: int
    page: int
    chunk: int | None
    first_page: int | None
    last_page: int | None


class PathFileSchema(BaseModel):
    """One file in a path listing."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    raw_file_path: str
    file_name: str
    total_chunks: int
    size_bytes: int
    has_original: bool
    update_time: datetime
    thumbnail: FileThumbnailSchema | None = None


class PathListingSchema(BaseModel):
    """The response of the read_path tool."""

    model_config = ConfigDict(frozen=True)

    path: str
    fuzzy_search: str | None
    directories: list[DirectorySchema]
    files: list[PathFileSchema]


class FileListSchema(BaseModel):
    """A small collection envelope for browse screens."""

    model_config = ConfigDict(frozen=True)

    total_results: int
    files: list[PathFileSchema]


class TextEditPreviewSchema(BaseModel):
    """What one ``text_edit`` call would do, decided without writing (internal).

    The approval card shows it when the account asks before writing files.
    """

    model_config = ConfigDict(frozen=True)

    action: Literal["created", "edited"]
    path: str
    file_id: int | None = None
    current_version: int | None = None
    size_bytes: int
    lines_removed: int
    lines_added: int
    folders_to_create: list[str] = Field(default_factory=list)


class TextEditResultSchema(BaseModel):
    """The outcome of one agent ``text_edit`` call (internal; not an HTTP contract).

    ``status`` is ``ready`` when the durable ingestion job published the new
    version within the tool's wait (``file`` is then that version and
    ``preview`` its chat-card preview), or ``indexing`` when the job is still
    running: the content is stored and queued, and the File Library shows it
    once the worker publishes it.
    """

    model_config = ConfigDict(frozen=True)

    action: Literal["created", "edited"]
    status: Literal["ready", "indexing"]
    path: str
    size_bytes: int
    job_id: int
    previous_file_id: int | None = None
    # The id of the new version: ``file.id`` when ready, and while indexing
    # the id the job reserved for it, which read_file can already open.
    file_id: int | None = None
    # The edited lines with a little context, verbatim (``None`` when created).
    snippet: str | None = None
    file: FileSchema | None = None
    preview: FileCardPreviewSchema | None = None
