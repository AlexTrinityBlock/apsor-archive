"""Consumer-owned protocols for the knowledge and web-research services used by tools."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from app.module.agent.domain.history_domain import (
    HistoryGrepResult,
    HistoryMessage,
    HistoryMessageRead,
)
from app.module.agent.domain.schedule_domain import ScheduleDraft
from app.module.agent.protocol.companion_protocol import (
    CompanionContextContributorProtocol,
    CompanionOwnMemoriesProtocol,
)
from app.module.agent.protocol.schedule_protocol import ScheduleRunFacts
from app.module.agent.protocol.tool_image_protocol import ToolImageReaderProtocol
from app.module.agent.schema.schedule_schema import (
    AgentScheduleCreateSchema,
    AgentScheduleDetailSchema,
    AgentScheduleSchema,
    AgentScheduleUpdateSchema,
)
from app.module.knowledge.schema.file_schema import (
    FileCardPreviewSchema,
    FileGrepSchema,
    FileMoveResultSchema,
    FilePageLocationSchema,
    FileSchema,
    FileTextReadSchema,
    PathListingSchema,
    TextEditPreviewSchema,
    TextEditResultSchema,
)
from app.module.knowledge.schema.memory_schema import (
    MemoryReadSchema,
    MemorySaveSchema,
    MemorySchema,
    SummarySchema,
)
from app.module.knowledge.schema.search_schema import SearchResponseSchema
from app.module.knowledge.schema.share_schema import SharedSearchOriginSchema
from app.module.knowledge.schema.timeline_schema import TimelineResponseSchema
from app.module.knowledge.schema.trash_schema import (
    TrashBrowseSchema,
    TrashMoveResultSchema,
    TrashRestoreResultSchema,
    TrashSearchSchema,
)
from app.module.knowledge.schema.url_download_schema import (
    UrlDownloadPlanSchema,
    UrlDownloadSchema,
)
from app.module.web_research.schema.web_research_schema import (
    WebFetchResponse,
    WebSearchResponse,
)


class SearchToolServiceProtocol(Protocol):
    async def search(
        self,
        query: str,
        *,
        result_number: int,
        include_history: bool,
        file_result_number: int | None = None,
        summary_result_number: int | None = None,
        history_result_number: int | None = None,
    ) -> SearchResponseSchema: ...


class FileTextReaderProtocol(Protocol):
    """What ``read_file`` reads a file's text through: own files or a shared one."""

    async def read_text(
        self,
        file_id: int,
        *,
        offset: int | None = None,
        chunk: int | None = None,
        length: int,
    ) -> FileTextReadSchema: ...

    async def locate_page(self, file_id: int, page: int) -> FilePageLocationSchema: ...

    async def grep_text(
        self,
        file_id: int,
        *,
        query: str,
        limit: int,
    ) -> FileGrepSchema: ...


class FileToolServiceProtocol(Protocol):
    async def get_file(self, file_id: int) -> FileSchema: ...

    async def require_current_file(self, file_id: int) -> FileSchema:
        """One current file by id; an older version names the current one."""
        ...

    async def card_preview(self, file_id: int) -> FileCardPreviewSchema | None:
        """UI-only live text or table for a shown file's chat card."""
        ...

    async def read_text(
        self,
        file_id: int,
        *,
        offset: int | None = None,
        chunk: int | None = None,
        length: int,
    ) -> FileTextReadSchema: ...

    async def locate_page(self, file_id: int, page: int) -> FilePageLocationSchema: ...

    async def grep_text(
        self,
        file_id: int,
        *,
        query: str,
        limit: int,
    ) -> FileGrepSchema: ...

    async def list_path(
        self,
        *,
        path: str,
        path_depth: int,
        fuzzy_search: str | None,
    ) -> PathListingSchema: ...


