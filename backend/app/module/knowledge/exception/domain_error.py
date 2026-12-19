"""Domain errors for the knowledge slice."""

from dataclasses import dataclass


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


class SearchTopKAbovePoolError(KnowledgeError):
    """A configured result count is larger than the search candidate pool."""

    def __init__(self, field: str, pool: int) -> None:
        super().__init__(f"{field} must be between 1 and {pool} (the candidate pool).")


class InvalidVectorSearchConfigError(KnowledgeError):
    """A vector search setting outside pgvector's supported range."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidQueryError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidChunkWindowError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class OffsetChunkConflictError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidTimelineRangeError(KnowledgeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class MemoryAlreadyDeprecatedError(KnowledgeError):
    def __init__(self, memory_id: int) -> None:
        super().__init__(f"Memory {memory_id} is already deprecated.")


class LifeStoryReadOnlyError(KnowledgeError):
    """A life story is written by the companion pipeline: users and the agent only read it."""

    def __init__(self, memory_id: int) -> None:
        self.memory_id = memory_id
        super().__init__(
            f"Memory {memory_id} is a life story. Life stories are read-only; "
            "only the companion pipeline and root's companion administration change them."
        )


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


# Stable failure categories of one provider call. The agent shows a headline
# per category, retries only the transient ones, and the backup chain and the
# root notice read the same classification.
CATEGORY_OUTPUT_LIMIT = "output_limit"
CATEGORY_CONTEXT_TOO_LONG = "context_too_long"
CATEGORY_INSUFFICIENT_BALANCE = "provider_insufficient_balance"
CATEGORY_AUTH_FAILED = "provider_auth_failed"
CATEGORY_PERMISSION_DENIED = "provider_permission_denied"
CATEGORY_MODEL_NOT_FOUND = "provider_model_not_found"
CATEGORY_INVALID_REQUEST = "provider_invalid_request"
CATEGORY_RATE_LIMITED = "provider_rate_limited"
CATEGORY_OVERLOADED = "provider_overloaded"
CATEGORY_SERVER_ERROR = "provider_server_error"
CATEGORY_TIMEOUT = "provider_timeout"
CATEGORY_NETWORK_ERROR = "provider_network_error"
CATEGORY_PROVIDER_ERROR = "provider_error"
# The model finished normally but wrote nothing: no answer, no tool call, and
# no output-limit stop. A glitch a later attempt usually does not repeat.
CATEGORY_EMPTY_RESPONSE = "provider_empty_response"

# Categories a later attempt can fix on its own. The rest (balance, key,
# permission, model, request shape) need a person to change something.
TRANSIENT_CATEGORIES = frozenset(
    {
        CATEGORY_RATE_LIMITED,
        CATEGORY_OVERLOADED,
        CATEGORY_SERVER_ERROR,
        CATEGORY_TIMEOUT,
        CATEGORY_NETWORK_ERROR,
        CATEGORY_EMPTY_RESPONSE,
    }
)
# Categories the root account fixes on the endpoint itself (top up, key,
# permission, model name).
ENDPOINT_CATEGORIES = frozenset(
    {
        CATEGORY_INSUFFICIENT_BALANCE,
        CATEGORY_AUTH_FAILED,
        CATEGORY_PERMISSION_DENIED,
        CATEGORY_MODEL_NOT_FOUND,
    }
)

_BALANCE_MARKERS = (
    "insufficient balance",
    "insufficient_balance",
    "insufficient_quota",
    "credit balance",
    "billing",
    "payment required",
)
_AUTH_MARKERS = ("authentication", "invalid_api_key", "invalid api key", "unauthorized")
_PERMISSION_MARKERS = ("permission_error", "permission denied", "forbidden")
_MODEL_MARKERS = ("model_not_found", "model not found", "not_found_error", "does not exist")
_RATE_MARKERS = ("rate_limit", "rate limit", "too many requests")
_OVERLOAD_MARKERS = ("overloaded", "server overloaded", "server is busy")
_SERVER_MARKERS = ("api_error", "server_error", "internal server error")
_INVALID_MARKERS = ("invalid_request", "invalid_parameter", "invalid request", "invalid param")
_TIMEOUT_TYPES = ("timeout", "deadline")
_NETWORK_TYPES = ("connect", "network", "remoteprotocol", "readerror", "writeerror")


# Anthropic reports an empty account as a 400 whose message starts this way.
_BALANCE_MESSAGE_PREFIXES = ("your credit balance is too low",)


def provider_error_category(
    *,
    status_code: int | None,
    error_type: str | None = None,
    error_code: str | None = None,
    message: str | None = None,
    retryable: bool = False,
) -> str:
    """Classify one failed provider call: HTTP status first, then the provider.

    The status decides. The provider's own structured ``type`` / ``code``
    fields may refine it at any status (``429 insufficient_quota`` is a
    balance problem, a ``500 overloaded_error`` is an overload). The free
    message text is read only where it cannot be an echo of the request:
    for 401/402/403/404/429, for a failure without a status (a stream error
    or a transport failure), and for Anthropic's documented "Your credit
    balance is too low" 400. A 400 whose message mentions "authentication"
    or "does not exist" (a tool schema, a tool name) stays an invalid request.
    Transport failures carry the httpx class name as their type.
    """
    kind = " ".join(filter(None, (error_type, error_code))).lower()
    text = (message or "").lower()

    def typed(markers: tuple[str, ...]) -> bool:
        return any(marker in kind for marker in markers)

    def said(markers: tuple[str, ...]) -> bool:
        return typed(markers) or any(marker in text for marker in markers)

    if status_code is None:
        if any(marker in kind for marker in _TIMEOUT_TYPES):
            return CATEGORY_TIMEOUT
        if any(marker in kind for marker in _NETWORK_TYPES) or "network error" in text:
            return CATEGORY_NETWORK_ERROR
        for markers, category in (
            (_BALANCE_MARKERS, CATEGORY_INSUFFICIENT_BALANCE),
            (_AUTH_MARKERS, CATEGORY_AUTH_FAILED),
            (_PERMISSION_MARKERS, CATEGORY_PERMISSION_DENIED),
            (_MODEL_MARKERS, CATEGORY_MODEL_NOT_FOUND),
            (_RATE_MARKERS, CATEGORY_RATE_LIMITED),
            (_OVERLOAD_MARKERS, CATEGORY_OVERLOADED),
            (_SERVER_MARKERS, CATEGORY_SERVER_ERROR),
            (_INVALID_MARKERS, CATEGORY_INVALID_REQUEST),
        ):
            if said(markers):
                return category
        return CATEGORY_PROVIDER_ERROR
    if status_code == 402:
        return CATEGORY_INSUFFICIENT_BALANCE
    if status_code == 401:
        return CATEGORY_INSUFFICIENT_BALANCE if typed(_BALANCE_MARKERS) else CATEGORY_AUTH_FAILED
    if status_code == 403:
        return (
            CATEGORY_INSUFFICIENT_BALANCE if said(_BALANCE_MARKERS) else CATEGORY_PERMISSION_DENIED
        )
    if status_code == 404:
        return CATEGORY_MODEL_NOT_FOUND
    if status_code == 429:
        return CATEGORY_INSUFFICIENT_BALANCE if said(_BALANCE_MARKERS) else CATEGORY_RATE_LIMITED
    if status_code == 408:
        return CATEGORY_TIMEOUT
    if status_code >= 500:
        if status_code in {503, 529} or typed(_OVERLOAD_MARKERS):
            return CATEGORY_OVERLOADED
        return CATEGORY_SERVER_ERROR
    if 400 <= status_code < 500:
        if typed(_BALANCE_MARKERS) or text.startswith(_BALANCE_MESSAGE_PREFIXES):
            return CATEGORY_INSUFFICIENT_BALANCE
        for markers, category in (
            (_AUTH_MARKERS, CATEGORY_AUTH_FAILED),
            (_PERMISSION_MARKERS, CATEGORY_PERMISSION_DENIED),
            (_RATE_MARKERS, CATEGORY_RATE_LIMITED),
            (_OVERLOAD_MARKERS, CATEGORY_OVERLOADED),
        ):
            if typed(markers):
                return category
        return CATEGORY_INVALID_REQUEST
    return CATEGORY_PROVIDER_ERROR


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
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(f"The AI provider failed: {detail}")
        self.status_code = status_code
        self.retryable = retryable
        self.provider_request_id = provider_request_id
        self.provider_error_code = provider_error_code
        self.provider_error_type = provider_error_type
        self.provider_error_message = provider_error_message
        # The provider's ``Retry-After`` hint, in seconds, when it sent one.
        self.retry_after_seconds = retry_after_seconds
        # Set by a backup chain on the error it finally raises: the endpoint
        # that really failed, and the endpoints that failed before it, each
        # as ``(label, model, error)``.
        self.failed_endpoint: str | None = None
        self.failed_model: str | None = None
        self.earlier_failures: list[tuple[str, str | None, BaseException]] = []

    @property
    def category(self) -> str:
        """The stable failure category (see ``provider_error_category``)."""
        return provider_error_category(
            status_code=self.status_code,
            error_type=self.provider_error_type,
            error_code=self.provider_error_code,
            message=self.provider_error_message or str(self),
            retryable=self.retryable,
        )

    @property
    def transient(self) -> bool:
        """Whether a later attempt can succeed without anyone changing anything."""
        category = self.category
        if category == CATEGORY_PROVIDER_ERROR:
            return self.retryable
        return category in TRANSIENT_CATEGORIES


class AiEmptyResponseError(AiProviderError):
    """The model finished normally (not at the output limit) but wrote nothing.

    Reasoning alone, then a ``stop``: not an output-limit problem and not an
    outage either, but a glitch a fresh attempt usually does not repeat, so it
    is retried like the other transient failures.
    """

    def __init__(
        self,
        *,
        finish_reason: str | None = None,
        reasoning_chars: int = 0,
        status_code: int | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        super().__init__(
            f"the model finished ({finish_reason or 'no finish reason'}) without "
            "an answer or a tool call",
            status_code=status_code,
            retryable=True,
            provider_request_id=provider_request_id,
        )
        self.finish_reason = finish_reason
        self.reasoning_chars = reasoning_chars

    @property
    def category(self) -> str:
        return CATEGORY_EMPTY_RESPONSE


class AiContextWindowError(AiProviderError):
    """The provider rejected a request because its context was too long."""

    @property
    def category(self) -> str:
        return CATEGORY_CONTEXT_TOO_LONG

    def __init__(
        self,
        detail: str = "context window exceeded",
        *,
        status_code: int | None = None,
        provider_request_id: str | None = None,
        provider_error_code: str | None = None,
        provider_error_type: str | None = None,
        provider_error_message: str | None = None,
    ) -> None:
        # The provider's own error is kept, so the recovery can show it.
        super().__init__(
            detail,
            status_code=status_code,
            provider_request_id=provider_request_id,
            provider_error_code=provider_error_code,
            provider_error_type=provider_error_type,
            provider_error_message=provider_error_message,
        )


class AiOutputLimitError(AiProviderError):
    """The model spent its whole output budget and wrote no answer.

    The provider finished normally with ``finish_reason=length`` (or reasoning
    but no content), so this is not an outage: retrying the same request at the
    same cap usually repeats it. It is never retryable and never fails over to
    a backup endpoint.
    """

    def __init__(self, *, reasoning_chars: int = 0, max_tokens: int | None = None) -> None:
        super().__init__("output limit reached before an answer", retryable=False)
        self.reasoning_chars = reasoning_chars
        self.max_tokens = max_tokens

    @property
    def category(self) -> str:
        return CATEGORY_OUTPUT_LIMIT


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


class SystemFolderLockedError(KnowledgeError):
    """A rename, move, or delete that would change a system folder itself.

    System folders (chat uploads, downloads) keep their canonical root path for
    ever; what is inside them stays fully manageable.
    """

    def __init__(self, path: str) -> None:
        super().__init__(f"{path} is a system folder: it can't be renamed, moved, or deleted.")
        self.path = path


class FolderCopyTooLargeError(KnowledgeError):
    def __init__(self, files: int, total_bytes: int) -> None:
        super().__init__(
            f"Folder copy needs {files} files / {total_bytes} bytes; "
            "split the folder or copy a smaller subtree."
        )


class FileMoveRefusedError(KnowledgeError):
    """A library move that was refused before anything changed.

    ``code`` is a stable machine code (``move_name_taken``, ``move_root``, ...)
    and ``paths`` lists the paths the refusal is about, for example every
    destination name that is already taken (capped); ``total`` counts all of
    them.
    """

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        paths: tuple[str, ...] = (),
        total: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.paths = paths
        self.total = total if total is not None else len(paths)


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


class IngestTargetChangedError(KnowledgeError):
    """Another file became current at a job's path, or the expected one left it."""

    def __init__(self, path: str) -> None:
        super().__init__(
            f"The file at {path} changed (a file was moved onto or away from this path) "
            "while this job was queued, so its version was not published. Nothing was "
            "replaced; upload or edit it again."
        )


