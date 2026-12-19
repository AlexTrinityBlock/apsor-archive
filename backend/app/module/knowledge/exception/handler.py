"""Register knowledge-domain errors with the global exception registry."""

from app.module.knowledge.exception.domain_error import (
    AiNotConfiguredError,
    AiProviderError,
    ChatUsageLimitExceededError,
    EmbeddingProviderError,
    EmbeddingUsageLimitExceededError,
    EmptyContentError,
    EndpointTestFailedError,
    FileContentUnavailableError,
    FileIndexingError,
    FileIndexRebuildActiveError,
    FileIndexRebuildNotActiveError,
    FileIndexRebuildNotFoundError,
    FileIndexUpToDateError,
    FileMoveRefusedError,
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
    IngestJobConflictError,
    IngestJobNotFoundError,
    IngestJobNotRetryableError,
    IngestSourceStaleError,
    IngestTargetChangedError,
    InvalidChunkWindowError,
    InvalidModelAssignmentError,
    InvalidPathError,
    InvalidProviderConfigError,
    InvalidQueryError,
    InvalidStorageCleanupError,
    InvalidTimelineRangeError,
    InvalidTrashRequestError,
    InvalidVectorSearchConfigError,
    InvalidVisionPromptError,
    KnowledgeError,
    LifeStoryReadOnlyError,
    MemoryAlreadyDeprecatedError,
    MemoryNotFoundError,
    MemorySupersedeTargetError,
    ModelProbeFailedError,
    MoveBusyError,
    OffsetChunkConflictError,
    PathNotFoundError,
    ProviderNotFoundError,
    ProviderNoticeNotFoundError,
    SearchTopKAbovePoolError,
    SharedCopyTooLargeError,
    ShareLimitReachedError,
    ShareNotFoundError,
    ShareRecipientInvalidError,
    SpreadsheetArchiveTooLargeError,
    StorageCleanupAccountNotFoundError,
    StorageCleanupActiveError,
    StorageCleanupNoticeNotFoundError,
    StorageCleanupPreviewChangedError,
    StorageCleanupPreviewExpiredError,
    StorageCleanupRunNotFoundError,
    StoryMemoryReadOnlyError,
    StoryMemoryTitleTakenError,
    SummaryNotEnoughMemoriesError,
    SummaryNotFoundError,
    SystemFolderLockedError,
    TextEditAmbiguousMatchError,
    TextEditBusyError,
    TextEditEmptyResultError,
    TextEditFileNotFoundError,
    TextEditIngestFailedError,
    TextEditNoChangeError,
    TextEditNoMatchError,
    TextEditNotTextError,
    TextEditOverwriteRefusedError,
    TextEditPathExistsError,
    TextEditTooLargeError,
    TextEditUnsupportedTypeError,
    TooManyChunksError,
    TrashChangedError,
    TrashEntryBusyError,
    TrashEntryNotFoundError,
    TrashFileNotFoundError,
    TrashRestoreConflictError,
    TreePathConflictError,
    UnsupportedFileTypeError,
    UrlDownloadBlockedAddressError,
    UrlDownloadCanceledError,
    UrlDownloadFailedError,
    UrlDownloadHttpError,
    UrlDownloadInvalidUrlError,
    UrlDownloadNotFoundError,
    UrlDownloadTimeoutError,
    UrlDownloadTooLargeError,
    UrlDownloadUnsupportedTypeError,
    VisionExtractionError,
)
from app.shared.exception.registry import ExceptionRegistry


