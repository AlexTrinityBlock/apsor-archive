"""Domain errors for the knowledge slice."""


class KnowledgeError(Exception):
    """Base class for every knowledge-domain failure."""


class FileRecordNotFoundError(KnowledgeError):
    def __init__(self, file_id: int) -> None:
        super().__init__(f"File {file_id} was not found.")


class MemoryNotFoundError(KnowledgeError):
    def __init__(self, memory_id: int) -> None:
        super().__init__(f"Memory {memory_id} was not found.")


class SummaryNotFoundError(KnowledgeError):
    def __init__(self, summary_id: int) -> None:
        super().__init__(f"Summary {summary_id} was not found.")


class InvalidPathError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidProviderConfigError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class ProviderNotFoundError(KnowledgeError):
    def __init__(self, provider_id: int) -> None:
        super().__init__(f"Provider {provider_id} was not found.")


class ProviderNoticeNotFoundError(KnowledgeError):
    def __init__(self, notice_id: int) -> None:
        super().__init__(f"Provider error notice {notice_id} was not found.")


class PathNotFoundError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(f"Path {path} was not found.")


class FileContentUnavailableError(KnowledgeError):
    def __init__(self, file_id: int) -> None:
        super().__init__(f"File {file_id} has no stored original bytes.")


class FileRangeNotSatisfiableError(KnowledgeError):
    """A byte range of an original lies outside the stored object.

    ``response_headers`` lets the shared error envelope answer with the
    ``Content-Range: bytes */size`` header RFC 9110 asks for when the size is
    known.
    """

    def __init__(self, file_id: int, size: int | None = None) -> None:
        super().__init__(f"The requested byte range is outside file {file_id}.")
        self.size = size
        self.response_headers = {"Content-Range": f"bytes */{size}"} if size is not None else {}


class FileThumbnailNotFoundError(KnowledgeError):
    """The file exists but has no ready thumbnail."""

    def __init__(self, file_id: int) -> None:
        super().__init__(f"File {file_id} has no thumbnail.")


class FileStorageUnavailableError(KnowledgeError):
    """The object-storage backend could not be reached.

    The message is deliberately generic; provider, bucket, and credential
    details must never reach an API response or a log record.
    """

    def __init__(self) -> None:
        super().__init__("Object storage is temporarily unavailable.")


class UnsupportedFileTypeError(KnowledgeError):
    def __init__(self, extension: str) -> None:
        super().__init__(f"Unsupported file type: {extension or '(none)'}.")


class FileTooLargeError(KnowledgeError):
    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"File size {size} exceeds the {limit}-byte limit.")


class SpreadsheetArchiveTooLargeError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class FileVersionConflictError(KnowledgeError):
    def __init__(self, file_id: int, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"File {file_id} is at version {actual_version}; "
            f"the client expected version {expected_version}."
        )


class EmptyContentError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__("The document contains no extractable text.")


class VisionExtractionError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(f"Vision extraction failed: {detail}")


class TooManyChunksError(KnowledgeError):
    def __init__(self, count: int, limit: int) -> None:
        super().__init__(f"Document produced {count} chunks; the limit is {limit}.")


class InvalidQueryError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidChunkWindowError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidTimelineRangeError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class MemoryAlreadyDeprecatedError(KnowledgeError):
    def __init__(self, memory_id: int) -> None:
        super().__init__(f"Memory {memory_id} is already deprecated.")


class StoryMemoryReadOnlyError(KnowledgeError):
    """A story memory is the librarians' central story: only root changes it."""

    def __init__(self, memory_id: int) -> None:
        self.memory_id = memory_id
        super().__init__(
            f"Memory {memory_id} is a story memory. Story memories are read-only; "
            "only root edits the central story."
        )


class StoryMemoryTitleTakenError(KnowledgeError):
    """Story memory titles are unique per locale (the seed's natural key)."""

    def __init__(self, title: str) -> None:
        super().__init__(f"A story memory titled {title!r} already exists in this language.")