class TextEditToolServiceProtocol(Protocol):
    """Create or edit one plain-text file of the owner's File Library.

    The implementation stores the content through the storage router, queues
    the ordinary durable text ingestion job, and waits a bounded time for the
    worker to publish it, all in the owner's RLS-scoped sessions.
    """

    async def edit(
        self,
        path: str | None,
        old_str: str,
        new_str: str,
        *,
        file_id: int | None = None,
        allow_existing_path: bool = False,
    ) -> TextEditResultSchema:
        """Edit the file ``file_id``, or create a new file at ``path`` (exactly one)."""
        ...

    async def preview(
        self,
        path: str | None,
        old_str: str,
        new_str: str,
        *,
        file_id: int | None = None,
        allow_existing_path: bool = False,
        busy_check: bool = True,
    ) -> TextEditPreviewSchema:
        """Decide the call without writing; a doomed call raises its usual error.

        With ``busy_check`` a path whose earlier job is still active fails too.
        """
        ...


class FileMoveToolServiceProtocol(Protocol):
    """Move one file or folder tree of the owner's File Library (one transaction).

    The implementation reuses the File Library's move paths on the tool call's
    owner-scoped session; ``preview`` runs the same checks and changes nothing.
    """

    async def move(self, from_path: str, to_path: str) -> FileMoveResultSchema: ...

    async def preview(
        self,
        from_path: str,
        to_path: str,
        *,
        lock: bool = False,
    ) -> FileMoveResultSchema:
        """The plan of a move; ``lock`` takes the file-tree lock first, as the move does."""
        ...


class TrashToolServiceProtocol(Protocol):
    """The owner's paper basket as the agent's ``trash`` tool sees it.

    The implementation is bound to the tool call's owner-scoped session and to
    the conversation, so every move is recorded as the agent's, in this
    conversation. Deleting forever is deliberately not part of it.
    """

    async def delete_path(self, path: str) -> TrashMoveResultSchema: ...

    async def delete_file(self, file_id: int) -> TrashMoveResultSchema: ...

    async def file_id_at(self, path: str) -> int | None:
        """The current file's id at ``path``; ``None`` for a folder or nothing."""
        ...

    async def preview_delete(
        self,
        *,
        path: str | None,
        file_id: int | None,
    ) -> TrashMoveResultSchema:
        """What a delete would move to the basket, rolled back; changes nothing."""
        ...

    async def preview_restore(self, ref: str) -> TrashRestoreResultSchema:
        """Where a restore would land, rolled back; changes nothing."""
        ...

    async def browse(self, path: str) -> TrashBrowseSchema: ...

    async def search(self, query: str, path: str) -> TrashSearchSchema: ...

    async def restore(self, ref: str) -> TrashRestoreResultSchema: ...


class UrlDownloadToolServiceProtocol(Protocol):
    """Queue a download of one public URL into the owner's File Library.

    The implementation validates the URL text and commits a queued row in
    its own short owner transaction, bound to the conversation; it never
    touches the network. The dedicated worker runs the download.
    """

    def plan(self, url: str, *, folder: str | None, file_name: str | None) -> UrlDownloadPlanSchema:
        """Validate without queueing; an invalid request raises its usual error."""
        ...

    @property
    def wakes_agent(self) -> bool:
        """Whether a download queued here wakes the agent when it ends."""
        ...

    async def enqueue(
        self,
        url: str,
        *,
        folder: str | None,
        file_name: str | None,
        conversation_id: int | None = None,
        origin_run_id: int | None = None,
    ) -> UrlDownloadSchema:
        """Queue it; ``conversation_id`` / ``origin_run_id`` name the calling run."""
        ...


class SummaryToolServiceProtocol(Protocol):
    async def get_summary(self, summary_id: int) -> SummarySchema: ...


class MemoryToolServiceProtocol(Protocol):
    async def read_memory(
        self,
        memory_id: int,
        *,
        before: int,
        after: int,
        trace_history: bool,
    ) -> MemoryReadSchema: ...

    async def save_memory(
        self,
        *,
        content: str,
        supersedes: list[int],
        occurred_at: datetime | None,
        source: str,
        auto_summary: bool = True,
    ) -> MemorySaveSchema: ...

    async def deprecate_memories(
        self,
        memory_ids: list[int],
        *,
        reason: str | None = None,
    ) -> list[MemorySchema]: ...