class MoveBusyError(KnowledgeError):
    """A move touches a path that an ingestion job is still writing."""

    def __init__(self, paths: tuple[str, ...]) -> None:
        self.paths = paths
        where = " at " + ", ".join(paths) if paths else " in this File Library"
        super().__init__(
            f"Files are still being saved or indexed{where}, so nothing was moved. "
            "Try again when they are ready."
        )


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
            "To edit an existing file, pass its file_id; to create a new file, pass "
            "path with an empty old_str."
        )
        self.similar = similar


class TextEditPathExistsError(KnowledgeError):
    """``text_edit(path=...)`` only creates new files; this path already holds one."""

    def __init__(self, path: str, file_id: int) -> None:
        super().__init__(
            f"A file already exists at {path} (file:{file_id}). path only creates a new "
            f"file; to edit this one, use file_id={file_id} (read it with read_file "
            "first). Nothing was written."
        )
        self.path = path
        self.file_id = file_id


class FileVersionReplacedError(KnowledgeError):
    """A file id that names an older, non-current version of a file."""

    def __init__(self, file_id: int, current_file_id: int, path: str) -> None:
        super().__init__(
            f"File {file_id} was replaced by {current_file_id} (file:{current_file_id} "
            f"{path}); read {current_file_id} first and use file_id={current_file_id}. "
            "Nothing was changed."
        )
        self.file_id = file_id
        self.current_file_id = current_file_id
        self.path = path