class MemorySupersedeTargetError(KnowledgeError):
    def __init__(self, memory_id: int) -> None:
        super().__init__(f"Memory {memory_id} cannot be superseded.")


class SummaryNotEnoughMemoriesError(KnowledgeError):
    def __init__(self, count: int, minimum: int) -> None:
        super().__init__(f"Only {count} memories are available; at least {minimum} are required.")


class AiNotConfiguredError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__("No DeepSeek API key is configured for this instance.")


class AiProviderError(KnowledgeError):
    """A chat or extraction provider call that did not produce a usable result.

    The optional fields carry diagnostic context for logs. They never contain
    credentials or prompt content; they describe the transport failure so an
    operator can distinguish a temporary upstream outage from a bad key or an
    invalid request.
    """

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        provider_request_id: str | None = None,
        provider_error_code: str | None = None,
        provider_error_type: str | None = None,
        provider_error_message: str | None = None,
    ) -> None:
        super().__init__(f"The AI provider failed: {detail}")
        self.status_code = status_code
        self.retryable = retryable
        self.provider_request_id = provider_request_id
        self.provider_error_code = provider_error_code
        self.provider_error_type = provider_error_type
        self.provider_error_message = provider_error_message


class AiContextWindowError(AiProviderError):
    """The provider rejected a request because its context was too long."""

    def __init__(self) -> None:
        super().__init__("context window exceeded")


class EmbeddingProviderError(KnowledgeError):
    """An embedding call that did not produce usable vectors.

    ``status_code`` carries the upstream HTTP status when one exists. It never
    contains credentials or input text; callers use it to distinguish an
    authentication failure (401/403, recoverable after a provider refresh) from
    a transient transport error.
    """

    def __init__(self, detail: str, *, status_code: int | None = None) -> None:
        super().__init__(f"The embedding provider failed: {detail}")
        self.status_code = status_code


class EmbeddingConfigurationChangedError(EmbeddingProviderError):
    """A refreshed provider changed model or dimension in the middle of a job.

    Mixing two vector spaces inside one file would make its vectors incoherent,
    so the durable job fails and is retried with the new configuration. This is
    the only embedding failure that fails an ingestion job; provider outages,
    billing, quota, and allowance failures leave the chunks pending instead.
    """


class EmbeddingUsageLimitExceededError(KnowledgeError):
    """Strict ingestion cannot embed because the account allowance is spent."""

    DETAIL = (
        "The account has reached its embedding character allowance. "
        "Ask the administrator to top it up or reset it."
    )

    def __init__(self) -> None:
        super().__init__(self.DETAIL)


class ChatUsageLimitExceededError(KnowledgeError):
    """A background chat provider call cannot start because chat is spent."""

    DETAIL = (
        "The account has reached its chat token allowance. "
        "Ask the administrator to top it up or reset it."
    )

    def __init__(self) -> None:
        super().__init__(self.DETAIL)


class TreePathConflictError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(f"Path {path} is already occupied by a different node kind.")


class FolderCopyTooLargeError(KnowledgeError):
    def __init__(self, files: int, total_bytes: int) -> None:
        super().__init__(
            f"Folder copy needs {files} files / {total_bytes} bytes; "
            "split the folder or copy a smaller subtree."
        )


class IngestJobNotFoundError(KnowledgeError):
    def __init__(self, job_id: int) -> None:
        super().__init__(f"Ingestion job {job_id} was not found.")


class IngestJobConflictError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(f"Path {path} already has an active ingestion job.")


class IngestJobNotRetryableError(KnowledgeError):
    def __init__(self, job_id: int, detail: str) -> None:
        super().__init__(f"Ingestion job {job_id} cannot be retried: {detail}")