class ScoredPoolMemoryProtocol(Protocol):
    """One memory of the agent pool with its fused relevance."""

    @property
    def memory(self) -> MemorySchema: ...

    @property
    def score(self) -> float: ...


class ScoredPoolWindowProtocol(Protocol):
    """One 256-character window of an agent-pool memory with its fused relevance."""

    @property
    def memory(self) -> MemorySchema: ...

    @property
    def chunk(self) -> int: ...

    @property
    def content(self) -> str: ...

    @property
    def score(self) -> float: ...


class AgentMemoryPoolToolProtocol(Protocol):
    """The account's agent memory pool for ``scope="self"`` and ``subject="agent"``.

    The pool is the account's own agent memories plus the read-only story
    memories of its story language. ``memories`` is the same memory service
    the person's memories use, bound to the ``agent`` subject (no approval;
    story memories refuse every write).
    """

    @property
    def memories(self) -> MemoryToolServiceProtocol: ...

    async def search(
        self,
        query: str,
        *,
        limit: int,
        exclude: frozenset[int] = ...,
    ) -> Sequence[ScoredPoolMemoryProtocol]: ...

    async def search_windows(
        self, query: str, *, limit: int
    ) -> Sequence[ScoredPoolWindowProtocol]: ...

    async def page(self, *, page: int, size: int) -> tuple[list[MemorySchema], int]: ...

    async def read(
        self,
        memory_id: int,
        *,
        before: int,
        after: int,
        trace_history: bool,
    ) -> MemoryReadSchema: ...


class HistoryToolServiceProtocol(Protocol):
    async def read_message(
        self,
        message_id: int,
        *,
        message_range: int = 1,
    ) -> HistoryMessageRead: ...

    async def read_messages(self, entry_ids: list[int]) -> list[HistoryMessage]: ...

    async def grep_messages(
        self,
        query: str,
        *,
        limit: int = ...,
        speaker_ref: str | None = None,
        since: datetime | None = None,
    ) -> HistoryGrepResult: ...

    async def recent_replies(self, limit: int) -> list[HistoryMessage]: ...

    async def replies_by(
        self,
        speaker_ref: str,
        *,
        start: datetime,
        end: datetime,
        limit: int,
        newest_first: bool = False,
    ) -> list[HistoryMessage]: ...


class TimelineToolServiceProtocol(Protocol):
    async def get_timeline(
        self,
        *,
        year: int,
        month: int,
        day: int,
        day_range: int,
        include_history: bool,
        complete: bool = False,
    ) -> TimelineResponseSchema: ...


class WebResearchServiceProtocol(Protocol):
    """The two read-only web capabilities the agent tools depend on.

    This is a consumer-owned protocol: the agent slice only declares the shape it
    needs, the real implementation is provided by ``app.module.web_research`` and
    satisfies it structurally, so agent never imports the whole web service
    implementation. ``search_depth`` reuses the tool argument Literal directly so
    the provider implementation and the tool layer share one definition of
    "basic / advanced".
    """

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        search_depth: Literal["basic", "advanced"],
        include_domains: list[str],
        exclude_domains: list[str],
        objective: str = "",
    ) -> WebSearchResponse: ...

    async def fetch(
        self,
        url: str,
        *,
        page: int | None = None,
        offset: int | None = None,
    ) -> WebFetchResponse: ...


class WebSourceRegistryProtocol(Protocol):
    """Number the web pages one conversation has seen for ``[web:wN]`` citations."""

    async def assign(self, pages: Sequence[tuple[str, str | None]]) -> dict[str, int]: ...


class SharedFileTextProtocol(FileTextReaderProtocol, Protocol):
    """The text of one file shared with this account, read like an own file."""

    @property
    def file_id(self) -> int: ...

    @property
    def raw_file_path(self) -> str: ...

    @property
    def file_name(self) -> str: ...

    @property
    def total_chunks(self) -> int: ...

    @property
    def shared(self) -> SharedSearchOriginSchema: ...


class SharedFileReaderProtocol(Protocol):
    """Open the text of a file another account shared with this one.

    ``None`` when no visible share covers the id. Read-only, current version,
    rebuilt from its indexed chunk text (never verbatim).
    """

    async def read_shared_text(self, file_id: int) -> SharedFileTextProtocol | None: ...