class TextEditOverwriteRefusedError(KnowledgeError):
    def __init__(self, path: str) -> None:
        super().__init__(
            f"File {path} already exists and old_str is empty. text_edit never overwrites "
            "a whole file blindly: pass the exact text to replace as old_str (the whole "
            "current content to rewrite the file)."
        )


@dataclass(frozen=True)
class TextEditSpan:
    """One place in the original file text that a ``text_edit`` error points at.

    ``start``/``end`` are character offsets into the file's original text
    (Python string indices, end exclusive). ``text`` is the exact original
    text of the span (a whitespace-insensitive match or a nearest candidate
    window); a long span keeps only its beginning, ``text_truncated`` is set,
    and ``omitted_chars`` says how much was left out. ``before``/``after`` are the
    fixed-length original text around an exact occurrence. ``chunk`` is the
    read_file chunk holding ``start`` when the error was made: a waypoint for
    one read, never a stable address.
    """

    start: int
    end: int
    text: str | None = None
    before: str | None = None
    after: str | None = None
    chunk: int | None = None
    text_truncated: bool = False
    omitted_chars: int = 0


@dataclass
class TextEditLocation:
    """The file version a match error's offsets belong to (set by the service)."""

    file_id: int | None = None
    version: int | None = None
    total_chars: int | None = None