def register_exceptions() -> None:
    """Map each domain error to an HTTP status and a stable error code."""
    ExceptionRegistry.register(FileRecordNotFoundError, 404, "file_not_found")
    ExceptionRegistry.register(FileIndexingError, 409, "file_indexing")
    ExceptionRegistry.register(MemoryNotFoundError, 404, "memory_not_found")
    ExceptionRegistry.register(SummaryNotFoundError, 404, "summary_not_found")
    ExceptionRegistry.register(InvalidPathError, 422, "invalid_path")
    ExceptionRegistry.register(InvalidProviderConfigError, 422, "invalid_provider_config")
    ExceptionRegistry.register(ProviderNotFoundError, 404, "provider_not_found")
    ExceptionRegistry.register(
        ProviderNoticeNotFoundError,
        404,
        "provider_notice_not_found",
    )
    ExceptionRegistry.register(PathNotFoundError, 404, "path_not_found")
    ExceptionRegistry.register(FileContentUnavailableError, 404, "file_content_unavailable")
    ExceptionRegistry.register(FileRangeNotSatisfiableError, 416, "range_not_satisfiable")
    ExceptionRegistry.register(FileThumbnailNotFoundError, 404, "thumbnail_not_found")
    ExceptionRegistry.register(FileStorageUnavailableError, 503, "storage_unavailable")
    ExceptionRegistry.register(UnsupportedFileTypeError, 422, "unsupported_file_type")
    ExceptionRegistry.register(FileTooLargeError, 413, "file_too_large")
    ExceptionRegistry.register(
        SpreadsheetArchiveTooLargeError, 413, "spreadsheet_archive_too_large"
    )
    ExceptionRegistry.register(FileVersionConflictError, 409, "file_version_conflict")
    ExceptionRegistry.register(EmptyContentError, 422, "empty_content")
    ExceptionRegistry.register(VisionExtractionError, 502, "vision_extraction_failed")
    ExceptionRegistry.register(TooManyChunksError, 422, "too_many_chunks")
    ExceptionRegistry.register(InvalidQueryError, 422, "invalid_query")
    ExceptionRegistry.register(SearchTopKAbovePoolError, 400, "invalid_request")
    ExceptionRegistry.register(InvalidVectorSearchConfigError, 400, "invalid_request")
    ExceptionRegistry.register(InvalidChunkWindowError, 422, "invalid_chunk_window")
    ExceptionRegistry.register(OffsetChunkConflictError, 422, "offset_chunk_conflict")
    ExceptionRegistry.register(InvalidTimelineRangeError, 422, "invalid_timeline_range")
    ExceptionRegistry.register(MemoryAlreadyDeprecatedError, 409, "memory_already_deprecated")
    ExceptionRegistry.register(MemorySupersedeTargetError, 409, "memory_supersede_target_invalid")
    ExceptionRegistry.register(StoryMemoryReadOnlyError, 403, "story_memory_read_only")
    ExceptionRegistry.register(LifeStoryReadOnlyError, 403, "life_story_read_only")
    ExceptionRegistry.register(StoryMemoryTitleTakenError, 409, "story_memory_title_taken")
    ExceptionRegistry.register(SummaryNotEnoughMemoriesError, 422, "not_enough_memories")
    ExceptionRegistry.register(AiNotConfiguredError, 503, "ai_not_configured")
    ExceptionRegistry.register(AiProviderError, 502, "ai_provider_error")
    ExceptionRegistry.register(ChatUsageLimitExceededError, 429, "usage_limit_exceeded")
    ExceptionRegistry.register(EmbeddingProviderError, 502, "embedding_provider_error")
    ExceptionRegistry.register(
        EmbeddingUsageLimitExceededError,
        429,
        "embedding_usage_limit_exceeded",
    )
    ExceptionRegistry.register(TreePathConflictError, 409, "tree_path_conflict")
    ExceptionRegistry.register(SystemFolderLockedError, 409, "system_folder_locked")
    ExceptionRegistry.register(TrashEntryNotFoundError, 404, "trash_entry_not_found")
    ExceptionRegistry.register(TrashFileNotFoundError, 404, "trash_file_not_found")
    ExceptionRegistry.register(TrashEntryBusyError, 409, "trash_entry_busy")
    ExceptionRegistry.register(TrashRestoreConflictError, 409, "trash_restore_conflict")
    ExceptionRegistry.register(TrashChangedError, 409, "trash_changed")
    ExceptionRegistry.register(InvalidTrashRequestError, 422, "invalid_trash_request")
    ExceptionRegistry.register(StorageCleanupActiveError, 409, "storage_cleanup_active")
    ExceptionRegistry.register(
        StorageCleanupRunNotFoundError, 404, "storage_cleanup_run_not_found"
    )
    ExceptionRegistry.register(
        StorageCleanupAccountNotFoundError, 404, "storage_cleanup_account_not_found"
    )
    ExceptionRegistry.register(InvalidStorageCleanupError, 422, "invalid_storage_cleanup")
    ExceptionRegistry.register(
        StorageCleanupPreviewExpiredError, 409, "storage_cleanup_preview_expired"
    )
    ExceptionRegistry.register(
        StorageCleanupPreviewChangedError, 409, "storage_cleanup_preview_changed"
    )
    ExceptionRegistry.register(FileVersionCleanedUpError, 404, "file_version_cleaned_up")
    ExceptionRegistry.register(
        StorageCleanupNoticeNotFoundError, 404, "storage_cleanup_notice_not_found"
    )
    ExceptionRegistry.register(FolderCopyTooLargeError, 422, "folder_copy_too_large")
    ExceptionRegistry.register(FileMoveRefusedError, 409, "file_move_refused")
    ExceptionRegistry.register(IngestJobNotFoundError, 404, "ingest_job_not_found")
    ExceptionRegistry.register(IngestJobConflictError, 409, "ingest_job_conflict")
    ExceptionRegistry.register(IngestJobNotRetryableError, 409, "ingest_job_not_retryable")
    ExceptionRegistry.register(IngestSourceStaleError, 409, "ingest_source_stale")
    ExceptionRegistry.register(IngestTargetChangedError, 409, "ingest_target_changed")
    ExceptionRegistry.register(MoveBusyError, 409, "move_busy")
    ExceptionRegistry.register(InvalidVisionPromptError, 422, "invalid_vision_prompt")
    ExceptionRegistry.register(FileIndexRebuildActiveError, 409, "file_index_rebuild_active")
    ExceptionRegistry.register(FileIndexUpToDateError, 409, "file_index_up_to_date")
    ExceptionRegistry.register(FileIndexRebuildNotFoundError, 404, "file_index_rebuild_not_found")
    ExceptionRegistry.register(
        FileIndexRebuildNotActiveError,
        409,
        "file_index_rebuild_not_active",
    )
    ExceptionRegistry.register(
        InvalidModelAssignmentError,
        422,
        "invalid_model_assignment",
    )
    ExceptionRegistry.register(ModelProbeFailedError, 422, "model_probe_failed")
    ExceptionRegistry.register(EndpointTestFailedError, 422, "endpoint_test_failed")
    ExceptionRegistry.register(ShareNotFoundError, 404, "share_not_found")
    ExceptionRegistry.register(ShareRecipientInvalidError, 422, "share_recipient_invalid")
    ExceptionRegistry.register(ShareLimitReachedError, 422, "share_limit_reached")
    ExceptionRegistry.register(FolderDownloadTooLargeError, 422, "folder_download_too_large")
    ExceptionRegistry.register(SharedCopyTooLargeError, 422, "shared_copy_too_large")
    ExceptionRegistry.register(TextEditUnsupportedTypeError, 422, "text_edit_unsupported_type")
    ExceptionRegistry.register(TextEditNotTextError, 422, "text_edit_not_text")
    ExceptionRegistry.register(TextEditFileNotFoundError, 404, "text_edit_file_not_found")
    ExceptionRegistry.register(TextEditOverwriteRefusedError, 409, "text_edit_overwrite_refused")
    ExceptionRegistry.register(TextEditPathExistsError, 409, "text_edit_path_exists")
    ExceptionRegistry.register(FileVersionReplacedError, 409, "file_version_replaced")
    ExceptionRegistry.register(TextEditNoMatchError, 409, "text_edit_no_match")
    ExceptionRegistry.register(TextEditAmbiguousMatchError, 409, "text_edit_ambiguous_match")
    ExceptionRegistry.register(TextEditNoChangeError, 422, "text_edit_no_change")
    ExceptionRegistry.register(TextEditEmptyResultError, 422, "text_edit_empty_result")
    ExceptionRegistry.register(TextEditTooLargeError, 413, "text_edit_too_large")
    ExceptionRegistry.register(TextEditBusyError, 409, "text_edit_busy")
    ExceptionRegistry.register(TextEditIngestFailedError, 502, "text_edit_ingest_failed")
    ExceptionRegistry.register(UrlDownloadNotFoundError, 404, "url_download_not_found")
    ExceptionRegistry.register(UrlDownloadInvalidUrlError, 422, "url_download_invalid_url")
    ExceptionRegistry.register(UrlDownloadBlockedAddressError, 422, "url_download_blocked_address")
    ExceptionRegistry.register(UrlDownloadTooLargeError, 413, "url_download_too_large")
    ExceptionRegistry.register(UrlDownloadHttpError, 502, "url_download_http_error")
    ExceptionRegistry.register(UrlDownloadTimeoutError, 504, "url_download_timeout")
    ExceptionRegistry.register(UrlDownloadCanceledError, 409, "url_download_canceled")
    ExceptionRegistry.register(
        UrlDownloadUnsupportedTypeError, 422, "url_download_unsupported_type"
    )
    ExceptionRegistry.register(UrlDownloadFailedError, 502, "url_download_failed")
    ExceptionRegistry.register(KnowledgeError, 500, "knowledge_error")