class ScheduleToolServiceProtocol(Protocol):
    """The owner's schedules: the Schedules API's own service, on this tool's session."""

    async def list(self) -> list[AgentScheduleSchema]: ...

    async def get(self, schedule_id: int) -> AgentScheduleDetailSchema: ...

    async def create(self, payload: AgentScheduleCreateSchema) -> AgentScheduleDetailSchema: ...

    async def update(
        self, schedule_id: int, payload: AgentScheduleUpdateSchema
    ) -> AgentScheduleDetailSchema: ...

    async def delete(self, schedule_id: int) -> None: ...

    async def preview_create(self, payload: AgentScheduleCreateSchema) -> ScheduleDraft: ...

    async def preview_update(
        self, schedule_id: int, payload: AgentScheduleUpdateSchema
    ) -> tuple[ScheduleDraft, ScheduleDraft]: ...

    async def run_facts(self, run_id: int) -> ScheduleRunFacts | None: ...

    async def instruction_limit(self) -> int: ...


@dataclass(frozen=True)
class AgentToolServices:
    """The live services one tool execution may use."""

    search_service: SearchToolServiceProtocol
    file_service: FileToolServiceProtocol
    memory_service: MemoryToolServiceProtocol
    # The owner's periodic summaries (read_summary), the service behind
    # ``GET /summaries/{id}``.
    summary_service: SummaryToolServiceProtocol
    timeline_service: TimelineToolServiceProtocol
    history_service: HistoryToolServiceProtocol
    web_research_service: WebResearchServiceProtocol
    # The account's agent memory pool (its own memories and its story
    # memories), for scope "self" and save_memory subject "agent". Every
    # conversation has it, with or without a librarian.
    agent_memory_pool: AgentMemoryPoolToolProtocol | None = None
    # Present only when the conversation froze a companion persona: the one
    # contributor through which the companion's own memories reach a result.
    companion_context: CompanionContextContributorProtocol | None = None
    # Present only when the conversation's current speaker is a librarian: her
    # identity, the life stories written for this person, her guidance, and
    # root's cutoff for her past replies.
    companion_memories: CompanionOwnMemoriesProtocol | None = None
    # Present only inside a conversation: stable short ids for web pages.
    web_sources: WebSourceRegistryProtocol | None = None
    # Owner-scoped reader of archive image bytes for read_file on an image.
    image_reader: ToolImageReaderProtocol | None = None
    # The owner's text_edit writer (archive-tools-v32); it opens its own short
    # owner-scoped sessions because the queued job must commit before the
    # worker can publish it.
    text_edit: TextEditToolServiceProtocol | None = None
    # The owner's paper basket (archive-tools-v34), on this tool's session.
    trash: TrashToolServiceProtocol | None = None
    # The owner's library mover (archive-tools-v36), on this tool's session.
    mover: FileMoveToolServiceProtocol | None = None
    # The archive's configured number of file passages, memories, and
    # summaries per search (``file_index_config``); ``None`` falls back to the
    # per-kind default.
    file_search_top_k: int | None = None
    memory_search_top_k: int | None = None
    summary_search_top_k: int | None = None
    # Files other accounts shared with this one, read-only: read_file opens a
    # shared search hit through it (the shared-with-me service).
    shared_files: SharedFileReaderProtocol | None = None
    # The owner's URL downloads (archive-tools-v42), bound to the conversation;
    # it opens its own short owner session so the queued row is committed.
    url_downloads: UrlDownloadToolServiceProtocol | None = None
    # The owner's schedules (archive-tools-v45), on this tool's session.
    schedules: ScheduleToolServiceProtocol | None = None
    # The deployment's time zone: a new schedule's zone when the person's
    # browser reported none.
    server_timezone: str = "UTC"


class ToolServiceScopeProtocol(Protocol):
    """Open a short-lived session-backed service bundle for one tool call."""

    def __call__(self) -> AbstractAsyncContextManager[AgentToolServices]: ...