class TextEditNoMatchError(KnowledgeError):
    """old_str occurs 0 times; ``matches`` or ``candidates`` say where to look.

    ``matches`` are the spans that match once runs of whitespace and line
    breaks are ignored, starting and ending at word boundaries: a locating
    aid, shown as original text, that the agent reads (read_file) before it
    builds a new old_str. ``match_total`` counts them up to a cap
    (``match_total_capped`` means "at least"). ``candidates`` are the nearest
    similar windows of the original text when there is no such match. Both
    are addresses and original text only, never a rewritten old_str.
    """

    def __init__(
        self,
        path: str,
        *,
        matches: tuple[TextEditSpan, ...] = (),
        match_total: int = 0,
        match_total_capped: bool = False,
        candidates: tuple[TextEditSpan, ...] = (),
    ) -> None:
        if matches:
            if match_total_capped:
                times = f"at least {match_total} times"
            else:
                times = "once" if match_total == 1 else f"{match_total} times"
            hint = (
                f" It matches {times} when whitespace and line breaks are ignored; "
                "each such span is listed below by its character offsets with its "
                "original text, to help you find the place. Read it with read_file "
                "before you build a new old_str."
            )
        elif candidates:
            hint = (
                " The nearest similar original text is listed below with its character "
                "offsets to help you find the place."
            )
        else:
            hint = " Nothing similar was found; read the file with read_file first."
        super().__init__(
            f"old_str was found 0 times in {path}. It must match the current file "
            f"exactly once, including whitespace and line breaks.{hint}"
        )
        self.path = path
        self.matches = matches
        self.match_total = match_total
        self.match_total_capped = match_total_capped
        self.candidates = candidates
        self.location = TextEditLocation()

    @property
    def whitespace_only(self) -> bool:
        """Whether old_str matches once whitespace is ignored."""
        return bool(self.matches)