class InvalidVisionPromptError(KnowledgeError):
    """The submitted vision prompt failed save-time validation."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class IngestSourceStaleError(KnowledgeError):
    """The source file changed or moved before re-ingest publication."""

    def __init__(self, file_id: int) -> None:
        super().__init__(f"File {file_id} changed or moved while its re-ingest was running.")


class InvalidModelAssignmentError(KnowledgeError):
    """A submitted endpoint assignment cannot be saved as requested.

    The detail names the slot (``primary`` or ``auxiliary``) and the reason; it
    never contains a key, a full base URL, or provider response text.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class ModelProbeFailedError(KnowledgeError):
    """A changed endpoint slot failed its mandatory connection probe."""

    def __init__(self, slot: str, detail: str) -> None:
        super().__init__(f"{slot}: {detail}")
        self.slot = slot
        self.detail = detail


class EndpointTestFailedError(KnowledgeError):
    """An AI endpoint failed the connection test that every save runs.

    The detail carries the provider's HTTP status code and error class when
    known, and the probe's clipped, key-redacted message. Nothing is saved.
    """

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        error_type: str | None = None,
    ) -> None:
        parts = [
            part
            for part in (
                f"HTTP {status_code}" if status_code is not None else None,
                error_type,
            )
            if part
        ]
        prefix = f" ({', '.join(parts)})" if parts else ""
        super().__init__(f"The endpoint test failed{prefix}: {detail}")
        self.status_code = status_code
        self.error_type = error_type


class ShareNotFoundError(KnowledgeError):
    """The share does not exist, or is not addressed to (or owned by) the caller."""

    def __init__(self, share_id: int) -> None:
        super().__init__(f"Share {share_id} was not found.")


class ShareRecipientInvalidError(KnowledgeError):
    """The recipient is the owner, unknown, or a disabled account."""

    def __init__(self) -> None:
        super().__init__("Choose another active account to share with.")


class ShareLimitReachedError(KnowledgeError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"An item can be shared with at most {limit} accounts.")


class FolderDownloadTooLargeError(KnowledgeError):
    def __init__(self, files: int, total_bytes: int) -> None:
        super().__init__(
            f"The folder holds {files} files ({total_bytes} bytes), more than one "
            "download may contain."
        )


class SharedCopyTooLargeError(KnowledgeError):
    def __init__(self, files: int, total_bytes: int) -> None:
        super().__init__(
            f"The shared folder holds {files} files ({total_bytes} bytes), more than "
            "one copy may contain."
        )


class FileIndexRebuildActiveError(KnowledgeError):
    """The account already has a queued, running, or paused index rebuild."""

    def __init__(self) -> None:
        super().__init__("An index rebuild is already in progress for this archive.")


class FileIndexUpToDateError(KnowledgeError):
    """Every current file already uses the configured index profile."""

    def __init__(self) -> None:
        super().__init__("The file index already uses the current settings.")


class FileIndexRebuildNotFoundError(KnowledgeError):
    def __init__(self, job_id: int) -> None:
        super().__init__(f"Index rebuild {job_id} was not found.")


class FileIndexRebuildNotActiveError(KnowledgeError):
    """The rebuild is not in a state that allows the requested change."""

    def __init__(self, job_id: int) -> None:
        super().__init__(f"Index rebuild {job_id} cannot be changed in its current state.")


# --- text_edit (the agent's plain-text write tool) ------------------------------------
# The messages are read by the model as tool errors, so each says what to do next.


class TextEditUnsupportedTypeError(KnowledgeError):
    def __init__(self, extension: str, allowed: list[str]) -> None:
        super().__init__(
            f"text_edit writes plain-text files only; {extension or '(no extension)'} "
            f"is not one. Use one of: {', '.join(allowed)}."
        )


class TextEditNotTextError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(
            f"{path} is not a UTF-8 text file (it is binary or uses another encoding), "
            "so text_edit cannot change it."
        )


class TextEditFileNotFoundError(KnowledgeError):
    def __init__(self, path: str, similar: tuple[str, ...] = ()) -> None:
        hint = (
            f" Similar existing files: {', '.join(similar)}."
            if similar
            else " No file with a similar name exists."
        )
        super().__init__(
            f"File {path} was not found, so old_str cannot be replaced in it.{hint} "
            "Check the path, or pass an empty old_str to create a new file."
        )
        self.similar = similar