class TextEditAmbiguousMatchError(KnowledgeError):
    """old_str occurs more than once; ``occurrences`` lists the first ones."""

    def __init__(
        self,
        path: str,
        count: int,
        occurrences: tuple[TextEditSpan, ...] = (),
    ) -> None:
        super().__init__(
            f"old_str was found {count} times in {path}. It must match exactly once. "
            "The occurrences are listed below by their character offsets into the "
            "original file text, with the original text just before and after each."
        )
        self.path = path
        self.count = count
        self.occurrences = occurrences
        self.location = TextEditLocation()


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


class ReservedFileWriteFailedError(FileRecordNotFoundError):
    """A file id a text job reserved, whose write failed before it was published."""

    def __init__(self, file_id: int, path: str, error_code: str | None) -> None:
        super().__init__(file_id)
        reason = f" ({error_code})" if error_code else ""
        self.args = (
            f"File {file_id} does not exist: the write to {path} that reserved this id "
            f"failed{reason}, so nothing was saved under it. Read the path's current "
            "file or write it again.",
        )


class FileIndexingError(KnowledgeError):
    """A reserved upload id whose text the worker has not extracted yet."""

    def __init__(self, file_id: int) -> None:
        super().__init__(
            f"File {file_id} was uploaded and is still being indexed, so its text "
            "cannot be read yet. Try again in a moment."
        )
        self.file_id = file_id


class ReservedFileAlreadyPublishedError(KnowledgeError):
    """A retried text job whose reserved id an earlier attempt already published."""

    def __init__(self, file_id: int) -> None:
        super().__init__(f"File {file_id} was already published by an earlier attempt.")
        self.file_id = file_id


class IngestLeaseLostError(KnowledgeError):
    """A worker attempt whose job lease was recovered and given to another attempt."""

    def __init__(self, job_id: int) -> None:
        super().__init__(f"Ingestion job {job_id} is no longer held by this attempt.")
        self.job_id = job_id


class UrlDownloadError(KnowledgeError):
    """A URL download failure; ``code`` is the stable code stored on the row."""

    code = "url_download_failed"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class UrlDownloadNotFoundError(UrlDownloadError):
    code = "url_download_not_found"

    def __init__(self, download_id: int) -> None:
        super().__init__(f"Download {download_id} was not found.")
        self.download_id = download_id


class UrlDownloadInvalidUrlError(UrlDownloadError):
    """The URL text is not a public http(s) URL the archive may download."""

    code = "url_download_invalid_url"


class UrlDownloadBlockedAddressError(UrlDownloadError):
    """The host resolves to (or is) an address outside the public internet."""

    code = "url_download_blocked_address"

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(
            detail
            or "The server's address is not on the public internet, so the archive "
            "does not connect to it."
        )


class UrlDownloadTooLargeError(UrlDownloadError):
    code = "url_download_too_large"

    def __init__(self, limit: int, size: int | None = None) -> None:
        stated = f" ({size:,} bytes)" if size is not None else ""
        super().__init__(
            f"The file{stated} is larger than the download limit of {limit:,} bytes, "
            "so nothing was saved."
        )
        self.limit = limit
        self.size = size


class UrlDownloadHttpError(UrlDownloadError):
    code = "url_download_http_error"

    def __init__(self, detail: str, status_code: int | None = None) -> None:
        super().__init__(detail)
        self.status_code = status_code


class UrlDownloadTimeoutError(UrlDownloadError):
    code = "url_download_timeout"

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or "The server stopped answering, so the download was stopped.")


class UrlDownloadFailedError(UrlDownloadError):
    code = "url_download_failed"


class UrlDownloadCanceledError(UrlDownloadError):
    code = "url_download_canceled"

    def __init__(self) -> None:
        super().__init__("The download was canceled; nothing was saved.")


class UrlDownloadUnsupportedTypeError(UrlDownloadError):
    """The file type cannot be stored in the File Library."""

    code = "url_download_unsupported_type"

    def __init__(self, suffix: str) -> None:
        shown = suffix or "(none)"
        super().__init__(
            f"The File Library cannot store this file type ({shown}), so it was not "
            "downloaded. Name the file with a supported extension if it really is "
            "one, such as .pdf."
        )
        self.suffix = suffix