class TextEditOverwriteRefusedError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(
            f"File {path} already exists and old_str is empty. text_edit never overwrites "
            "a whole file blindly: pass the exact text to replace as old_str (the whole "
            "current content to rewrite the file)."
        )


class TextEditNoMatchError(KnowledgeError):
    """``nearest`` is verbatim current text the tool quotes beside the error."""

    def __init__(
        self,
        path: str,
        nearest: str | None = None,
        *,
        whitespace_only: bool = False,
    ) -> None:
        if whitespace_only:
            hint = (
                " It matches once when whitespace and line breaks are ignored; copy "
                "the exact current text quoted below as old_str."
            )
        elif nearest is not None:
            hint = " The most similar current text is quoted below."
        else:
            hint = " Nothing similar was found."
        super().__init__(
            f"old_str was found 0 times in {path}. It must match the current file "
            f"exactly once, including whitespace and line breaks.{hint}"
        )
        self.nearest = nearest
        self.whitespace_only = whitespace_only


class TextEditAmbiguousMatchError(KnowledgeError):
    def __init__(self, path: str, count: int) -> None:
        super().__init__(
            f"old_str was found {count} times in {path}. It must match exactly once; "
            "include more of the surrounding text so it is unique."
        )
        self.count = count


class TextEditNoChangeError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(f"old_str and new_str are identical, so {path} would not change.")


class TextEditEmptyResultError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(
            f"The edit would leave {path} empty or whitespace only; the File Library "
            "does not store empty files."
        )


class TextEditTooLargeError(KnowledgeError):
    def __init__(self, size: int, limit: int) -> None:
        super().__init__(
            f"The file would be {size} bytes; text_edit files may be at most {limit} "
            "bytes (UTF-8). Split the content into several files."
        )


class TextEditBusyError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(
            f"{path} is still being indexed after an earlier write or upload. Wait a "
            "moment and call text_edit again."
        )


class TextEditIngestFailedError(KnowledgeError):
    def __init__(self, path: str, error_code: str | None) -> None:
        super().__init__(
            f"The new content of {path} was stored but could not be indexed "
            f"({error_code or 'ingest_failed'}); the File Library still shows the "
            "previous version."
        )
        self.error_code = error_code


class TrashEntryNotFoundError(KnowledgeError):
    def __init__(self, entry_id: int) -> None:
        super().__init__(f"Paper basket item F{entry_id} was not found.")


class TrashFileNotFoundError(KnowledgeError):
    def __init__(self, file_id: int) -> None:
        super().__init__(f"File {file_id} is not in the paper basket.")


class TrashEntryBusyError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__(
            "A file in this paper basket item is still being indexed; try again when "
            "its ingestion job has finished."
        )


class TrashRestoreConflictError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(f"No free name was found to restore {path}.")


class TrashChangedError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__(
            "The paper basket changed since the confirmation opened; review it and try again."
        )


class InvalidTrashRequestError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class StorageCleanupActiveError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__("A storage cleanup is already queued or running.")


class StorageCleanupRunNotFoundError(KnowledgeError):
    def __init__(self, run_id: int) -> None:
        super().__init__(f"Storage cleanup run {run_id} was not found.")


class StorageCleanupAccountNotFoundError(KnowledgeError):
    def __init__(self, user_id: int) -> None:
        super().__init__(f"Account {user_id} was not found.")


class InvalidStorageCleanupError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class StorageCleanupPreviewExpiredError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__("The cleanup preview has expired; preview it again before running.")


class StorageCleanupPreviewChangedError(KnowledgeError):
    def __init__(self) -> None:
        super().__init__(
            "More would be removed than the preview showed; preview it again before running."
        )


class FileVersionCleanedUpError(FileRecordNotFoundError):
    """A file version an administrator's storage cleanup removed."""

    def __init__(self, file_id: int) -> None:
        super().__init__(file_id)
        self.args = (f"File version {file_id} was removed by a storage cleanup.",)


class StorageCleanupNoticeNotFoundError(KnowledgeError):
    def __init__(self, notice_id: int) -> None:
        super().__init__(f"Cleanup notice {notice_id} was not found.")
