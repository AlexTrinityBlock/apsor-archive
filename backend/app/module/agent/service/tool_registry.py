"""Validated tool execution against the knowledge services.

Tool failures are values, not HTTP errors: validation problems, missing records,
and service failures become structured ``pi.tool-result`` content so the model can
react and the UI can render a diagnostic card.
"""

import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import PurePosixPath
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app.module.agent.domain.agent_domain import ToolOutcome
from app.module.agent.domain.agent_status_domain import (
    REASON_NO_GOOGLE_CONNECTION,
    google_tool_reasons,
)
from app.module.agent.domain.calculation_domain import evaluate_expression
from app.module.agent.domain.companion_context_domain import (
    CompanionTurnContext,
    contribution_data,
    render_contributions,
    signal_text,
)
from app.module.agent.domain.history_domain import (
    HISTORY_MESSAGE_MAX_CHARS,
    HistoryMessage,
    HistoryMessageRead,
)
from app.module.agent.domain.librarian_access_domain import (
    FILE_CHANGE_TOOLS,
    Capability,
    LibrarianAccess,
    file_change_capability,
)
from app.module.agent.domain.mail_image_domain import MailImageError
from app.module.agent.domain.memory_read_domain import MemoryItemRead
from app.module.agent.domain.plot_spec_domain import (
    DEFAULT_PLOT_LIMITS,
    PlotLimits,
    sanitize_plot_figure,
)
from app.module.agent.domain.schedule_domain import SCHEDULE_GRANTS
from app.module.agent.domain.tool_args import (
    CalculateArgs,
    CompanionActionArgs,
    DownloadUrlArgs,
    HistoryMessageArgs,
    HistoryMessageScopedArgs,
    ManageScheduleArgs,
    McpArgs,
    McpCallArgs,
    McpToolsArgs,
    MoveFileDirectoryArgs,
    PresentResourceArgs,
    ReadFileArgs,
    ReadMemoryArgs,
    ReadMemoryScopedArgs,
    ReadPathArgs,
    ReadSummaryArgs,
    ReadTimelineArgs,
    ReadTimelineScopedArgs,
    RecallMyMemoriesArgs,
    RenderPlotArgs,
    SaveMemoryArgs,
    SearchKnowledgeArgs,
    SearchKnowledgeScopedArgs,
    TextEditArgs,
    TrashArgs,
    WebFetchArgs,
    WebSearchArgs,
)
from app.module.agent.domain.tool_catalog import (
    DEFAULT_SEARCH_RESULT_NUMBER,
    DOWNLOAD_URL_TOOL_NAME,
    GOOGLE_APPROVAL_TOOL_NAMES,
    GOOGLE_TOOL_NAMES,
    MCP_TOOL_NAMES,
    MOVE_TOOL_NAME,
    SCHEDULE_TOOL_NAME,
    TOOL_SPECS,
    TOOLS_VERSION,
    TRASH_TOOL_NAME,
    ToolSpec,
    file_ref,
    folder_ref,
    tool_catalog,
)
from app.module.agent.domain.tool_image_domain import (
    IMAGE_THUMBNAIL_MAX_EDGE,
    READ_IMAGE_MAX_EDGE,
    TOOL_IMAGE_DATA_KEY,
    ImageSource,
    ImageVariant,
    ToolImageRef,
    is_image_file,
)
from app.module.agent.domain.web_source_domain import ephemeral_refs, web_ref
from app.module.agent.domain.xml_domain import (
    attributes,
    cdata_text,
    clip,
    clip_markup,
    clipped_text,
    xml_text,
)
from app.module.agent.exception.domain_error import (
    AgentApprovalStaleError,
    AgentCompanionUnavailableError,
    AgentError,
    AgentScheduleApprovalRequiredError,
    AgentSelfScopeUnavailableError,
    AgentTextEditUnavailableError,
    AgentUrlDownloadUnavailableError,
    MemoryNotFoundInScopeError,
)
from app.module.agent.protocol.companion_protocol import (
    ContextContribution,
    ContextSignal,
    OwnMemory,
)
from app.module.agent.protocol.google_protocol import GoogleAgentToolsProtocol
from app.module.agent.protocol.librarian_access_protocol import LibrarianAccessReaderProtocol
from app.module.agent.protocol.mcp_protocol import McpAgentToolsProtocol
from app.module.agent.protocol.tool_service_protocol import (
    AgentToolServices,
    FileTextReaderProtocol,
    MemoryToolServiceProtocol,
    ToolServiceScopeProtocol,
)
from app.module.agent.service.file_approval import (
    STALE_CODE,
    current_fingerprint,
    download_url_preview,
    move_changes_access,
    move_preview,
    text_edit_preview,
    trash_preview,
)
from app.module.agent.service.google_tools import approval_preview as google_approval_preview
from app.module.agent.service.google_tools import google_run
from app.module.agent.service.mail_image_service import MailImageService
from app.module.agent.service.mcp_tools import mcp_run
from app.module.agent.service.memory_read_tools import (
    memory_items_data,
    memory_items_xml,
    memory_not_found,
    memory_read_items,
)
from app.module.agent.service.move_tool import move_source, run_move
from app.module.agent.service.schedule_tool import (
    run_manage_schedule,
    schedule_request_preview,
)
from app.module.agent.service.self_memory_tools import (
    is_self_scope,
    self_history_grep,
    self_history_message,
    self_read_memory,
    self_search,
    self_timeline,
)
from app.module.agent.service.shared_file_tools import (
    read_shared_file,
    shared_result_data,
    shared_source_attributes,
)
from app.module.agent.service.tool_image_service import (
    SvgReadOutcome,
    ToolImageRenderError,
    ToolImageService,
)
from app.module.agent.service.trash_tool import run_trash
from app.module.connector.exception.domain_error import ConnectorError
from app.module.knowledge.exception.domain_error import (
    FileMoveRefusedError,
    FileRecordNotFoundError,
    InvalidChunkWindowError,
    KnowledgeError,
    LifeStoryReadOnlyError,
    MemoryNotFoundError,
    StoryMemoryReadOnlyError,
    SystemFolderLockedError,
    TextEditAmbiguousMatchError,
    TextEditNoMatchError,
    TextEditSpan,
    UrlDownloadError,
)
from app.module.knowledge.schema.file_schema import (
    ChunkGrepHitSchema,
    ChunkSpanSchema,
    FileCardPreviewSchema,
    FilePageLocationSchema,
    FileSchema,
    FileTextReadSchema,
    TextEditResultSchema,
)
from app.module.knowledge.schema.memory_schema import MemorySchema, SummarySchema
from app.module.knowledge.schema.timeline_schema import TimelineEventSchema
from app.module.mcp.exception.domain_error import (
    McpError,
    McpInvalidArgumentsError,
    McpToolPendingError,
)
from app.module.web_research.domain.fetch_quality_domain import looks_structurally_incomplete
from app.module.web_research.exception.domain_error import (
    WebFetchNotConfiguredError,
    WebResearchError,
    WebSearchNotConfiguredError,
    WebUrlInvalidError,
    WebUsageLimitExceededError,
)
from app.module.web_research.schema.web_research_schema import WebFetchResponse
from app.shared.memory_limits import MEMORY_CONTENT_MAX_CHARS
from app.shared.phase_timer import PhaseTimer
from app.shared.svg_render import (
    SVG_EXTENSIONS,
    SVG_READ_MAX_EDGE,
    SVG_RENDER_TIMEOUT,
    SVG_SOURCE_MAX_BYTES,
    SvgRenderReport,
)
from app.shared.text.read_slice import (
    CHUNK_RANGE_REMOVED,
    MEMORY_RANGE_RENAMED,
    READ_UNIT,
    coordinate_fields,
)
from app.shared.text.windows import WINDOW_CHARS, WINDOW_OVERLAP_CHARS
from app.shared.text_grep import GREP_MAX_MATCHES

logger = logging.getLogger(__name__)
# An inline image of an HTML mail that cannot be embedded (archive-tools-v48).
MAIL_IMAGE_ERROR_CODE = "mail_image_invalid"

ERROR_DETAIL_LIMIT = 500
SOURCE_EXCERPT_LIMIT = 1_200
# A memory beside the one asked for (a neighbour, a chain link, a retired
# row) is clipped; the memory itself renders whole (MEMORY_CONTENT_MAX_CHARS).
MEMORY_EXCERPT_LIMIT = 4_000
WEB_FETCH_PREVIEW_LIMIT = 6_000
MAX_LISTED_ENTRIES = 100
MAX_TIMELINE_EVENTS = 50
# day_range=1 lists the whole day: every event in time order, paged.
DAY_TIMELINE_PAGE_SIZE = 60
DAY_TIMELINE_EXCERPT_CHARS = 320
TIMELINE_EXCERPT_CHARS = 600
PREVIEW_EXCERPT_LIMIT = 600
# Text a shown file card can paint when the file has no thumbnail yet.
FILE_CARD_EXCERPT_LIMIT = 320
# Per-result content cap. A search result is only a "lead"; when the model really
# needs the full text it should switch to web_fetch. Capping here keeps 10 results
# inside a single tool result.
WEB_RESULT_CONTENT_LIMIT = 2_000
# Fixed provider-only caution appended to every web_search result. It must stay
# free of titles, URLs, counts, or other untrusted content so the bytes are
# deterministic for prompt caching and the hint body cannot break the XML.
WEB_SEARCH_HINT = (
    "These are bounded excerpts, not full documents. Information can continue "
    "past an excerpt, on later pages of the URL, or in matches the provider did "
    "not return; absence from these results is not proof that the source lacks "
    "the detail. If a result matters, call web_fetch with its url, start at "
    "page=1, and follow page, total_pages, has_more, and next_page. Cite a "
    "result you use inline by its id, for example [web:w3]."
)

WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
# Tools whose successful results the companion may answer with its own
# memories (topical asides only). search_knowledge searches only the person's
# archive and never carries lore; the librarian looks her own memories up with
# the scope "self" of the archive tools (recall_my_memories in conversations
# frozen before archive-tools-v24); a scope "self" call draws no asides.
COMPANION_SIGNAL_TOOLS = frozenset(
    {
        "read_file",
        "read_memory",
        "read_summary",
        "read_timeline",
        "present_resource",
        "web_fetch",
    }
)
# The companion block may use at most this share of a tool result's budget; the
# archive content keeps the rest, so lore can never crowd evidence out.
COMPANION_BLOCK_SHARE = 0.4
TEXT_EDIT_TOOL_NAME = "text_edit"
MCP_CALL_TOOL_NAME = "mcp_call"
MCP_TOOLS_TOOL_NAME = "mcp_tools"
MCP_SINGLE_TOOL_NAME = "mcp"
# Verbatim current text quoted beside a text_edit "not found" error.
TEXT_EDIT_NEAREST_LIMIT = 3_000
# A text_edit match error (detail plus located spans) never exceeds this.
TEXT_EDIT_ERROR_MAX_CHARS = 8_000
TEXT_EDIT_INDEXING_NOTE = (
    "The content is saved and queued; the File Library shows it as soon as "
    "indexing finishes. A later text_edit of this file waits for it. read_file "
    "with this file_id already reads the new text, and the id stays the same "
    "once indexing finishes."
)
COMPRESSED_VIEW = "compressed"
# Fixed note after every archive search that found something (archive-tools-v41):
# the result explains its own windows, how to open a whole source, and the
# citation labels, so the tool description does not have to.
SEARCH_NOTE = (
    f"Each hit is one {WINDOW_CHARS}-character window of its source (neighbouring "
    f"windows share {WINDOW_OVERLAP_CHARS} characters), never the whole source; "
    "memory_chars and summary_chars give the whole length. Open the whole source "
    "with read_file (file id), read_memory (memory id), read_summary (summary "
    "id), or history_message (history id). Cite [file:id#chunk], [memory:id], "
    '[summary:id], or [history:id]; a file\'s page="N" may be mentioned beside '
    'its label, as "(p. N)", never inside it.'
)
# Notes on a timeline (archive-tools-v41): how to read the rest of it.
TIMELINE_DAY_MORE_NOTE = "This day has more events: read on with page=next_page."
# Fixed note after a queued download (archive-tools-v42): the result explains
# what happens next, so the tool description does not have to.
DOWNLOAD_NOTE = (
    "The download runs in the background and the person sees its progress in the "
    "chat; this call does not wait for it. The file appears in the File Library "
    "when the download finishes and is searchable after indexing. Its name may "
    "still change: the server may name the file, and a name already taken gets a "
    "number. Do not call download_url again for this URL. Once it is ready, "
    "read_path lists it in its folder and read_file opens it."
)
# The note when the agent will be woken as the download ends (archive-tools-v43).
DOWNLOAD_WAKEUP_NOTE = (
    "The download runs in the background and the person sees its progress in the "
    "chat; this call does not wait for it. When it finishes, fails, or is canceled, "
    "you are woken in this conversation with its result (file id and path, or the "
    "error), so do not poll, wait, or check on it: tell the person it has started "
    "and end your turn, unless other work needs no file. The file is searchable "
    "once that result arrives; its name may differ from the one asked for (a taken "
    "name gets a number). Do not call download_url again for this URL."
)
TIMELINE_SAMPLED_NOTE = (
    "A sampled overview: a few events of each kind spread over the range, with "
    "counts of the rest. Read one day with day_range=1 to list all of its events."
)

_SPECS: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


class AgentToolRegistry:
    """Validate, execute, and normalize one tool call at a time."""

    def __init__(
        self,
        service_scope: ToolServiceScopeProtocol,
        *,
        tool_images: ToolImageService | None = None,
        mcp: McpAgentToolsProtocol | None = None,
        librarian_access: LibrarianAccessReaderProtocol | None = None,
        google: GoogleAgentToolsProtocol | None = None,
        mail_images: MailImageService | None = None,
    ) -> None:
        self.service_scope = service_scope
        # Renders read_file image renditions; without it images stay text only.
        self.tool_images = tool_images
        # The account's MCP Library (archive-tools-v33). It opens its own short
        # sessions, so MCP calls run outside the tool service scope and no
        # database session is held across a remote call.
        self.mcp = mcp
        # The account's "ask before" switches for library changes
        # (archive-tools-v36); without a reader every change is automatic.
        self.librarian_access = librarian_access
        # The account's own linked Google account (archive-tools-v44). Like
        # MCP it opens its own short sessions, so Gmail and Calendar calls run
        # outside the tool service scope.
        self.google = google
        # Resolves the inline-image placeholders of HTML mail (archive-tools-v48)
        # in its own short owner sessions; without it a placeholder is refused.
        self.mail_images = mail_images

    async def current_librarian_access(self) -> LibrarianAccess:
        """The account's switches now; a failed read asks, never skips approval."""
        if self.librarian_access is None:
            return LibrarianAccess()
        try:
            return await self.librarian_access.current()
        except Exception:
            logger.warning("librarian access lookup failed; library changes will ask")
            return LibrarianAccess(
                ask_before_write=True,
                ask_before_move=True,
                ask_before_trash=True,
            )

    async def _asks_before(self, name: str, arguments: Mapping[str, Any]) -> Capability | None:
        """The switch that makes this call wait for the person, or ``None``."""
        capability = file_change_capability(name, arguments)
        if capability is None:
            return None
        access = await self.current_librarian_access()
        return capability if access.asks(capability) else None

    async def file_change_preview(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """Dry-run a library change for its approval card.

        Returns the preview, or the error outcome the call would end with: a
        call that would fail anyway fails at once and never asks.
        """
        started = time.perf_counter()
        spec = _SPECS.get(name)
        if spec is None:
            return None, None
        try:
            parsed = spec.args_model.model_validate(arguments)
        except ValidationError as exc:
            return None, _error(
                name,
                _validation_code(exc),
                _format_validation(exc, name),
                _elapsed_ms(started),
            )
        try:
            async with self.service_scope() as services:
                card: dict[str, Any] | None = None
                if isinstance(parsed, TextEditArgs):
                    card = await text_edit_preview(parsed, services)
                elif isinstance(parsed, MoveFileDirectoryArgs):
                    card = await move_preview(parsed, services)
                elif isinstance(parsed, TrashArgs):
                    card = await trash_preview(parsed, services)
                elif isinstance(parsed, DownloadUrlArgs):
                    card = download_url_preview(parsed, services)
                if card is not None:
                    # The stored approval says which rules it was made under:
                    # one without this mark predates file ids (legacy_path).
                    return {**card, "tools_version": TOOLS_VERSION}, None
        except (TextEditNoMatchError, TextEditAmbiguousMatchError) as exc:
            return None, _text_edit_match_error(
                name, exc, _elapsed_ms(started), TEXT_EDIT_ERROR_MAX_CHARS
            )
        except FileMoveRefusedError as exc:
            return None, _move_refused(name, exc, _elapsed_ms(started))
        except (KnowledgeError, AgentError) as exc:
            return None, _error(name, _exception_code(exc), str(exc), _elapsed_ms(started))
        except Exception:
            logger.exception("Agent tool %s preview failed", name)
            return None, _error(
                name,
                "tool_execution_failed",
                "The tool could not complete.",
                _elapsed_ms(started),
            )
        return None, None

    @staticmethod
    def catalog() -> list[dict[str, Any]]:
        """Return the public tool catalog."""
        return tool_catalog()

    @staticmethod
    def requires_confirmation(name: str, arguments: Mapping[str, Any] | None = None) -> bool:
        """Return whether a tool call must be approved by a human before writing.

        ``save_memory`` with ``subject="agent"`` writes the agent's own memory
        and never needs approval; every other confirmation tool does.
        """
        spec = _SPECS.get(name)
        if spec is None or not spec.requires_confirmation:
            return False
        return not _writes_agent_memory(name, arguments)

    async def call_needs_approval(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Return whether this call must wait for a human decision.

        A call of ``mcp`` (not a listing) or ``mcp_call`` asks the MCP
        Library: a tool the owner set to Allow runs at once; every other usable
        tool waits for approval (the per-server "ask before tools that change
        things" switch forces it). An unknown, pending, or switched-off tool
        needs no card: running it returns a clear tool error instead. Every
        other tool keeps the static rule. The old names are aliases of mcp in
        every conversation: ``mcp_tools`` is a listing, ``mcp_call`` a call.
        """
        if name == MCP_TOOLS_TOOL_NAME:
            return False
        if name == MCP_SINGLE_TOOL_NAME and arguments.get("list_tools") is True:
            return False
        if name in {MCP_CALL_TOOL_NAME, MCP_SINGLE_TOOL_NAME}:
            if self.mcp is None:
                return False
            server = arguments.get("server")
            tool = arguments.get("tool")
            if not isinstance(server, str) or not isinstance(tool, str):
                return False
            try:
                return await self.mcp.needs_confirmation(server, tool)
            except Exception:
                logger.warning("mcp confirmation lookup failed; the call will report it")
                return False
        if name == SCHEDULE_TOOL_NAME:
            # Only a request for mail and calendar permissions asks; every
            # other schedule action runs at once.
            return schedule_requests_grants(arguments)
        if name in GOOGLE_APPROVAL_TOOL_NAMES:
            # Sending mail, trashing it, and changing the calendar ask (a schedule
            # that opted in skips the card in its own runs; see AgentService._plan_call).
            return True
        if await self._asks_before(name, arguments) is not None:
            return True
        if name == MOVE_TOOL_NAME and await self._move_changes_access(arguments):
            # A move that changes who can see files always asks, whatever
            # the Librarian access switch says.
            return True
        return self.requires_confirmation(name, arguments)

    async def _move_changes_access(self, arguments: Mapping[str, Any]) -> bool:
        """Dry-run a move: does it give or take away another account's access?

        A move the plan refuses (invalid arguments, a refusal, no mover)
        returns false: running it reports the same error and changes nothing.
        Any other failure fails closed: the person is asked.
        """
        try:
            parsed = MoveFileDirectoryArgs.model_validate(dict(arguments))
            async with self.service_scope() as services:
                if services.mover is None:
                    return False
                source = await move_source(parsed, services)
                planned = await services.mover.preview(source, parsed.to_path)
        except (ValidationError, KnowledgeError, AgentError):
            return False
        except Exception:
            logger.warning("move access check failed; the move will ask")
            return True
        return move_changes_access(planned)

    async def google_withheld(self) -> dict[str, str]:
        """The Google tools this account cannot use now, each with its reason.

        Root has not configured Google (``google_not_configured``), the account
        has not connected it (``no_google_connection``), the connection must be
        reconnected (``google_reconnect_needed``), or the person did not grant
        the scope a tool needs (``google_scope_missing``). A failed lookup
        withholds them all.
        """
        if self.google is None:
            return dict.fromkeys(sorted(GOOGLE_TOOL_NAMES), REASON_NO_GOOGLE_CONNECTION)
        try:
            availability = await self.google.availability()
        except Exception:
            logger.warning("google availability lookup failed; withholding the Google tools")
            return dict.fromkeys(sorted(GOOGLE_TOOL_NAMES), REASON_NO_GOOGLE_CONNECTION)
        return google_tool_reasons(
            availability.state,
            gmail=availability.gmail,
            calendar=availability.calendar,
            contacts=availability.contacts,
        )

    async def google_preview(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        conversation_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """The approval card of a Google action, or the error it would end with.

        A send whose inline images cannot be embedded fails at once and never
        asks; otherwise the card is enriched when Google can be read.
        """
        started = time.perf_counter()
        try:
            preview = await google_approval_preview(
                name,
                arguments,
                self.google,
                mail_images=self.mail_images,
                conversation_id=conversation_id,
            )
        except MailImageError as exc:
            return None, _error(name, MAIL_IMAGE_ERROR_CODE, str(exc), _elapsed_ms(started))
        return preview, None

    async def schedule_preview(
        self,
        arguments: Mapping[str, Any],
        *,
        run_id: int | None,
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """The approval card of a schedule request, or the error it would end with."""
        started = time.perf_counter()
        try:
            parsed = ManageScheduleArgs.model_validate(dict(arguments))
            async with self.service_scope() as services:
                preview = await schedule_request_preview(parsed, services, run_id=run_id)
        except ValidationError as exc:
            name = SCHEDULE_TOOL_NAME
            return None, _error(
                name, _validation_code(exc), _format_validation(exc, name), _elapsed_ms(started)
            )
        except (KnowledgeError, AgentError) as exc:
            return None, _error(
                SCHEDULE_TOOL_NAME, _exception_code(exc), str(exc), _elapsed_ms(started)
            )
        return {**preview, "tools_version": TOOLS_VERSION}, None

    async def mcp_available(self) -> bool:
        """Whether the account has an enabled MCP server with a usable tool."""
        if self.mcp is None:
            return False
        try:
            return await self.mcp.has_usable_tools()
        except Exception:
            logger.warning("mcp availability lookup failed; withholding the MCP tools")
            return False

    def validate_arguments(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        parse_error: str | None = None,
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """Validate a confirmation call and return normalized arguments.

        Invalid arguments produce an ordinary tool error result, not an
        approval. Only validated arguments are persisted on the approval row.
        """
        started = time.perf_counter()
        spec = _SPECS.get(name)
        if spec is None:
            return None, _error(
                name,
                "tool_unavailable",
                f"Tool {name!r} is not available in this conversation.",
                _elapsed_ms(started),
            )
        if parse_error is not None:
            return None, _error(
                name,
                "invalid_tool_arguments",
                parse_error,
                _elapsed_ms(started),
            )
        try:
            parsed = spec.args_model.model_validate(arguments)
        except ValidationError as exc:
            return None, _error(
                name,
                _validation_code(exc),
                _format_validation(exc, name),
                _elapsed_ms(started),
            )
        return parsed.model_dump(mode="json"), None

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        call_id: str,
        max_chars: int,
        parse_error: str | None = None,
        approved: bool = False,
        plot_limits: PlotLimits = DEFAULT_PLOT_LIMITS,
        companion: CompanionTurnContext | None = None,
        vision_enabled: bool = False,
        expected_fingerprint: str | None = None,
        legacy_path: bool = False,
        schedule_grants: Sequence[str] | None = None,
    ) -> ToolOutcome:
        """Execute one tool call and never raise for an expected failure.

        ``schedule_grants`` are the Google actions the person ticked when
        approving a ``manage_schedule`` request; ``None`` with ``approved``
        grants everything the request asked for. They are never read from the
        model and only take effect on an approved request.

        ``expected_fingerprint`` comes from an approved library change's card:
        the call recomputes it first and refuses with ``approval_stale`` when
        what it covers changed since the person saw the card.

        ``approved`` is set only by the backend after a human resolves a durable
        approval. Model-supplied ``user_confirmed`` never authorizes a write.
        ``plot_limits`` carries the stored render_plot budgets; its default keeps
        direct callers on the module defaults. ``companion`` is the run's
        companion state; when present, a successful result may carry the
        companion's own memories in one separate block. Tools are always the
        latest: no behaviour depends on the conversation's frozen tools
        version. ``legacy_path`` is set only with ``approved`` when the
        resumed approval was stored before file ids existed (its card has no
        ``tools_version``): its ``text_edit`` or ``trash`` delete naming an
        existing file by path runs as it was approved. Every other call, a
        resumed v38 approval included, is checked against the current rules
        (a path on an existing file is refused with its id, an older id with
        the current one). ``vision_enabled`` says whether the current
        chat model accepts image input; ``read_file`` attaches an image only
        when it does.
        """
        started = time.perf_counter()
        spec = _SPECS.get(name)
        if spec is None:
            return _error(
                name,
                "tool_unavailable",
                f"Tool {name!r} is not available in this conversation.",
                _elapsed_ms(started),
            )
        if parse_error is not None:
            return _error(
                name,
                "invalid_tool_arguments",
                parse_error,
                _elapsed_ms(started),
            )
        try:
            parsed = spec.args_model.model_validate(arguments)
        except ValidationError as exc:
            return _error(
                name,
                _validation_code(exc),
                _format_validation(exc, name),
                _elapsed_ms(started),
            )
        if not approved:
            capability = await self._asks_before(name, parsed.model_dump())
            if capability is not None:
                # The run loop pauses such a call for approval; one that arrives
                # here unapproved anyway (a compaction turn, a direct call) is
                # refused before anything changes.
                return _error(
                    name,
                    "approval_required",
                    _APPROVAL_REQUIRED[capability],
                    _elapsed_ms(started),
                )
            if name == MOVE_TOOL_NAME and await self._move_changes_access(parsed.model_dump()):
                return _error(
                    name,
                    "approval_required",
                    MOVE_ACCESS_APPROVAL_REQUIRED,
                    _elapsed_ms(started),
                )
            if name == SCHEDULE_TOOL_NAME and schedule_requests_grants(parsed.model_dump()):
                # A permission request runs only through the person's approval.
                return _error(
                    name,
                    "approval_required",
                    AgentScheduleApprovalRequiredError().args[0],
                    _elapsed_ms(started),
                )
        if name in MCP_TOOL_NAMES:
            if self.mcp is None:
                return _error(
                    name,
                    "tool_unavailable",
                    f"Tool {name!r} is not available in this conversation.",
                    _elapsed_ms(started),
                )
            return await self._execute_mcp(name, parsed, max_chars, approved, started)
        if name in GOOGLE_TOOL_NAMES:
            return await self._execute_google(
                name,
                parsed,
                max_chars,
                approved,
                started,
                conversation_id=companion.conversation_id if companion is not None else None,
            )
        if (
            spec.requires_confirmation
            and not approved
            and not _writes_agent_memory(name, parsed.model_dump())
        ):
            return _error(
                name,
                "memory_confirmation_required",
                "The user must approve this memory action in the interface before it runs.",
                _elapsed_ms(started),
            )

        images = _ImageContext(self.tool_images, vision_enabled)
        legacy = approved and legacy_path
        timer = PhaseTimer()
        try:
            async with self.service_scope() as services:
                if expected_fingerprint is not None and name in FILE_CHANGE_TOOLS:
                    current = await current_fingerprint(parsed, services, legacy_path=legacy)
                    if current is not None and current != expected_fingerprint:
                        raise AgentApprovalStaleError()
                with timer.phase("dispatch"):
                    content, data, resource = await _dispatch(
                        name,
                        parsed,
                        services,
                        plot_limits,
                        images=images,
                        legacy_path=legacy,
                        turn=companion,
                        schedule_grants=(
                            (list(SCHEDULE_GRANTS) if schedule_grants is None else schedule_grants)
                            if approved
                            else None
                        ),
                    )
                # The companion's own memories recalled beside this result.
                with timer.phase("lore"):
                    contributions = await _companion_contributions(
                        name,
                        parsed,
                        content,
                        resource,
                        services,
                        companion,
                    )
        except WebResearchError as exc:
            # A failure from the external web provider is a "tool failure", not a
            # stream failure: return a tool result with a stable code so the SSE
            # stream can continue and the model can rewrite the query or explain
            # the limitation.
            return _error(
                name,
                _web_error_code(exc, name),
                str(exc),
                _elapsed_ms(started),
            )
        except (TextEditNoMatchError, TextEditAmbiguousMatchError) as exc:
            return _text_edit_match_error(
                name, exc, _elapsed_ms(started), min(max_chars, TEXT_EDIT_ERROR_MAX_CHARS)
            )
        except FileMoveRefusedError as exc:
            return _move_refused(name, exc, _elapsed_ms(started))
        except (KnowledgeError, AgentError) as exc:
            return _error(
                name,
                _exception_code(exc),
                str(exc),
                _elapsed_ms(started),
            )
        except Exception:
            logger.exception("Agent tool %s failed", name)
            return _error(
                name,
                "tool_execution_failed",
                "The tool could not complete.",
                _elapsed_ms(started),
            )

        # An SVG read renders here, with no database session open.
        render_note = ""
        if images.pending_svg is not None:
            render_note, svg_data = await _svg_rendition(images.pending_svg, images)
            data = {**data, **svg_data}
        duration = _elapsed_ms(started)
        block = render_contributions(contributions)
        if block and len(block) > max_chars * COMPANION_BLOCK_SHARE:
            block, contributions = "", []
        # The render note is reserved first, so clipping never drops it.
        archive_budget = max(0, max_chars - len(block) - len(render_note))
        tool_truncated = len(content) > archive_budget
        bounded = (
            clip_markup(content, archive_budget, reason="tool_result_text_max_chars")
            + render_note
            + block
        )
        if contributions:
            data = {**data, "lore": contribution_data(contributions)}
            if companion is not None:
                companion.remember(contributions)
        payload: dict[str, Any] = {
            **data,
            "tool": name,
            "status": "ok",
            "duration_ms": duration,
        }
        if name in WEB_TOOL_NAMES or name in READ_TOOL_NAMES:
            # data["truncated"] for web_search / web_fetch is a service (provider)
            # fact, and for read_file / read_memory it says more text follows the
            # slice read; extra clipping in the tool layer is recorded separately
            # as tool_truncated, and the two must not overwrite each other.
            payload["tool_truncated"] = tool_truncated
            payload.setdefault("truncated", tool_truncated)
        else:
            payload["truncated"] = tool_truncated
        logger.info(
            "agent tool phases tool=%s lore_blocks=%d total_ms=%d %s",
            name,
            len(contributions),
            timer.total_ms(),
            timer.render(),
        )
        return ToolOutcome(content=bounded, data=payload, resource=resource)

    async def _execute_google(
        self,
        name: str,
        parsed: BaseModel,
        max_chars: int,
        approved: bool,
        started: float,
        *,
        conversation_id: int | None = None,
    ) -> ToolOutcome:
        """Run a Gmail, Calendar, or Contacts tool outside the service scope.

        A send, a trash, a calendar change, or a contact change runs only
        after the person approved it; one that arrives here unapproved (a
        compaction turn, a direct call) is refused before Google is asked
        anything.
        """
        if self.google is None:
            return _google_unavailable(name, _elapsed_ms(started))
        if name in GOOGLE_APPROVAL_TOOL_NAMES and not approved:
            return _error(
                name,
                "approval_required",
                "The person must approve this Google action in the interface before it runs.",
                _elapsed_ms(started),
            )
        try:
            content, data = await google_run(
                name,
                parsed,
                self.google,
                mail_images=self.mail_images,
                conversation_id=conversation_id,
            )
        except ConnectorError as exc:
            return _error(name, exc.code, str(exc), _elapsed_ms(started))
        except MailImageError as exc:
            return _error(name, MAIL_IMAGE_ERROR_CODE, str(exc), _elapsed_ms(started))
        except Exception:
            logger.exception("Agent tool %s failed", name)
            return _error(
                name,
                "tool_execution_failed",
                "The tool could not complete.",
                _elapsed_ms(started),
            )
        bounded = clip_markup(content, max_chars, reason="tool_result_text_max_chars")
        return ToolOutcome(
            content=bounded,
            data={
                **data,
                "tool": name,
                "status": "ok",
                "duration_ms": _elapsed_ms(started),
                "truncated": len(content) > max_chars,
            },
        )

    async def _execute_mcp(
        self,
        name: str,
        parsed: BaseModel,
        max_chars: int,
        approved: bool,
        started: float,
    ) -> ToolOutcome:
        """Run mcp outside the service scope; the old names are its aliases.

        ``mcp_tools`` runs as ``mcp(list_tools=true, server, tool)`` and
        ``mcp_call`` as ``mcp(server, tool, arguments)``, in every conversation,
        so old history, pending approvals, and a model that still emits them
        keep working. The legacy argument models already validated the same
        patterns and bounds.
        """
        assert self.mcp is not None
        try:
            content, data = await mcp_run(_as_mcp_args(name, parsed), self.mcp, approved=approved)
        except McpInvalidArgumentsError as exc:
            return _mcp_invalid_arguments(name, exc, _elapsed_ms(started))
        except McpToolPendingError as exc:
            return _mcp_pending(name, exc, _elapsed_ms(started))
        except McpError as exc:
            return _error(name, exc.code, str(exc), _elapsed_ms(started))
        except Exception:
            logger.exception("Agent tool %s failed", name)
            return _error(
                name,
                "tool_execution_failed",
                "The tool could not complete.",
                _elapsed_ms(started),
            )
        bounded = clip_markup(content, max_chars, reason="tool_result_text_max_chars")
        return ToolOutcome(
            content=bounded,
            data={
                **data,
                "tool": name,
                "status": "ok",
                "duration_ms": _elapsed_ms(started),
                "truncated": len(content) > max_chars,
            },
        )


def _google_unavailable(name: str, duration_ms: int) -> ToolOutcome:
    return _error(
        name,
        "tool_unavailable",
        f"Tool {name!r} is not available in this conversation.",
        duration_ms,
    )


def _as_mcp_args(name: str, parsed: BaseModel) -> McpArgs:
    """The mcp call an mcp_tools or mcp_call call stands for."""
    if isinstance(parsed, McpArgs):
        return parsed
    if isinstance(parsed, McpCallArgs):
        return McpArgs.model_construct(
            list_tools=False,
            server=parsed.server,
            tool=parsed.tool,
            arguments=dict(parsed.arguments),
        )
    if isinstance(parsed, McpToolsArgs):
        return McpArgs.model_construct(
            list_tools=True, server=parsed.server, tool=parsed.tool, arguments=None
        )
    raise ValueError(f"No handler is registered for tool {name!r}.")  # pragma: no cover


def _mcp_pending(name: str, exc: McpToolPendingError, duration_ms: int) -> ToolOutcome:
    """A pending tool's refusal; the UI data lets the card link to the server page."""
    outcome = _error(name, exc.code, str(exc), duration_ms)
    extra: dict[str, Any] = {"mcp_pending": True}
    if exc.server_slug is not None:
        extra["mcp_server"] = exc.server_slug
    if exc.server_id is not None:
        extra["mcp_server_id"] = exc.server_id
    if exc.tool is not None:
        extra["mcp_tool"] = exc.tool
    return ToolOutcome(
        content=outcome.content,
        data={**outcome.data, **extra},
        status=outcome.status,
        error_code=outcome.error_code,
    )


def _mcp_invalid_arguments(
    name: str,
    exc: McpInvalidArgumentsError,
    duration_ms: int,
) -> ToolOutcome:
    """An argument mismatch quotes the approved schema so the model can fix it."""
    outcome = _error(name, exc.code, str(exc), duration_ms)
    schema = f"<input_schema>{clipped_text(exc.schema_json, 8_000)}</input_schema>"
    return ToolOutcome(
        content=f"<mcp_error>{outcome.content}{schema}</mcp_error>",
        data=outcome.data,
        status=outcome.status,
        error_code=outcome.error_code,
    )


def _companion_signal(
    name: str,
    args: BaseModel,
    content: str,
    resource: dict[str, Any] | None,
    companion: CompanionTurnContext,
) -> ContextSignal | None:
    """Return the signal one successful tool result gives the companion."""
    if name not in COMPANION_SIGNAL_TOOLS:
        return None
    query: str | None = None
    resource_ref: tuple[str, int] | None = None
    title: str | None = None
    if resource is not None:
        kind = resource.get("resource_type")
        resource_id = resource.get("resource_id")
        if isinstance(kind, str) and isinstance(resource_id, int):
            resource_ref = (kind, resource_id)
        raw_title = resource.get("title")
        title = raw_title if isinstance(raw_title, str) else None
    text = signal_text(query, title, content)
    if not text:
        return None
    return ContextSignal(
        site="tool_result",
        conversation_id=companion.conversation_id,
        text=text,
        run_id=companion.run_id,
        tool_name=name,
        resource=resource_ref,
        offered_this_run=frozenset(companion.offered),
        query=query,
    )


async def _companion_contributions(
    name: str,
    args: BaseModel,
    content: str,
    resource: dict[str, Any] | None,
    services: AgentToolServices,
    companion: CompanionTurnContext | None,
) -> list[ContextContribution]:
    """Ask the companion contributor about one result, never raising."""
    if companion is None or is_self_scope(args):
        # Reading her own memories draws no further asides.
        return []
    try:
        contributor = getattr(services, "companion_context", None)
        if contributor is None:
            return []
        signal = _companion_signal(name, args, content, resource, companion)
        if signal is None:
            return []
        return await contributor.contribute(signal)
    except Exception:
        logger.warning("companion context failed for tool %s; continuing without it", name)
        return []


@dataclass
class _ImageContext:
    """What an image read_file needs beyond the session-bound services.

    ``pending_svg`` is set by an SVG ``read_image`` read: the drawing is
    rendered after the tool's database session is closed.
    """

    service: ToolImageService | None
    vision_enabled: bool
    pending_svg: int | None = None


async def _dispatch(
    name: str,
    args: BaseModel,
    services: AgentToolServices,
    plot_limits: PlotLimits,
    *,
    images: _ImageContext | None = None,
    legacy_path: bool = False,
    turn: CompanionTurnContext | None = None,
    schedule_grants: Sequence[str] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Run one validated call; every tool is always the latest (archive-tools-v38).

    ``legacy_path`` is set only when an approved call is resumed: an approval
    made before file ids existed may name an existing file by path. ``turn``
    names the run (and conversation) making the call, when there is one.
    """
    if is_self_scope(args):
        if isinstance(args, SearchKnowledgeScopedArgs):
            return await self_search(args, services)
        if isinstance(args, ReadTimelineScopedArgs):
            return await self_timeline(args, services, paged=True)
        if isinstance(args, ReadMemoryScopedArgs):
            return await self_read_memory(args, services)
        if isinstance(args, HistoryMessageScopedArgs):
            if args.grep is not None:
                return await self_history_grep(args, services)
            return await self_history_message(args, services)
    if name == "search_knowledge" and isinstance(args, SearchKnowledgeArgs):
        return await _search_knowledge(args, services)
    if name == "recall_my_memories" and isinstance(args, RecallMyMemoriesArgs):
        return await _recall_my_memories(args, services)
    if name == "read_file" and isinstance(args, ReadFileArgs):
        return await _read_file(args, services, images)
    if name == "read_timeline" and isinstance(args, ReadTimelineArgs):
        return await _read_timeline(args, services)
    if name == "read_path" and isinstance(args, ReadPathArgs):
        return await _read_path(args, services)
    if name == "read_memory" and isinstance(args, ReadMemoryArgs):
        return await _read_memory(args, services)
    if name == "read_summary" and isinstance(args, ReadSummaryArgs):
        return await _read_summary(args, services)
    if name == "history_message" and isinstance(args, HistoryMessageArgs):
        if args.grep is not None:
            return await _history_grep(args, services)
        return await _history_message(args, services)
    if name == "save_memory" and isinstance(args, SaveMemoryArgs):
        return await _save_memory(args, services)
    if name == TEXT_EDIT_TOOL_NAME and isinstance(args, TextEditArgs):
        return await _text_edit(args, services, legacy_path=legacy_path)
    if name == TRASH_TOOL_NAME and isinstance(args, TrashArgs):
        return await run_trash(args, services, legacy_path=legacy_path)
    if name == MOVE_TOOL_NAME and isinstance(args, MoveFileDirectoryArgs):
        return await run_move(args, services)
    if name == DOWNLOAD_URL_TOOL_NAME and isinstance(args, DownloadUrlArgs):
        return await _download_url(args, services, turn)
    if name == SCHEDULE_TOOL_NAME and isinstance(args, ManageScheduleArgs):
        return await run_manage_schedule(
            args,
            services,
            run_id=turn.run_id if turn is not None else None,
            granted=schedule_grants,
        )
    if name == "present_resource" and isinstance(args, PresentResourceArgs):
        return await _present_resource(args, services)
    if name == "calculate" and isinstance(args, CalculateArgs):
        return await _calculate(args)
    if name == "render_plot" and isinstance(args, RenderPlotArgs):
        return await _render_plot(args, plot_limits)
    if name == "web_search" and isinstance(args, WebSearchArgs):
        return await _web_search(args, services)
    if name == "web_fetch" and isinstance(args, WebFetchArgs):
        return await _web_fetch(args, services)
    if name == "companion_action" and isinstance(args, CompanionActionArgs):
        return await _companion_action(args)
    raise ValueError(f"No handler is registered for tool {name!r}.")


async def _download_url(
    args: DownloadUrlArgs,
    services: AgentToolServices,
    turn: CompanionTurnContext | None = None,
) -> tuple[str, dict[str, Any], None]:
    """Queue one download and return at once; the worker runs it.

    ``data.download_id`` (and the whole queued row in ``data.download``) lets
    the chat render the live download card, also after a reload. With
    wake-ups on, the download names the calling run, so the agent is woken
    in this conversation when it ends (archive-tools-v43).
    """
    if services.url_downloads is None:
        raise AgentUrlDownloadUnavailableError()
    download = await services.url_downloads.enqueue(
        args.url,
        folder=args.folder,
        file_name=args.file_name,
        conversation_id=turn.conversation_id if turn is not None else None,
        origin_run_id=turn.run_id if turn is not None else None,
    )
    wakes = services.url_downloads.wakes_agent and turn is not None and turn.run_id is not None
    element = attributes(
        {
            "id": f"dl_{download.id}",
            "download_id": download.id,
            "status": download.status,
            "url": download.url,
            "path": download.target_path,
        }
    )
    note_text = DOWNLOAD_WAKEUP_NOTE if wakes else DOWNLOAD_NOTE
    note = f"<download_note>{xml_text(note_text)}</download_note>"
    content = f"<download{element}>{note}</download>"
    data: dict[str, Any] = {
        "download_id": download.id,
        "download": download.model_dump(mode="json"),
    }
    return content, data, None


def _search_limits(
    args: SearchKnowledgeArgs,
    services: AgentToolServices,
) -> tuple[int, int, int]:
    """Return ``(memory, file, summary)`` limits for one search_knowledge call.

    An explicit ``result_number`` applies to every kind. Omitted, each kind
    uses the archive's configured top-k (root, Settings → Search index), or
    ``DEFAULT_SEARCH_RESULT_NUMBER`` without one.
    """
    if args.result_number is not None:
        return args.result_number, args.result_number, args.result_number

    def configured(value: int | None) -> int:
        return DEFAULT_SEARCH_RESULT_NUMBER if value is None else value

    return (
        configured(services.memory_search_top_k),
        configured(services.file_search_top_k),
        configured(services.summary_search_top_k),
    )


async def _search_knowledge(
    args: SearchKnowledgeArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    result_number, file_result_number, summary_result_number = _search_limits(args, services)
    timer = PhaseTimer()
    with timer.phase("search"):
        result = await services.search_service.search(
            args.query,
            result_number=result_number,
            include_history=args.include_superseded,
            file_result_number=file_result_number,
            summary_result_number=summary_result_number,
            # An explicit result_number caps the past-conversation windows too;
            # omitted, history keeps its own default (HISTORY_RESULT_LIMIT).
            history_result_number=args.result_number,
        )
    render_started = time.perf_counter()
    content: list[str] = [
        _empty(
            "result_counts",
            {
                "files": len(result.file_results),
                "memories": len(result.memory_results),
                "summaries": len(result.summary_results),
                "history_messages": len(result.history_results),
            },
        )
    ]
    for file_result in result.file_results:
        source_attrs: dict[str, object] = {
            "kind": "file",
            "ref": file_ref(file_result.file_id, file_result.raw_file_path),
            "chunk": file_result.chunk,
            "updated": file_result.update_time.isoformat(),
            **page_attributes(file_result.page_start, file_result.page_end),
            **shared_source_attributes(file_result),
        }
        content.append(
            _open("source", source_attrs)
            + clipped_text(file_result.content, SOURCE_EXCERPT_LIMIT)
            + _close("source")
        )
    for memory_result in result.memory_results:
        content.append(
            _open(
                "source",
                {
                    "kind": "memory",
                    "id": memory_result.memory_id,
                    "title": memory_result.title,
                    "chunk": memory_result.chunk,
                    "memory_chars": memory_result.memory_chars,
                    "updated": memory_result.update_time.isoformat(),
                },
            )
            + clipped_text(memory_result.content, SOURCE_EXCERPT_LIMIT)
            + _close("source")
        )
    timer.add("render", time.perf_counter() - render_started)
    with timer.phase("history_labels"):
        labels = await _history_labels(
            services,
            [item.entry_id for item in result.history_results],
        )
    render_started = time.perf_counter()
    for history_result in result.history_results:
        label = labels.get(history_result.entry_id)
        window_attrs: dict[str, object] = {
            "id": history_result.entry_id,
            "chunk": history_result.chunk,
            "score": history_result.score,
        }
        if label is not None:
            window_attrs["role"] = label.role
            window_attrs["speaker"] = _speaker(label)
            window_attrs.update(_compaction_attributes(label))
        content.append(
            _open("history_message", window_attrs)
            + xml_text(history_result.content)
            + _close("history_message")
        )
    if any(label.is_compaction for label in labels.values()):
        content.append(_compaction_hint())
    for summary_result in result.summary_results:
        # A summary is a compressed view, not the original text. The XML itself
        # must carry view / memory_count / coverage so the model can tell this is
        # not a raw memory even if it ignores the system prompt.
        coverage_start = summary_result.period_start.isoformat()
        coverage_end = summary_result.period_end.isoformat()
        content.append(
            _open(
                "source",
                {
                    "kind": "summary",
                    "id": summary_result.memory_summary_id,
                    "chunk": summary_result.chunk,
                    "summary_chars": summary_result.summary_chars,
                    "start": coverage_start,
                    "end": coverage_end,
                    "view": COMPRESSED_VIEW,
                    "memory_count": summary_result.memory_count,
                },
            )
            + _compressed_view(
                coverage_start=coverage_start,
                coverage_end=coverage_end,
                memory_count=summary_result.memory_count,
            )
            + clipped_text(summary_result.content, SOURCE_EXCERPT_LIMIT)
            + _close("source")
        )
    if len(content) > 1:
        content.append(_open("search_note") + xml_text(SEARCH_NOTE) + _close("search_note"))
    data = {
        "query": result.query,
        "result_number": result.result_number,
        "file_results": [
            {
                "file_id": item.file_id,
                "chunk": item.chunk,
                "raw_file_path": item.raw_file_path,
                "score": item.score,
                "excerpt": _excerpt(item.content),
                "viewer_url": _file_viewer_url(item.file_id, item.chunk),
                "page_start": item.page_start,
                "page_end": item.page_end,
                **shared_result_data(item),
            }
            for item in result.file_results
        ],
        "memory_results": [
            {
                "memory_id": item.memory_id,
                "title": item.title,
                "chunk": item.chunk,
                "score": item.score,
                "excerpt": _excerpt(item.content),
                "viewer_url": _memory_viewer_url(item.memory_id),
            }
            for item in result.memory_results
        ],
        "summary_results": [
            {
                "memory_summary_id": item.memory_summary_id,
                "chunk": item.chunk,
                "score": item.score,
                "excerpt": _excerpt(item.content),
                "view": COMPRESSED_VIEW,
                "memory_count": item.memory_count,
                "source_memory_ids": item.source_memory_ids,
                "period_start": item.period_start.isoformat(),
                "period_end": item.period_end.isoformat(),
            }
            for item in result.summary_results
        ],
        "history_results": [
            {
                "entry_id": item.entry_id,
                "chunk": item.chunk,
                "chunk_id": item.chunk_id,
                "score": item.score,
                "vector_score": item.vector_score,
                "text_score": item.text_score,
                "matched_by": item.matched_by,
                "excerpt": _excerpt(item.content),
                **_history_label_data(labels.get(item.entry_id)),
            }
            for item in result.history_results
        ],
    }
    rendered = "".join(content)
    timer.add("render", time.perf_counter() - render_started)
    logger.info(
        "search_knowledge phases files=%d memories=%d summaries=%d history=%d "
        "result_chars=%d total_ms=%d %s",
        len(result.file_results),
        len(result.memory_results),
        len(result.summary_results),
        len(result.history_results),
        len(rendered),
        timer.total_ms(),
        timer.render(),
    )
    return rendered, data, None


class _TextReadResult(Protocol):
    """A read of one text: a file read (``FileTextReadSchema``) or a ``TextRead``."""

    @property
    def total_chars(self) -> int: ...

    @property
    def offset_start(self) -> int: ...

    @property
    def offset_end(self) -> int: ...

    @property
    def show_char_length(self) -> int: ...

    @property
    def requested_char_length(self) -> int: ...

    @property
    def truncated(self) -> bool: ...

    @property
    def next_offset(self) -> int | None: ...

    @property
    def notes(self) -> Sequence[str]: ...


# read_file on an image file (archive-tools-v26 onward): what the model got.
IMAGE_SUMMARY_LIMIT = 1_200
_IMAGE_NOTES = {
    "attached": (
        "The picture itself is attached right after this result, at most "
        f"{READ_IMAGE_MAX_EDGE} pixels on the long side."
    ),
    "thumbnail_attached": (
        "A small thumbnail of the picture, at most "
        f"{IMAGE_THUMBNAIL_MAX_EDGE} pixels on the long side, is attached right "
        "after this result. Call read_file with read_image=true to see it in detail."
    ),
    "thumbnail_fallback": (
        "The original picture is not stored, so only its small thumbnail is "
        "attached right after this result."
    ),
    "no_vision": (
        "No picture is attached because the current model cannot see images. "
        "Answer from the text and say that you could not look at the picture itself."
    ),
    "unavailable": ("The picture could not be loaded, so none is attached. Answer from the text."),
    "not_an_image": (
        "read_image applies only to image files (.jpg, .jpeg, .png, .webp) and "
        "SVG drawings (.svg); this file's text is returned as usual."
    ),
}
GREP_HINT = (
    "Cite a match as [file:id#chunk]. Before answering, read the text around it "
    "with read_file offset (a little before the match's offset_start)."
)
GREP_MORE_HINT = (
    "More chunks match than are listed. Narrow grep with a longer phrase, or read "
    "the listed chunks first."
)


async def _read_file(
    args: ReadFileArgs,
    services: AgentToolServices,
    images: _ImageContext | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Read or grep one file and, with ``show_user_file``, show its card."""
    try:
        content, data, file = await _read_file_body(args, services, images)
    except FileRecordNotFoundError:
        # Not the caller's own file: a file shared with them may still be read.
        shared = await read_shared_file(args, services, _read_file_body)
        if shared is None:
            raise
        return shared
    if not args.show_user_file:
        return content, data, None
    if "page_status" in data:
        return content + _empty("not_shown_to_user", {"reason": data["page_status"]}), data, None
    if file is None:
        try:
            file = await services.file_service.get_file(args.file_id)
        except FileRecordNotFoundError:
            if data.get("indexed") is not False:
                raise
            # A reserved id whose version the worker has not published yet:
            # the text is read, the card follows once the version exists, so
            # the card never shows another version than the text returned.
            return content + _empty("not_shown_to_user", {"reason": "indexing"}), data, None
    if file.deleted_at is not None:
        return content + _empty("not_shown_to_user", {"reason": "deleted"}), data, None
    # The chunk the read started at (a chunk or page read), else the first
    # chunk it touches.
    chunk: int | None = None
    if args.grep is None:
        span = data.get("chunk_span")
        start = span.get("chunk") if isinstance(span, dict) else data.get("chunk_start")
        chunk = int(start) if isinstance(start, int) else None
    resource = _file_resource(
        file,
        chunk,
        page=args.page,
        excerpt=_shown_file_excerpt(data),
        preview=await _card_preview(services, file.id),
        live_preview=True,
    )
    return content + _shown_element(resource), {**data, "resource": resource}, resource


async def _card_preview(
    services: AgentToolServices,
    file_id: int,
) -> FileCardPreviewSchema | None:
    """The shown card's live text or table; a failure keeps the thumbnail card."""
    try:
        return await services.file_service.card_preview(file_id)
    except Exception as exc:  # the card is UI-only; never fail the tool for it
        logger.warning("Chat card preview unavailable (%s)", type(exc).__name__)
        return None


async def _read_file_body(
    args: ReadFileArgs,
    services: AgentToolServices,
    images: _ImageContext | None = None,
    reader: FileTextReaderProtocol | None = None,
) -> tuple[str, dict[str, Any], FileSchema | None]:
    """Read one slice of a file's text, grep one file, or show an image file.

    Without ``images`` (a direct call with no image service) an image file
    returns its text only. ``reader`` replaces the caller's own files (a
    file shared with them, see ``shared_file_tools``).
    """
    files: FileTextReaderProtocol = reader or services.file_service
    if args.grep is not None:
        grep_content, grep_data = await _grep_file(args, services, files)
        return grep_content, grep_data, None
    mode = FILE_READ_MODE_CHUNK
    if args.page is not None:
        mode = FILE_READ_MODE_PAGE
        location = await files.locate_page(args.file_id, args.page)
        if location.chunk is None:
            return await _page_missing(args.page, location, services)
        result = await files.read_text(args.file_id, chunk=location.chunk, length=args.read_length)
    elif args.offset is not None:
        mode = FILE_READ_MODE_OFFSET
        result = await files.read_text(args.file_id, offset=args.offset, length=args.read_length)
    else:
        result = await files.read_text(args.file_id, chunk=args.chunk or 1, length=args.read_length)
    content = (
        _open(
            "file",
            {
                "ref": file_ref(result.file_id, result.raw_file_path),
                "name": result.file_name,
                "mode": mode,
                **_read_attributes(result),
                "total_chunks": result.total_chunks,
                "chunk_start": result.chunk_start,
                "chunk_end": result.chunk_end,
                # The page asked for, on a page read.
                "page": args.page,
                **_covered_pages(result.page_start, result.page_end),
                **_unindexed_attribute(result.indexed),
                **_verbatim_attribute(result.verbatim),
            },
        )
        + _read_note(verbatim=result.verbatim)
        + _version_note(is_current=result.is_current)
        + _empty("seams", _seam_attributes(result))
        + _open("text")
        + (cdata_text(result.text) if result.verbatim else xml_text(result.text))
        + _close("text")
        + _close("file")
    )
    data: dict[str, Any] = {
        "file_id": result.file_id,
        "raw_file_path": result.raw_file_path,
        "file_name": result.file_name,
        "mode": mode,
        **_read_data(result),
        "total_chunks": result.total_chunks,
        "chunk_start": result.chunk_start,
        "chunk_end": result.chunk_end,
        "page": args.page,
        "page_start": result.page_start,
        "page_end": result.page_end,
        "indexed": result.indexed,
        "verbatim": result.verbatim,
        "is_current": result.is_current,
        "spans": [span.model_dump() for span in result.spans],
        "seam_offsets": result.seam_offsets,
        "overlap_prev_chars": result.overlap_prev_chars,
        "overlap_next_chars": result.overlap_next_chars,
        "chunk_span": result.chunk_span.model_dump() if result.chunk_span else None,
        "viewer_url": _file_viewer_url(
            result.file_id,
            result.chunk_span.chunk if result.chunk_span else result.chunk_start,
            args.page,
        ),
        "content": result.text,
    }
    if images is None:
        return content, data, None
    suffix = PurePosixPath(result.file_name).suffix.lower()
    if suffix in SVG_EXTENSIONS and args.read_image:
        # The render runs after this tool's session closes (see execute).
        svg_data, svg_file = await _svg_card_data(result.file_id, services)
        data.update(svg_data)
        images.pending_svg = result.file_id
        return content, data, svg_file
    is_image = is_image_file(suffix)
    if not is_image:
        if args.read_image:
            content += _image_note("not_an_image")
            data["image_status"] = "not_an_image"
        return content, data, None
    file = await services.file_service.get_file(result.file_id)
    if args.read_image:
        content += _image_text(file)
    ref, note = await _image_rendition(args, file, services, images)
    content += _image_note(note)
    data.update(
        {
            "read_image": args.read_image,
            "image_attached": ref is not None,
            "image_status": note,
            "thumbnail": file.thumbnail.model_dump(mode="json") if file.thumbnail else None,
        }
    )
    if ref is not None:
        data[TOOL_IMAGE_DATA_KEY] = ref.to_data()
    return content, data, file


# How a read_file read was placed (spec mode field); grep is its own mode.
FILE_READ_MODE_OFFSET = "offset"
FILE_READ_MODE_CHUNK = "chunk"
FILE_READ_MODE_PAGE = "page"
FILE_READ_MODE_GREP = "grep"
# One line before every file read: what the coordinates mean.
READ_NOTE = (
    "<text> is one contiguous slice of the file's text, characters "
    "[offset_start, offset_end) of total_chars; continue with "
    f"offset=next_offset. Chunks overlap by {WINDOW_OVERLAP_CHARS} characters, "
    "but the text is never repeated: <seams> lists the chunks this slice touches as "
    "chunk:start-end (with their page), the chunk starts inside it, and how many "
    "of its characters the chunk before (overlap_prev_chars) and after "
    "(overlap_next_chars) also hold."
)
VERBATIM_NOTE = (
    'verbatim="true": the text and every snippet are the exact text of the '
    "stored file at their offsets, with every space, line break, and character "
    "as written; text containing <, &, or ]]> is wrapped in <![CDATA[ ... ]]> "
    "(a literal ]]> is split across two sections), so copy what is between the "
    "markers and it matches the file exactly, for example as text_edit old_str."
)


# A read by the id of an older version (archive-tools-v41): the result says so,
# since an id always reads its own version.
OLDER_VERSION_NOTE = (
    "This id is an older version of the file, not the current one. Listings and "
    "search name the current version's id."
)


def _version_note(*, is_current: bool) -> str:
    if is_current:
        return ""
    return _open("version_note") + xml_text(OLDER_VERSION_NOTE) + _close("version_note")


def _read_note(*, verbatim: bool) -> str:
    notes = [READ_NOTE, VERBATIM_NOTE] if verbatim else [READ_NOTE]
    return _open("read_note") + xml_text(" ".join(notes)) + _close("read_note")


def _read_attributes(read: _TextReadResult) -> dict[str, object]:
    """The shared coordinate attributes of a read (file or memory), spec §3."""
    values: dict[str, object] = {
        **coordinate_fields(read),
        "truncated": _xml_bool(read.truncated),
    }
    if read.notes:
        values["note"] = " ".join(read.notes)
    return values


def _read_data(read: _TextReadResult) -> dict[str, Any]:
    """The shared coordinate fields of a read, for the tool data."""
    return {**coordinate_fields(read), "notes": list(read.notes)}


def _seam_attributes(result: FileTextReadSchema) -> dict[str, object]:
    """``<seams>``: the chunks a read touches, as coordinates only (spec §3.1)."""
    return {
        "spans": " ".join(_span_token(span) for span in result.spans) or None,
        "seam_offsets": " ".join(str(offset) for offset in result.seam_offsets) or None,
        "overlap_prev_chars": result.overlap_prev_chars,
        "overlap_next_chars": result.overlap_next_chars,
    }


def _span_token(span: ChunkSpanSchema) -> str:
    """``5:1539-1795`` (chunk:start-end), with ``@p3`` or ``@p3-4`` when paged."""
    token = f"{span.chunk}:{span.offset_start}-{span.offset_end}"
    if span.page_start is None or span.page_end is None:
        return token
    if span.page_start == span.page_end:
        return f"{token}@p{span.page_start}"
    return f"{token}@p{span.page_start}-{span.page_end}"


def _covered_pages(page_start: int | None, page_end: int | None) -> dict[str, object]:
    """The pages a read covers: ``read_pages="3"`` or ``read_pages="3-4"``."""
    if page_start is None or page_end is None:
        return {}
    pages = str(page_start) if page_start == page_end else f"{page_start}-{page_end}"
    return {"read_pages": pages}


def _verbatim_attribute(verbatim: bool) -> dict[str, str]:
    """``verbatim="true"`` when the text shown is the stored original's exact slices."""
    return {"verbatim": _xml_bool(True)} if verbatim else {}


def _snippet_attributes(hit: ChunkGrepHitSchema) -> dict[str, object] | None:
    """Where a snippet was cut from the file's text, in the unit of every read."""
    return _offset_attributes(hit.snippet_char_start, hit.snippet_char_end) or None


def _unindexed_attribute(indexed: bool) -> dict[str, str]:
    """``indexed="false"`` when the chunks were cut now from text not yet indexed."""
    return {} if indexed else {"indexed": _xml_bool(False)}


async def _page_missing(
    page: int,
    location: FilePageLocationSchema,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], FileSchema]:
    """A page read that found no chunk: say why and which pages exist."""
    file = await services.file_service.get_file(location.file_id)
    reason = "no_pages" if location.first_page is None else "page_not_found"
    content = (
        _open(
            "file",
            {
                "ref": file_ref(file.id, file.raw_file_path),
                "name": file.file_name,
                "total_chunks": file.total_chunks,
                "page": page,
            },
        )
        + _empty(
            "empty",
            {
                "reason": reason,
                "first_page": location.first_page,
                "last_page": location.last_page,
            },
        )
        + _close("file")
    )
    data: dict[str, Any] = {
        "file_id": file.id,
        "raw_file_path": file.raw_file_path,
        "file_name": file.file_name,
        "total_chunks": file.total_chunks,
        "page": page,
        "page_status": reason,
        "first_page": location.first_page,
        "last_page": location.last_page,
        "chunks": [],
    }
    return content, data, file


def _image_note(status: str) -> str:
    return (
        _open("image_note", {"status": status})
        + xml_text(_IMAGE_NOTES[status])
        + _close("image_note")
    )


def _image_text(file: FileSchema) -> str:
    """The file-level text read_image adds: the AI summary and tags."""
    parts: list[str] = []
    if file.ai_summary:
        parts.append(
            _open("summary")
            + clipped_text(file.ai_summary, IMAGE_SUMMARY_LIMIT)
            + _close("summary")
        )
    if file.ai_tags:
        parts.append(_open("tags") + xml_text(", ".join(file.ai_tags)) + _close("tags"))
    if not parts:
        return ""
    return _open("image_file_text", {"id": file.id}) + "".join(parts) + _close("image_file_text")


async def _image_rendition(
    args: ReadFileArgs,
    file: FileSchema,
    services: AgentToolServices,
    images: _ImageContext,
) -> tuple[ToolImageRef | None, str]:
    """Choose and render the rendition, or say why there is none.

    A load or render failure never fails the tool: the text still answers.
    """
    if not images.vision_enabled:
        return None, "no_vision"
    reader = getattr(services, "image_reader", None)
    if images.service is None or reader is None:
        return None, "unavailable"
    variant: ImageVariant
    source: ImageSource
    if args.read_image and file.has_original:
        variant, source, note = "full", "original", "attached"
    elif args.read_image and file.thumbnail is not None:
        variant, source, note = "thumbnail", "stored_thumbnail", "thumbnail_fallback"
    elif not args.read_image and file.thumbnail is not None:
        variant, source, note = "thumbnail", "stored_thumbnail", "thumbnail_attached"
    elif not args.read_image and file.has_original:
        variant, source, note = "thumbnail", "original", "thumbnail_attached"
    else:
        return None, "unavailable"
    try:
        ref = await images.service.render_new(
            reader,
            file_id=file.id,
            variant=variant,
            source=source,
        )
    except (KnowledgeError, ToolImageRenderError, OSError) as exc:
        logger.warning(
            "agent read_file image rendition failed file_id=%s reason=%s",
            file.id,
            type(exc).__name__,
        )
        return None, "unavailable"
    return ref, note


# read_file(read_image=true) on an SVG drawing: what the <render_note> says.
SVG_RENDER_TIMEOUT_NOTE_SECONDS = round(SVG_RENDER_TIMEOUT)
_SVG_RENDER_FAILED = {
    "parse_error": "The SVG could not be parsed, so no picture is attached.",
    "render_error": "resvg could not draw this SVG, so no picture is attached.",
    "timeout": (
        f"Rendering took longer than {SVG_RENDER_TIMEOUT_NOTE_SECONDS} seconds and "
        "was stopped, so no picture is attached."
    ),
    "busy": (
        "The renderer is busy with other drawings, so this one was not rendered "
        "and no picture is attached; try again later if you need it."
    ),
    "too_large_input": (
        f"The SVG is larger than {SVG_SOURCE_MAX_BYTES // (1024 * 1024)} MiB, so it "
        "is not rendered and no picture is attached."
    ),
}
SVG_TEXT_STILL_READABLE = (
    "The text above is still readable and is the source to fix or edit (text_edit old_str)."
)
SVG_RENDER_OK_NOTE = (
    "resvg drew this SVG from the stored file, on white, at most "
    f"{SVG_READ_MAX_EDGE} pixels on the long side. It may differ slightly from a "
    "browser (no CSS animation, some filters). The text above is the source "
    "for edits (text_edit old_str); the picture is only a view of it. Reading "
    "the picture again after an edit is your choice, never automatic, and each "
    "attached picture adds to the context."
)
SVG_ATTACHED_NOTE = "The rendered picture is attached right after this result."
SVG_TEXT_FONTS_NOTE = (
    "Text elements are drawn with the bundled fonts only, so their glyphs may "
    "not match the fonts the SVG names."
)
SVG_BLANK_NOTE = (
    'blank="true": the picture is one uniform colour after rendering on white; '
    "light content on a transparent background is invisible here, so check "
    "the markup before concluding that nothing is drawn."
)
SVG_SKIPPED_NOTE = "skipped_external: references to other files or URLs were removed and not drawn."
SVG_UNSUPPORTED_NOTE = "unsupported: these elements are never drawn by resvg."


async def _svg_card_data(
    file_id: int,
    services: AgentToolServices,
) -> tuple[dict[str, Any], FileSchema | None]:
    """The UI data of an SVG ``read_image`` read that needs the tool's session."""
    try:
        file = await services.file_service.get_file(file_id)
    except KnowledgeError:
        file = None
    thumbnail = file.thumbnail if file is not None else None
    data: dict[str, Any] = {
        "read_image": True,
        "thumbnail": thumbnail.model_dump(mode="json") if thumbnail else None,
    }
    return data, file


async def _svg_rendition(
    file_id: int,
    images: _ImageContext,
) -> tuple[str, dict[str, Any]]:
    """Render an SVG file for ``read_image=true``: a ``<render_note>`` and the picture.

    Runs after the tool's database session is closed: the image service
    checks the owner and reads the bytes in its own short sessions and renders
    outside any session. The text chunks are always returned before this
    note. A model that cannot see images still gets the note, so a parse
    error with its line is reported, but no picture. Any failure keeps the
    text and attaches nothing.
    """
    if images.service is None:
        return _image_note("unavailable"), {"image_attached": False, "image_status": "unavailable"}
    try:
        outcome = await images.service.render_svg(file_id=file_id)
    except Exception as exc:  # runs outside execute's handlers: never fail the tool
        logger.warning(
            "agent read_file drawing failed file_id=%s reason=%s",
            file_id,
            type(exc).__name__,
        )
        return _image_note("unavailable"), {"image_attached": False, "image_status": "unavailable"}
    attach = outcome.ref is not None and images.vision_enabled
    if not images.vision_enabled:
        status = "no_vision"
    elif outcome.ref is not None:
        status = "attached"
    else:
        status = "unavailable"
    content = _render_note(outcome, attached=attach)
    if status == "no_vision":
        content += _image_note("no_vision")
    data: dict[str, Any] = {
        "image_attached": attach,
        "image_status": status,
        "render_note": _render_note_data(outcome),
    }
    if attach and outcome.ref is not None:
        data[TOOL_IMAGE_DATA_KEY] = outcome.ref.to_data()
    return content, data


def _render_note_attributes(outcome: SvgReadOutcome) -> dict[str, object]:
    report = outcome.report
    values: dict[str, object] = {"status": report.status}
    if report.status == "ok":
        values.update(
            {
                "renderer": report.renderer,
                "width": report.width,
                "height": report.height,
                "skipped_external": report.skipped_external,
                "text_elements": report.text_elements,
            }
        )
        if report.unsupported:
            values["unsupported"] = _unsupported_text(report)
        if report.blank:
            values["blank"] = _xml_bool(True)
    if report.line is not None:
        values["line"] = report.line
    if report.column is not None:
        values["column"] = report.column
    if report.message and report.status != "ok":
        values["message"] = report.message
    values["cached"] = _xml_bool(outcome.cached)
    return values


def _unsupported_text(report: SvgRenderReport) -> str:
    return " ".join(f"{name}:{count}" for name, count in sorted(report.unsupported.items()))


def _render_note(outcome: SvgReadOutcome, *, attached: bool) -> str:
    report = outcome.report
    if report.status == "ok":
        sentences = [SVG_RENDER_OK_NOTE]
        if attached:
            sentences.append(SVG_ATTACHED_NOTE)
        if report.text_elements:
            sentences.append(SVG_TEXT_FONTS_NOTE)
        if report.blank:
            sentences.append(SVG_BLANK_NOTE)
        if report.skipped_external:
            sentences.append(SVG_SKIPPED_NOTE)
        if report.unsupported:
            sentences.append(SVG_UNSUPPORTED_NOTE)
    else:
        failed = _SVG_RENDER_FAILED.get(report.status, _SVG_RENDER_FAILED["render_error"])
        if report.status == "parse_error" and report.line is not None:
            failed = (
                f"The SVG is not well-formed XML at line {report.line}"
                + (f", column {report.column}" if report.column is not None else "")
                + ", so no picture is attached."
            )
        sentences = [failed, SVG_TEXT_STILL_READABLE]
    return (
        _open("render_note", _render_note_attributes(outcome))
        + xml_text(" ".join(sentences))
        + _close("render_note")
    )


def _render_note_data(outcome: SvgReadOutcome) -> dict[str, Any]:
    report = outcome.report
    return {
        "status": report.status,
        "renderer": report.renderer or None,
        "width": report.width or None,
        "height": report.height or None,
        "skipped_external": report.skipped_external,
        "text_elements": report.text_elements,
        "unsupported": dict(report.unsupported),
        "blank": report.blank,
        "line": report.line,
        "column": report.column,
        "message": report.message or None,
        "cached": outcome.cached,
    }


async def _grep_file(
    args: ReadFileArgs,
    services: AgentToolServices,
    files: FileTextReaderProtocol | None = None,
) -> tuple[str, dict[str, Any]]:
    """List the chunks of one file that contain ``args.grep`` literally."""
    assert args.grep is not None
    result = await (files or services.file_service).grep_text(
        args.file_id,
        query=args.grep,
        limit=GREP_MAX_MATCHES,
    )
    rendered = [
        _open(
            "match",
            {
                "chunk": hit.chunk,
                **_offset_attributes(hit.char_start, hit.char_end),
                "count": hit.match_count,
                **page_attributes(hit.page_start, hit.page_end),
            },
        )
        + "".join(_open("term") + xml_text(term) + _close("term") for term in hit.terms)
        + _open("snippet", _snippet_attributes(hit))
        + (cdata_text(hit.snippet) if result.verbatim else xml_text(hit.snippet))
        + _close("snippet")
        + _close("match")
        for hit in result.matches
    ]
    body = (
        "".join(rendered)
        if rendered
        else ("<no_matches>No chunk of this file contains that text.</no_matches>")
    )
    hint = GREP_HINT + (" " + GREP_MORE_HINT if result.has_more else "")
    content = (
        _open(
            "file_grep",
            {
                "ref": file_ref(result.file_id, result.raw_file_path),
                "name": result.file_name,
                "total_chunks": result.total_chunks,
                "mode": FILE_READ_MODE_GREP,
                "unit": READ_UNIT,
                "total_chars": result.total_chars,
                "query": result.query,
                "terms": len(result.terms),
                "matches": len(result.matches),
                "has_more": _xml_bool(result.has_more),
                **_unindexed_attribute(result.indexed),
                **_verbatim_attribute(result.verbatim),
            },
        )
        + _grep_note(verbatim=result.verbatim)
        + body
        + _open("grep_hint")
        + xml_text(hint)
        + _close("grep_hint")
        + _close("file_grep")
    )
    data = {
        "file_id": result.file_id,
        "raw_file_path": result.raw_file_path,
        "file_name": result.file_name,
        "mode": FILE_READ_MODE_GREP,
        "unit": READ_UNIT,
        "total_chunks": result.total_chunks,
        "total_chars": result.total_chars,
        "indexed": result.indexed,
        "verbatim": result.verbatim,
        "grep": result.query,
        "terms": result.terms,
        "has_more": result.has_more,
        "viewer_url": _file_viewer_url(result.file_id),
        "matches": [
            {
                "chunk": hit.chunk,
                "offset_start": hit.char_start,
                "offset_end": hit.char_end,
                "snippet_offset_start": hit.snippet_char_start,
                "snippet_offset_end": hit.snippet_char_end,
                "match_count": hit.match_count,
                "terms": hit.terms,
                "excerpt": _excerpt(hit.snippet),
                "viewer_url": _file_viewer_url(result.file_id, hit.chunk),
                "page_start": hit.page_start,
                "page_end": hit.page_end,
            }
            for hit in result.matches
        ],
    }
    return content, data


GREP_NOTE = (
    "Each match names its chunk and where the chunk sits in the file's text "
    "(offset_start, offset_end: characters, end exclusive), and each snippet "
    "where it was cut from that same text; read around it with offset."
)


def _grep_note(*, verbatim: bool) -> str:
    notes = [GREP_NOTE, VERBATIM_NOTE] if verbatim else [GREP_NOTE]
    return _open("grep_note") + xml_text(" ".join(notes)) + _close("grep_note")


def _offset_attributes(start: int | None, end: int | None) -> dict[str, object]:
    """``offset_start``/``offset_end`` (0-based characters, end exclusive), when known."""
    if start is None or end is None:
        return {}
    return {"offset_start": start, "offset_end": end}


async def _read_timeline(
    args: ReadTimelineArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    whole_day = args.day_range == 1
    result = await services.timeline_service.get_timeline(
        year=args.year,
        month=args.month,
        day=args.day,
        day_range=args.day_range,
        include_history=args.include_superseded,
        complete=whole_day,
    )
    page_attributes_: dict[str, object] = {}
    if whole_day:
        # The whole day in time order, none sampled: a fixed page, no gate.
        page_number = getattr(args, "page", None) or 1
        pages = max(1, -(-len(result.events) // DAY_TIMELINE_PAGE_SIZE))
        first = (page_number - 1) * DAY_TIMELINE_PAGE_SIZE
        events = result.events[first : first + DAY_TIMELINE_PAGE_SIZE]
        excerpt_chars = DAY_TIMELINE_EXCERPT_CHARS
        page_attributes_ = {
            "mode": "complete",
            "page": page_number,
            "pages": pages,
            "listed": len(events),
            "first_position": first + 1 if events else None,
            "next_page": page_number + 1 if page_number < pages else None,
        }
    else:
        events = result.events[:MAX_TIMELINE_EVENTS]
        excerpt_chars = TIMELINE_EXCERPT_CHARS
        page_attributes_ = {"mode": "sparse"}
    rendered = []
    for event in events:
        event_attributes: dict[str, object] = {
            "kind": event.kind,
            "time": event.time.isoformat(),
        }
        if event.memory_id is not None:
            event_attributes["memory_id"] = event.memory_id
            if event.title:
                event_attributes["title"] = event.title
        if event.memory_summary_id is not None:
            event_attributes["summary_id"] = event.memory_summary_id
        if event.file_id is not None and event.raw_file_path is not None:
            event_attributes["ref"] = file_ref(event.file_id, event.raw_file_path)
        elif event.file_id is not None:
            event_attributes["file_id"] = event.file_id
        elif event.raw_file_path is not None:
            event_attributes["path"] = event.raw_file_path
        body = clipped_text(event.content, excerpt_chars)
        if event.kind == "summary":
            # A summary event is always marked as a compressed view; memory_count
            # comes from the timeline service via the summary row, and
            # view="compressed" stays even when it is missing so the model never
            # mistakes the text for the original.
            event_attributes["view"] = COMPRESSED_VIEW
            if event.memory_count is not None:
                event_attributes["memory_count"] = event.memory_count
                body = (
                    _compressed_view(
                        coverage_start=(
                            event.period_start.isoformat()
                            if event.period_start is not None
                            else None
                        ),
                        coverage_end=(
                            event.period_end.isoformat() if event.period_end is not None else None
                        ),
                        memory_count=event.memory_count,
                    )
                    + body
                )
            if event.period_start is not None:
                event_attributes["start"] = event.period_start.isoformat()
            if event.period_end is not None:
                event_attributes["end"] = event.period_end.isoformat()
        rendered.append(_open("event", event_attributes) + body + _close("event"))
    content = (
        _open(
            "timeline",
            {
                "start": result.range_start.isoformat(),
                "end": result.range_end.isoformat(),
                "total": result.total,
                "sampled": result.sampled,
                "truncated": result.truncated,
                **page_attributes_,
            },
        )
        + (
            "".join(rendered)
            if rendered
            else "<no_events>No memories, summaries, or file updates fall in this "
            + ("page of the day." if whole_day and result.events else "date range.")
            + "</no_events>"
        )
        + _timeline_note(
            whole_day=whole_day,
            next_page=page_attributes_.get("next_page"),
            skipped=result.total > len(events),
        )
        + _close("timeline")
    )
    data = {
        "range_start": result.range_start.isoformat(),
        "range_end": result.range_end.isoformat(),
        "day_range": result.day_range,
        "total": result.total,
        "sampled": result.sampled,
        **page_attributes_,
        "events": [
            {
                "kind": event.kind,
                "time": event.time.isoformat(),
                "memory_id": event.memory_id,
                "memory_summary_id": event.memory_summary_id,
                "summary_id": event.memory_summary_id,
                "file_id": event.file_id,
                "raw_file_path": event.raw_file_path,
                "content": _excerpt(event.content),
                "view": COMPRESSED_VIEW if event.kind == "summary" else None,
                "memory_count": event.memory_count,
                "period_start": (
                    event.period_start.isoformat() if event.period_start is not None else None
                ),
                "period_end": (
                    event.period_end.isoformat() if event.period_end is not None else None
                ),
                "viewer_url": _timeline_viewer_url(event),
            }
            for event in events
        ],
    }
    return content, data, None


def _timeline_note(*, whole_day: bool, next_page: object, skipped: bool) -> str:
    """How to read the rest of a timeline, when there is more to read."""
    if whole_day:
        if next_page is None:
            return ""
        note = TIMELINE_DAY_MORE_NOTE
    elif skipped:
        note = TIMELINE_SAMPLED_NOTE
    else:
        return ""
    return _open("timeline_note") + xml_text(note) + _close("timeline_note")


async def _read_path(
    args: ReadPathArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    result = await services.file_service.list_path(
        path=args.path,
        path_depth=args.path_depth,
        fuzzy_search=args.fuzzy_search,
    )
    directories = result.directories[:MAX_LISTED_ENTRIES]
    files = result.files[:MAX_LISTED_ENTRIES]
    content = (
        _open("path", {"value": result.path, "fuzzy_search": result.fuzzy_search})
        + "".join(
            _empty(
                "directory",
                {
                    "ref": folder_ref(item.id, item.path),
                    "name": item.name,
                    "depth": item.depth,
                },
            )
            for item in directories
        )
        + "".join(
            _empty(
                "file",
                {
                    "ref": file_ref(item.file_id, item.raw_file_path),
                    "name": item.file_name,
                    "total_chunks": item.total_chunks,
                    "size_bytes": item.size_bytes,
                },
            )
            for item in files
        )
        + _close("path")
    )
    data = {
        "path": result.path,
        "directories": [
            {"folder_id": item.id, "path": item.path, "name": item.name, "depth": item.depth}
            for item in directories
        ],
        "files": [
            {
                "file_id": item.file_id,
                "raw_file_path": item.raw_file_path,
                "file_name": item.file_name,
                "total_chunks": item.total_chunks,
                "size_bytes": item.size_bytes,
                "viewer_url": _file_viewer_url(item.file_id),
            }
            for item in files
        ],
    }
    return content, data, None


async def _read_memory(
    args: ReadMemoryArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    try:
        result = await services.memory_service.read_memory(
            args.memory_id,
            before=args.walk_before,
            after=args.walk_after,
            trace_history=args.trace_history,
        )
    except MemoryNotFoundError as exc:
        raise await memory_not_found("archive", args.memory_id, services) from exc
    read = memory_read_items(result, args)
    content = memory_items_xml(
        read, target_name="memory", neighbour_name="neighbor"
    ) + _memory_continue_note(read.target)
    data = {
        "memory_id": result.target.memory_id,
        "status": result.target.status,
        "kind": read.target.kind,
        "memory_walk": args.memory_walk,
        **memory_items_data(read),
    }
    if not args.show_user_memory:
        return content, data, None
    resource = _memory_resource(result.target)
    return content + _shown_element(resource), {**data, "resource": resource}, resource


async def _read_summary(
    args: ReadSummaryArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """One whole periodic summary, marked as a compressed view."""
    summary = await services.summary_service.get_summary(int(args.summary_id))
    data = {
        "memory_summary_id": summary.memory_summary_id,
        "view": COMPRESSED_VIEW,
        "memory_count": summary.memory_count,
        "source_memory_ids": list(summary.source_memory_ids),
        "themes": list(summary.themes),
        "period_start": summary.period_start.isoformat(),
        "period_end": summary.period_end.isoformat(),
        "excerpt": _excerpt(summary.content),
    }
    return _summary_element(summary), data, None


def _summary_element(summary: SummarySchema) -> str:
    """The whole summary text with its period, themes, and compressed-view marker."""
    coverage_start = summary.period_start.isoformat()
    coverage_end = summary.period_end.isoformat()
    return (
        _open(
            "summary",
            {
                "id": summary.memory_summary_id,
                "start": coverage_start,
                "end": coverage_end,
                "view": COMPRESSED_VIEW,
                "memory_count": summary.memory_count,
                "themes": ", ".join(summary.themes) or None,
            },
        )
        + _compressed_view(
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            memory_count=summary.memory_count,
        )
        + xml_text(summary.content)
        + _close("summary")
    )


def _memory_continue_note(target: MemoryItemRead) -> str:
    """Say how to read on when the asked-for memory was cut."""
    if not target.read.truncated:
        return ""
    return (
        _open("read_note")
        + xml_text(
            f"Memory {target.memory.memory_id} continues: read it again with "
            f"offset={target.read.next_offset} for the next part."
        )
        + _close("read_note")
    )


HISTORY_NEIGHBOR_EXCERPT_LIMIT = 2_000


def _history_element(
    message: HistoryMessage,
    *,
    focus: bool,
    relation: str | None,
    limit: int,
) -> str:
    attributes: dict[str, object] = {
        "id": message.entry_id,
        "role": message.role,
        "speaker": _speaker(message),
        "conversation_id": message.conversation_id,
        "title": message.conversation_title,
        "time": message.created_at.isoformat(),
        **_compaction_attributes(message),
    }
    if focus:
        attributes["focus"] = "true"
    if relation is not None:
        attributes["relation"] = relation
    return (
        _open("history_message", attributes)
        + clipped_text(message.content, limit)
        + _close("history_message")
    )


# Who said a past message, as the model reads it: the person, a librarian by
# name, or the archive assistant (a reply from a conversation without a
# companion).
PERSON_SPEAKER = "the person"
ARCHIVE_ASSISTANT_SPEAKER = "the archive assistant"


# A compaction summary has no speaker: a model wrote it from the messages it
# covers when that conversation was compacted.
COMPACTION_SPEAKER = "a compaction summary"
# The view of a compaction written before display summaries existed.
COMPACTION_VIEW = "compaction_summary"
COMPACTION_HINT = (
    'A history item with role="compaction" is not a verbatim message: it is a '
    "summary a model wrote when the conversation it names was compacted, with "
    "that task's goal, results, sources, and next steps. covers names the first "
    "and last entry id it summarizes. view tells which text it is: "
    'view="display_summary" is the summary as the assistant saw it in context; '
    'complete="true" means it is the whole summary, otherwise it was shortened '
    "and full_summary_ids lists the parts of the full summary. "
    'view="full_summary" is one part of that full summary: part and parts give '
    "its position, compaction_id the display summary it belongs to, and "
    "previous_part_id and next_part_id the parts around it. A display summary "
    "and a part may repeat the same lines; read the full-summary parts for "
    "everything. Open any of these ids with history_message by message_id. Use "
    "the results and the source labels a summary quotes as leads; to quote or "
    "check the original wording, open the original messages with "
    "history_message by message_id (an id in the covers range, or a "
    "[history:id] the summary cites). Cite a summary itself as [history:id] "
    "only for what it says."
)
# A compaction summary (display summary or full-summary part) read by id is
# returned whole up to this size; the display target is at most 40,000
# characters and a part at most 16,000.
HISTORY_SUMMARY_MAX_CHARS = 42_000


def _speaker(message: HistoryMessage) -> str:
    if message.role == "user":
        return PERSON_SPEAKER
    if message.is_compaction:
        return COMPACTION_SPEAKER
    return message.speaker_name or ARCHIVE_ASSISTANT_SPEAKER


def _compaction_attributes(message: HistoryMessage) -> dict[str, object]:
    """Return the labels that mark a compaction summary (nothing for a message)."""
    if not message.is_compaction:
        return {}
    values: dict[str, object] = {
        "view": message.summary_view or COMPACTION_VIEW,
        "conversation_id": message.conversation_id,
    }
    first, last = message.covers_first_entry_id, message.covers_last_entry_id
    if first is not None and last is not None:
        values["covers"] = f"{first}-{last}"
    if message.complete is not None:
        values["complete"] = message.complete
    if message.compaction_entry_id is not None:
        values["compaction_id"] = message.compaction_entry_id
    if message.part is not None and message.parts is not None:
        values["part"] = message.part
        values["parts"] = message.parts
    if message.previous_part_id is not None:
        values["previous_part_id"] = message.previous_part_id
    if message.next_part_id is not None:
        values["next_part_id"] = message.next_part_id
    if message.full_summary_part_ids and message.summary_view != "full_summary":
        values["full_summary_ids"] = " ".join(str(value) for value in message.full_summary_part_ids)
    return values


def _compaction_hint() -> str:
    return _open("compaction_hint") + xml_text(COMPACTION_HINT) + _close("compaction_hint")


def _history_label_data(message: HistoryMessage | None) -> dict[str, Any]:
    """Return the UI ``data`` labels of one history item."""
    if message is None:
        return {"role": None, "speaker": None}
    values: dict[str, Any] = {"role": message.role, "speaker": _speaker(message)}
    if message.is_compaction:
        values["covers_first_entry_id"] = message.covers_first_entry_id
        values["covers_last_entry_id"] = message.covers_last_entry_id
        values["conversation_id"] = message.conversation_id
        if message.summary_view is not None:
            values["summary_view"] = message.summary_view
            values["full_summary_part_ids"] = list(message.full_summary_part_ids)
        if message.part is not None:
            values["compaction_entry_id"] = message.compaction_entry_id
            values["part"] = message.part
            values["parts"] = message.parts
            values["previous_part_id"] = message.previous_part_id
            values["next_part_id"] = message.next_part_id
    return values


async def _history_labels(
    services: AgentToolServices,
    entry_ids: list[int],
) -> dict[int, HistoryMessage]:
    """Return ``entry_id -> message`` for labelling history windows (best effort)."""
    if not entry_ids:
        return {}
    try:
        messages = await services.history_service.read_messages(sorted(set(entry_ids)))
    except Exception:
        logger.warning("history speaker lookup failed; windows stay unlabeled")
        return {}
    return {message.entry_id: message for message in messages}


async def _recall_my_memories(
    args: RecallMyMemoriesArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Let the librarian look up her own memories and what was said before.

    ``story``: the account's agent memory pool, the life stories she wrote
    for this person included. ``said``: past assistant replies in this person's conversations by
    any librarian, each labeled with who said it; her own words come first.
    The block is her memory, never archive evidence.
    """
    own = services.companion_memories
    if own is None:
        raise AgentCompanionUnavailableError()
    query = " ".join(args.query.split())
    limit = args.limit
    stories: list[OwnMemory] = []
    said: list[HistoryMessage] = []
    if args.scope in {"story", "all"}:
        # Retired tool: her "story" is now the account's agent memory pool
        # (its own memories, the story memories, and her life stories).
        pool = services.agent_memory_pool
        if pool is not None and query:
            stories = [
                OwnMemory(id=str(item.memory.memory_id), weight=None, text=item.memory.content)
                for item in await pool.search(query, limit=limit)
            ]
    if args.scope in {"said", "all"}:
        said = await _past_replies(services, query, limit)
        cutoff = await own.said_since()
        if cutoff is not None:
            # Replies from before the cutoff may speak an earlier canon; they
            # stay in the archive's history but are no longer her memories.
            said = [message for message in said if message.created_at >= cutoff]
    my_ref = own.identity.ref
    my_name = own.identity.name
    said.sort(key=lambda message: 0 if message.speaker_ref == my_ref else 1)
    # Relationship facts are not frozen here; the per-request agent_status
    # carries them.
    block: dict[str, object] = {"scope": args.scope, "companion": my_name}
    parts = [_open("recalled_memories", block)]
    guidance = (await own.guidance()).strip()
    if guidance:
        parts.append(_open("guidance", {}) + xml_text(guidance) + _close("guidance"))
    for memory in stories:
        parts.append(
            _open(
                "librarian_memory",
                {
                    "kind": "story",
                    "id": memory.id,
                    "weight": memory.weight,
                    "owner": my_name,
                },
            )
            + xml_text(memory.text)
            + _close("librarian_memory")
        )
    said_data: list[dict[str, Any]] = []
    for message in said[:limit]:
        own_words = message.speaker_ref == my_ref
        said_by = _speaker(message)
        parts.append(
            _open(
                "past_reply",
                {
                    "id": message.entry_id,
                    "said_by": said_by,
                    "own": "true" if own_words else "false",
                    "conversation_id": message.conversation_id,
                    "time": message.created_at.isoformat(),
                },
            )
            + clipped_text(message.content, HISTORY_NEIGHBOR_EXCERPT_LIMIT)
            + _close("past_reply")
        )
        said_data.append(
            {
                "entry_id": message.entry_id,
                "said_by": said_by,
                "speaker_ref": message.speaker_ref,
                "own": own_words,
                "conversation_id": message.conversation_id,
                "excerpt": _excerpt(message.content),
            }
        )
    parts.append(_close("recalled_memories"))
    data = {
        "scope": args.scope,
        "companion": {"ref": my_ref, "name": own.identity.name},
        "lore": [
            {"id": memory.id, "weight": memory.weight, "text": memory.text, "moment": "self"}
            for memory in stories
        ],
        "said": said_data,
    }
    return "".join(parts), data, None


async def _past_replies(
    services: AgentToolServices,
    query: str,
    limit: int,
) -> list[HistoryMessage]:
    """Return past assistant replies (any librarian) relevant to ``query``."""
    if not query:
        return await services.history_service.recent_replies(limit * 2)
    try:
        result = await services.search_service.search(
            query,
            result_number=max(limit * 2, 4),
            include_history=True,
            # Only history windows are used: no file results, no shared recall.
            file_result_number=0,
        )
    except KnowledgeError:
        return []
    entry_ids = list(dict.fromkeys(item.entry_id for item in result.history_results))
    messages = await services.history_service.read_messages(entry_ids)
    order = {entry_id: index for index, entry_id in enumerate(entry_ids)}
    replies = [message for message in messages if message.role == "assistant"]
    replies.sort(key=lambda message: order.get(message.entry_id, len(order)))
    return replies


HISTORY_GREP_HINT = (
    "Cite a match as [history:id]. Before answering from it, call "
    "history_message with that id as message_id and message_range 1 or 2 to "
    "read the messages around it."
)
HISTORY_GREP_MORE_HINT = (
    "More messages match than are listed. Narrow grep with a longer phrase or "
    "fewer terms, or read the listed messages first."
)


async def _history_grep(
    args: HistoryMessageArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """List the newest past messages that contain any grep term literally."""
    assert args.grep is not None
    result = await services.history_service.grep_messages(
        args.grep,
        limit=GREP_MAX_MATCHES,
    )
    rendered = [
        _open(
            "match",
            {
                "id": hit.message.entry_id,
                "role": hit.message.role,
                "speaker": _speaker(hit.message),
                "conversation_id": hit.message.conversation_id,
                "title": hit.message.conversation_title,
                "time": hit.message.created_at.isoformat(),
                "count": hit.match_count,
                **_compaction_attributes(hit.message),
            },
        )
        + "".join(_open("term") + xml_text(term) + _close("term") for term in hit.terms)
        + _open("snippet")
        + xml_text(hit.snippet)
        + _close("snippet")
        + _close("match")
        for hit in result.matches
    ]
    body = (
        "".join(rendered)
        if rendered
        else ("<no_matches>No past conversation message contains that text.</no_matches>")
    )
    hint = HISTORY_GREP_HINT + (" " + HISTORY_GREP_MORE_HINT if result.has_more else "")
    content = (
        _open(
            "history_grep",
            {
                "query": result.query,
                "terms": len(result.terms),
                "matches": len(result.matches),
                "has_more": _xml_bool(result.has_more),
            },
        )
        + body
        + _open("grep_hint")
        + xml_text(hint)
        + _close("grep_hint")
        + (_compaction_hint() if any(hit.message.is_compaction for hit in result.matches) else "")
        + _close("history_grep")
    )
    data = {
        "grep": result.query,
        "terms": result.terms,
        "has_more": result.has_more,
        "matches": [
            {
                "message_id": hit.message.entry_id,
                "conversation_id": hit.message.conversation_id,
                "conversation_title": hit.message.conversation_title,
                **_history_label_data(hit.message),
                "time": hit.message.created_at.isoformat(),
                "match_count": hit.match_count,
                "terms": hit.terms,
                "excerpt": _excerpt(hit.snippet),
            }
            for hit in result.matches
        ],
    }
    return content, data, None


async def _history_message(
    args: HistoryMessageArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Expand one search hit into the full immutable message and neighbours."""
    assert args.message_id is not None
    result: HistoryMessageRead = await services.history_service.read_message(
        args.message_id,
        message_range=args.message_range,
    )
    target = result.target
    limit = HISTORY_SUMMARY_MAX_CHARS if target.is_compaction else HISTORY_MESSAGE_MAX_CHARS
    content = _open("history", {"focus_id": target.entry_id}) + _history_element(
        target,
        focus=True,
        relation=None,
        limit=limit,
    )
    content += "".join(
        _history_element(
            message,
            focus=False,
            relation="before",
            limit=HISTORY_NEIGHBOR_EXCERPT_LIMIT,
        )
        for message in result.before
    )
    content += "".join(
        _history_element(
            message,
            focus=False,
            relation="after",
            limit=HISTORY_NEIGHBOR_EXCERPT_LIMIT,
        )
        for message in result.after
    )
    if target.is_compaction:
        content += _compaction_hint()
    content += _close("history")
    data = {
        "message_id": target.entry_id,
        "conversation_title": target.conversation_title,
        **_history_label_data(target),
        "conversation_id": target.conversation_id,
        "speaker_ref": target.speaker_ref,
        "time": target.created_at.isoformat(),
        "content_truncated": len(target.content) > limit,
        "content": clip(target.content, limit),
        "before_ids": [message.entry_id for message in result.before],
        "after_ids": [message.entry_id for message in result.after],
        "neighbors": [
            {
                "entry_id": message.entry_id,
                "role": message.role,
                "speaker": _speaker(message),
                "time": message.created_at.isoformat(),
                "content": clip(message.content, HISTORY_NEIGHBOR_EXCERPT_LIMIT),
            }
            for message in [*result.before, *result.after]
        ],
    }
    return content, data, None


async def _save_memory(
    args: SaveMemoryArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Write the person's memory (approved) or the agent's own memory (free).

    Both subjects use the same memory service and supersession chain; the agent
    subject writes only the account's own agent memories, and a story memory
    or a life story refuses every change (``story_memory_read_only``,
    ``life_story_read_only``).
    """
    memory_service: MemoryToolServiceProtocol = services.memory_service
    if args.subject == MEMORY_SUBJECT_AGENT:
        if services.agent_memory_pool is None:
            raise AgentSelfScopeUnavailableError()
        memory_service = services.agent_memory_pool.memories
    if args.content is None or not args.content.strip():
        # Deprecation-only: no replacement row is written. The model sees one
        # element per retired memory so it can confirm the exact ids and titles.
        deprecated = await memory_service.deprecate_memories(
            args.supersedes,
            reason=args.reason,
        )
        content = "".join(
            _open(
                "deprecated",
                {
                    "id": item.memory_id,
                    "title": item.title,
                    "status": item.status,
                    "reason": item.deprecated_reason,
                },
            )
            + clipped_text(item.content, MEMORY_EXCERPT_LIMIT)
            + _close("deprecated")
            for item in deprecated
        )
        data: dict[str, Any] = {
            "mode": "deprecate",
            "subject": args.subject,
            "memory_ids": [item.memory_id for item in deprecated],
            "deprecated": [_memory_preview(item) for item in deprecated],
            "reason": args.reason,
        }
        return content, data, None

    result = await memory_service.save_memory(
        content=args.content,
        supersedes=args.supersedes,
        occurred_at=args.occurred_at,
        source="ai",
        auto_summary=False,
    )
    content = _memory_element("saved", result.memory, limit=MEMORY_CONTENT_MAX_CHARS)
    if result.deprecated:
        content += _empty(
            "deprecated_memories",
            {"ids": ",".join(str(item.memory_id) for item in result.deprecated)},
        )
    data = {
        "mode": "save",
        "subject": args.subject,
        "memory_id": result.memory.memory_id,
        "status": result.memory.status,
        "memory": _memory_preview(result.memory),
        "supersedes": [item.memory_id for item in result.deprecated],
    }
    return content, data, None


async def _text_edit(
    args: TextEditArgs,
    services: AgentToolServices,
    *,
    legacy_path: bool = False,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Edit one file by id, or create one by path, and show the new version as a card.

    The writer stores the content, queues the ordinary durable text ingestion
    job, and waits a bounded time for it; every step runs in the owner's own
    RLS-scoped sessions, so another account's files are never visible.
    ``legacy_path`` lets a resumed approval from before file ids name an
    existing file by path, as it was approved.
    """
    if services.text_edit is None:
        raise AgentTextEditUnavailableError()
    result = await services.text_edit.edit(
        args.path,
        args.old_str,
        args.new_str,
        file_id=args.file_id,
        allow_existing_path=legacy_path,
    )
    return _text_edit_result(result)


def _text_edit_result(
    result: TextEditResultSchema,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    file = result.file
    file_id = file.id if file is not None else result.file_id
    values = {
        "action": result.action,
        "status": result.status,
        "ref": file_ref(file_id, result.path) if file_id is not None else None,
        "path": result.path if file_id is None else None,
        "version": file.version if file is not None else None,
        "previous_file_id": result.previous_file_id,
        "size_bytes": result.size_bytes,
        "job_id": result.job_id,
    }
    data: dict[str, Any] = {
        key: value
        for key, value in {
            "action": result.action,
            "status": result.status,
            "path": result.path,
            "file_id": file_id,
            "version": file.version if file is not None else None,
            "previous_file_id": result.previous_file_id,
            "size_bytes": result.size_bytes,
            "job_id": result.job_id,
        }.items()
        if value is not None
    }
    if result.status != "ready" or file is None:
        content = (
            _empty("text_edit", values)
            + _open("indexing")
            + xml_text(TEXT_EDIT_INDEXING_NOTE)
            + _close("indexing")
        )
        return content, data, None
    resource = _file_resource(
        file,
        None,
        preview=result.preview,
        live_preview=True,
    )
    content = _empty("text_edit", values) + _shown_element(resource)
    if result.snippet is not None:
        content += _open("edited_lines") + clipped_text(result.snippet, TEXT_EDIT_NEAREST_LIMIT)
        content += _close("edited_lines")
        data["snippet"] = clip(result.snippet, TEXT_EDIT_NEAREST_LIMIT)
    data["viewer_url"] = resource["viewer_url"]
    data["resource"] = resource
    return content, data, resource


def _text_edit_match_error(
    name: str,
    exc: TextEditNoMatchError | TextEditAmbiguousMatchError,
    duration_ms: int,
    budget: int,
) -> ToolOutcome:
    """The ordinary error plus where old_str is (or nearly is) in the original text.

    Offsets are characters of the original file text of the version named on
    the wrapper; the text shown is cut from that original, never rewritten.
    ``chunk`` is a waypoint for one read_file call, not a stable address.
    The whole content stays within ``budget`` characters (at most
    ``TEXT_EDIT_ERROR_MAX_CHARS``): a long span shows only its beginning with
    ``omitted_chars``, spans that no longer fit are left out (``listed`` says
    how many are shown), and ``data`` carries offsets plus only the first
    listed span's text, never a copy of every span.
    """
    budget = min(budget, TEXT_EDIT_ERROR_MAX_CHARS)
    outcome = _error(name, _exception_code(exc), str(exc), duration_ms)
    location = exc.location
    wrapper: dict[str, object] = {}
    if location.file_id is not None:
        wrapper["ref"] = file_ref(location.file_id, exc.path)
    else:
        wrapper["path"] = exc.path
    wrapper["version"] = location.version
    wrapper["total_chars"] = location.total_chars
    wrapper["offsets"] = "characters of the original file text, start inclusive, end exclusive"
    data: dict[str, Any] = {
        "file_id": location.file_id,
        "version": location.version,
        "path": exc.path,
    }
    spans: tuple[TextEditSpan, ...]
    if isinstance(exc, TextEditAmbiguousMatchError):
        element, item, key, spans = "occurrences", "occurrence", "occurrences", exc.occurrences
        wrapper["total"] = exc.count
        data["total"] = exc.count
    elif exc.matches:
        element, item, key, spans = "whitespace_matches", "match", "whitespace_matches", exc.matches
        wrapper["total"] = exc.match_total
        data["total"] = exc.match_total
        if exc.match_total_capped:
            wrapper["total_capped"] = _xml_bool(True)
            data["total_capped"] = True
    elif exc.candidates:
        element, item, key, spans = "nearest", "candidate", "candidates", exc.candidates
    else:
        return outcome
    # Room for the error itself, the wrapper, and its closing tag.
    room = budget - len(outcome.content) - len(_open(element, {**wrapper, "listed": 0}))
    room -= len(_close(element))
    shown: list[TextEditSpan] = []
    parts: list[str] = []
    for span in spans:
        fitted = _fit_span(item, span, room)
        if fitted is None:
            break
        part = _occurrence_element(fitted) if item == "occurrence" else _span_element(item, fitted)
        room -= len(part)
        shown.append(fitted)
        parts.append(part)
    wrapper["listed"] = len(shown)
    located = _open(element, wrapper) + "".join(parts) + _close(element)
    data[key] = [_span_data(span, with_text=index == 0) for index, span in enumerate(shown)]
    data["listed"] = len(shown)
    return ToolOutcome(
        content=outcome.content + located,
        data={**outcome.data, **{k: v for k, v in data.items() if v is not None}},
        status=outcome.status,
        error_code=outcome.error_code,
    )


# A span is left out rather than shown with less original text than this.
_SPAN_MIN_TEXT = 80


def _fit_span(item: str, span: TextEditSpan, room: int) -> TextEditSpan | None:
    """``span`` cut to fit ``room`` characters of markup, or ``None`` when it cannot."""
    render = _occurrence_element if item == "occurrence" else partial(_span_element, item)
    if len(render(span)) <= room:
        return span
    if item == "occurrence" or span.text is None:
        return None
    # Keep the beginning of the text; the rest is omitted and counted.
    overhead = len(render(replace(span, text="", text_truncated=True, omitted_chars=0)))
    keep = room - overhead - 16  # the larger omitted_chars number
    if keep < _SPAN_MIN_TEXT:
        return None
    cut = span.text[:keep]
    clipped = replace(
        span,
        text=cut,
        text_truncated=True,
        omitted_chars=span.omitted_chars + len(span.text) - len(cut),
    )
    return clipped if len(render(clipped)) <= room else None


def _span_attributes(span: TextEditSpan) -> dict[str, object]:
    return {"start": span.start, "end": span.end, "chunk": span.chunk}


def _occurrence_element(span: TextEditSpan) -> str:
    """One exact occurrence with fixed-length original text before and after it."""
    return (
        _open("occurrence", _span_attributes(span))
        + _open("before")
        + cdata_text(span.before or "")
        + _close("before")
        + _open("after")
        + cdata_text(span.after or "")
        + _close("after")
        + _close("occurrence")
    )


def _span_element(name: str, span: TextEditSpan) -> str:
    """A span of the original with the beginning of its exact text.

    A clipped span says so (``text_truncated``) and how many characters of
    the span are not shown (``omitted_chars``); its offsets still cover it all.
    """
    text = span.text or ""
    attrs = _span_attributes(span)
    if span.text_truncated:
        attrs["text_truncated"] = _xml_bool(True)
        attrs["omitted_chars"] = span.omitted_chars
    return _open(name, attrs) + cdata_text(text) + _close(name)


def _span_data(span: TextEditSpan, *, with_text: bool) -> dict[str, Any]:
    """A span's offsets and chunk; its text only for the first listed span."""
    values: dict[str, Any] = {"start": span.start, "end": span.end, "chunk": span.chunk}
    if with_text and span.text is not None:
        values["text"] = span.text
        if span.text_truncated:
            values["omitted_chars"] = span.omitted_chars
    return {key: value for key, value in values.items() if value is not None}


def _move_refused(name: str, exc: FileMoveRefusedError, duration_ms: int) -> ToolOutcome:
    """A refused move: its stable code, and the paths it is about (collisions)."""
    outcome = _error(name, exc.code, str(exc), duration_ms)
    if not exc.paths:
        return outcome
    return ToolOutcome(
        content=outcome.content,
        data={
            **outcome.data,
            # The paths the refusal is about (busy paths, similar paths);
            # ``collisions`` keeps the name the move card reads for taken names.
            "paths": list(exc.paths),
            "collisions": list(exc.paths),
            "collision_count": exc.total,
        },
        status=outcome.status,
        error_code=outcome.error_code,
    )


# Why an unapproved move that changes who can see files was refused.
MOVE_ACCESS_APPROVAL_REQUIRED = (
    "This move changes which other accounts can see these files through a shared "
    "folder, so it always needs the person's approval in the chat. Nothing was moved."
)
# Why an unapproved library change was refused, naming the person's setting.
_APPROVAL_REQUIRED: dict[Capability, str] = {
    "write": (
        "The person's Librarian access setting 'Ask before writing files' is on, so "
        "this write needs their approval in the chat. Nothing was written."
    ),
    "move": (
        "The person's Librarian access setting 'Ask before moving files' is on, so "
        "this move needs their approval in the chat. Nothing was moved."
    ),
    "trash": (
        "The person's Librarian access setting 'Ask before setting files aside' is on, "
        "so this paper-basket change needs their approval in the chat. Nothing changed."
    ),
}


def _shown_file_excerpt(data: Mapping[str, Any]) -> str | None:
    """The text read_file just returned, clipped for the file card.

    A read gives its text; a grep gives its first match snippet.
    """
    text = data.get("content")
    if text is None:
        matches = data.get("matches")
        first = matches[0] if isinstance(matches, list) and matches else None
        text = first.get("excerpt") if isinstance(first, dict) else None
    excerpt = _excerpt(text if isinstance(text, str) else None, FILE_CARD_EXCERPT_LIMIT)
    return excerpt or None


def _file_resource(
    file: FileSchema,
    chunk: int | None,
    *,
    page: int | None = None,
    excerpt: str | None = None,
    preview: FileCardPreviewSchema | None = None,
    live_preview: bool = False,
) -> dict[str, Any]:
    """The viewer-card descriptor of one file, as present_resource returned it.

    ``excerpt`` (read_file ``show_user_file`` only) is the text that call read,
    so the card can show preview text when the file has no thumbnail.
    ``preview`` (``show_user_file`` only) is the live first lines
    (``preview_text``) or top-left cells (``preview_table``) the card paints
    instead of the drawn snapshot of a text or tabular file, and
    ``live_preview`` marks a card whose text files never fall back to it.
    ``page`` (read_file ``page``, archive-tools-v31) is the page of the
    original document the viewer opens at; ``chunk`` is then that page's
    first chunk.
    """
    resource: dict[str, Any] = {
        "resource_type": "file",
        "resource_id": file.id,
        "viewer_url": _file_viewer_url(file.id, chunk, page),
        "title": file.file_name,
        "mime_type": file.mime_type,
        "raw_file_path": file.raw_file_path,
        "chunk": chunk,
        "page": page,
        # UI-only: the card names the version it shows (text_edit writes a
        # new version per edit) and skips the inline render of a large file.
        "version": file.version,
        "size_bytes": file.size_bytes,
        # UI-only: lets the chat card reserve its box and paint the tiny
        # WebP immediately. The model-facing XML never includes it.
        "thumbnail": (
            file.thumbnail.model_dump(mode="json") if file.thumbnail is not None else None
        ),
    }
    if excerpt is not None:
        # UI-only as well: the model already has this text in the result body.
        resource["excerpt"] = excerpt
    if live_preview:
        # UI-only marker: this card comes from a backend that sends live
        # previews, so a text file without ``preview_text`` shows its type
        # tile, never the snapshot image (older cards keep the thumbnail).
        resource["live_preview"] = True
    if preview is not None:
        # UI-only: the model-facing XML never includes the card preview.
        if preview.text is not None:
            resource["preview_text"] = preview.text
            resource["preview_text_truncated"] = preview.text_truncated
        if preview.table is not None:
            resource["preview_table"] = preview.table.model_dump(mode="json")
    return resource


def _memory_resource(memory: MemorySchema) -> dict[str, Any]:
    """The viewer-card descriptor of one memory, as present_resource returned it."""
    return {
        "resource_type": "memory",
        "resource_id": memory.memory_id,
        "viewer_url": f"/viewer/memory/{memory.memory_id}",
        "title": memory.title,
        "mime_type": None,
        # UI-only: whose memory the card shows, so the preview reads it from
        # the right pool (``user``, ``agent``, or ``story``). Older cards lack
        # it and the browser falls back to the person's, then the agent's.
        "subject": "story" if memory.is_story else memory.subject,
        # UI-only: a short text preview for the transcript step. The
        # model-facing XML never includes it.
        "excerpt": _excerpt(memory.content),
    }


def _resource_attributes(resource: Mapping[str, Any]) -> dict[str, object]:
    return {
        "type": resource["resource_type"],
        "id": resource["resource_id"],
        "url": resource["viewer_url"],
        "title": resource["title"],
        "mime_type": resource["mime_type"],
    }


def _shown_element(resource: Mapping[str, Any]) -> str:
    """Tell the model the card is on screen (read_file / read_memory flags).

    A card opened at a page (archive-tools-v31) also names the page; every
    other card renders the bytes it always did.
    """
    return _empty(
        "shown_to_user",
        {**_resource_attributes(resource), "page": resource.get("page")},
    )


async def _present_resource(
    args: PresentResourceArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    if args.resource_type == "file":
        file = await services.file_service.get_file(args.resource_id)
        if file.deleted_at is not None:
            raise FileRecordNotFoundError(file.id)
        if args.chunk is not None and (args.chunk < 1 or args.chunk > file.total_chunks):
            raise InvalidChunkWindowError(
                f"chunk {args.chunk} exceeds the file's {file.total_chunks} chunks."
            )
        resource = _file_resource(file, args.chunk)
    elif args.resource_type == "memory":
        result = await services.memory_service.read_memory(
            args.resource_id,
            before=0,
            after=0,
            trace_history=False,
        )
        resource = _memory_resource(result.target)
    content = _empty("resource", _resource_attributes(resource))
    return content, {"resource": resource}, resource


async def _calculate(args: CalculateArgs) -> tuple[str, dict[str, Any], None]:
    """Evaluate one expression; the calculator touches no service or database."""
    result = evaluate_expression(args.expression)
    content = _empty(
        "calculation",
        {"expression": result.expression, "result": result.formatted},
    )
    data = {
        "expression": result.expression,
        "result": result.result,
        "formatted": result.formatted,
    }
    return content, data, None


async def _companion_action(
    args: CompanionActionArgs,
) -> tuple[str, dict[str, Any], None]:
    """Acknowledge one companion gesture; it touches no service or database.

    The browser reacts to the ``tool_start``/``tool_end`` events and reads the
    action from the result data, so the tool only echoes the validated choice.
    """
    note = args.note.strip() if args.note else None
    content = _empty(
        "companion_action",
        {"action": args.action, "status": "performed"},
    )
    data: dict[str, Any] = {"ok": True, "action": args.action, "note": note or None}
    return content, data, None


async def _render_plot(
    args: RenderPlotArgs,
    plot_limits: PlotLimits,
) -> tuple[str, dict[str, Any], None]:
    """Sanitize one figure and keep the full plot out of the provider content.

    The provider only sees a short receipt that states the chart is already
    visible. The complete figure travels in ``data.plot.figure``, which the UI
    renders and the provider never reads. ``plot_limits`` comes from the runtime
    snapshot, so the budgets can change without editing code.
    """
    sanitized = sanitize_plot_figure(
        args.figure.model_dump(exclude_none=True),
        max_points=plot_limits.max_points,
        max_bytes=plot_limits.max_bytes,
        max_nodes=plot_limits.max_nodes,
    )
    receipt_values: dict[str, object] = {
        "title": args.title,
        "traces": sanitized.trace_count,
        "points": sanitized.point_count,
    }
    if sanitized.grid_rows is not None and sanitized.grid_columns is not None:
        receipt_values["rows"] = sanitized.grid_rows
        receipt_values["cols"] = sanitized.grid_columns
    receipt_values["visible"] = "true"
    content = (
        _open("plot_rendered", receipt_values)
        + "The chart is already rendered and visible to the user. Do not call "
        "render_plot again for this request. Reply with a one- or two-sentence "
        "explanation of the chart."
    )
    if sanitized.grid_rows is not None and sanitized.grid_columns is not None:
        content += (
            f" This is a complete {sanitized.grid_rows} x "
            f"{sanitized.grid_columns} grid of {sanitized.point_count} cells; "
            "points counts every cell, not one row."
        )
    content += _close("plot_rendered")
    data = {
        "plot": {
            "version": 1,
            "format": "plotly",
            "title": args.title,
            "caption": args.caption,
            "figure": sanitized.figure,
            "stats": {
                "trace_count": sanitized.trace_count,
                "point_count": sanitized.point_count,
                "byte_size": sanitized.byte_size,
            },
        }
    }
    return content, data, None


async def _web_search(
    args: WebSearchArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Search the public web and render bounded, citable results.

    The XML shape is fixed: ``<web_search>`` containing ``<result>`` elements and
    one trailing ``<search_hint>``. provider and retrieved_at sit on the root
    element because they are the source facts for the whole batch of results, so
    the model only has to look at the root attributes when citing. ``cached`` /
    ``truncated`` are on the root as well, telling the model that this is a
    cached result or clipped text and keeping it from mistaking cached content
    for a live observation.

    Every result exposes ``content_chars`` / ``excerpt_chars`` /
    ``excerpt_truncated`` so clipping is local and visible instead of only a
    root flag. The unconditional ``<search_hint>`` names the clipping layer and
    the ``web_fetch`` recovery path, because a search result is always an
    excerpt, never the full document.
    """
    result = await services.web_research_service.search(
        args.query,
        max_results=args.max_results,
        search_depth=args.search_depth,
        include_domains=args.include_domains,
        exclude_domains=args.exclude_domains,
        objective=args.objective,
    )
    retrieved_at = result.retrieved_at.isoformat()
    refs = await _web_refs(services, [(item.url, item.title) for item in result.results])
    rendered: list[str] = []
    clipped_any = False
    for index, item in enumerate(result.results, start=1):
        excerpt = clip(item.content, WEB_RESULT_CONTENT_LIMIT)
        excerpt_truncated = len(item.content) > WEB_RESULT_CONTENT_LIMIT
        clipped_any = clipped_any or excerpt_truncated
        rendered.append(
            _open(
                "result",
                {
                    "id": _ref_or_none(refs, item.url),
                    "index": index,
                    "title": item.title,
                    "url": item.url,
                    # A provider does not always return a score; None is filtered
                    # out by _defined in _open.
                    "score": round(item.score, 4) if item.score is not None else None,
                    "content_chars": len(item.content),
                    "excerpt_chars": len(excerpt),
                    "excerpt_truncated": _xml_bool(excerpt_truncated),
                },
            )
            + xml_text(excerpt)
            + _close("result")
        )
    provider_truncated = result.truncated
    content = (
        _open(
            "web_search",
            {
                "query": args.query,
                "provider": result.provider,
                "results": len(result.results),
                "retrieved_at": retrieved_at,
                "cached": _xml_bool(result.cached),
                # If any layer clipped, provider or agent, the XML is marked truncated.
                "truncated": _xml_bool(provider_truncated or clipped_any),
            },
        )
        + "".join(rendered)
        + _search_hint(
            provider_truncated=provider_truncated,
            excerpts_clipped=clipped_any,
        )
        + _close("web_search")
    )
    data = {
        "query": args.query,
        "provider": result.provider,
        "results": [
            {
                "ref": _ref_or_none(refs, item.url),
                "title": item.title,
                "url": item.url,
                "excerpt": _excerpt(item.content),
                "score": item.score,
            }
            for item in result.results
        ],
        "retrieved_at": retrieved_at,
        "cached": result.cached,
        "truncated": result.truncated,
        "excerpt_truncated": clipped_any,
    }
    return content, data, None


async def _web_refs(
    services: AgentToolServices,
    pages: list[tuple[str, str | None]],
) -> dict[str, int]:
    """Number pages through the conversation registry, or locally outside one.

    A registry failure must never fail the web tool itself: the result is still
    useful, it just falls back to numbers local to this one result.
    """
    if services.web_sources is not None:
        try:
            return await services.web_sources.assign(pages)
        except Exception:
            logger.warning("web source numbering failed; using local numbers")
    return ephemeral_refs([url for url, _ in pages])


def _ref_or_none(refs: dict[str, int], url: str) -> str | None:
    number = refs.get(url)
    return web_ref(number) if number is not None else None


def _search_hint(*, provider_truncated: bool, excerpts_clipped: bool) -> str:
    """Render the unconditional, fixed-text ``<search_hint>`` child.

    Search results are always bounded excerpts, so the hint is present even when
    nothing was clipped. Only the attributes and one fixed sentence vary; no
    title, URL, or provider text is interpolated, which keeps the output
    deterministic and the XML body safe.
    """
    body = WEB_SEARCH_HINT
    if excerpts_clipped and provider_truncated:
        body += (
            " Both the excerpt limit and the provider's result cap clipped this "
            "reply, so call web_fetch with the source url before concluding the "
            "fact is absent."
        )
    elif excerpts_clipped:
        body += (
            " The excerpt limit clipped at least one result, so call web_fetch "
            "with the source url before concluding the fact is absent."
        )
    elif provider_truncated:
        body += (
            " The provider capped its own result set, so call web_fetch with the "
            "source url before concluding the fact is absent."
        )
    return (
        _open(
            "search_hint",
            {
                "truncated": _xml_bool(provider_truncated or excerpts_clipped),
                "excerpts_clipped": _xml_bool(excerpts_clipped),
                "provider_truncated": _xml_bool(provider_truncated),
                "excerpt_limit": WEB_RESULT_CONTENT_LIMIT,
            },
        )
        + xml_text(body)
        + _close("search_hint")
    )


async def _web_fetch(
    args: WebFetchArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Fetch one public URL and return one server-defined Markdown page.

    ``content_chars`` and ``truncated`` are both computed from the service's real
    response, and the XML attributes are only a projection of the same fact; extra
    clipping in the tool layer is recorded separately as ``tool_truncated`` by
    ``execute`` and does not override the provider semantics here. The trailing
    footer tells the model the current page number and how to continue in plain
    text, because the model always reads the tool result even when it ignores the
    system prompt.

    ``page`` is forwarded to the service only when it was sent explicitly;
    otherwise the service decides the starting point from the legacy ``offset`` or
    from the default page 1. ``max_chars`` / ``limit`` are compatibility fields
    frozen for old conversations and are not used in page mode.
    """
    result = await services.web_research_service.fetch(
        args.url,
        page=args.page if "page" in args.model_fields_set else None,
        offset=args.offset,
    )
    retrieved_at = result.retrieved_at.isoformat()
    content_chars = len(result.content)
    refs = await _web_refs(services, [(result.url, None)])
    ref = _ref_or_none(refs, result.url)
    content = (
        _open(
            "web_fetch",
            {
                "id": ref,
                "url": result.url,
                "provider": result.provider,
                "retrieved_at": retrieved_at,
                "content_chars": content_chars,
                "page": result.page,
                "total_pages": result.total_pages,
                "page_chars": result.page_chars,
                "total_chars": result.total_chars,
                "has_more": _xml_bool(result.has_more),
                # None is filtered by _defined so next_page="None" is never emitted.
                "next_page": result.next_page,
                "source_truncated": _xml_bool(result.source_truncated),
                "truncated": _xml_bool(result.truncated),
                "cached": _xml_bool(result.cached),
            },
        )
        + xml_text(result.content)
        + "\n"
        + _open("fetch_hint")
        + xml_text(_web_fetch_footer(result))
        + _close("fetch_hint")
        + _close("web_fetch")
    )
    data = {
        "ref": ref,
        "url": result.url,
        "provider": result.provider,
        "content_chars": content_chars,
        "content": clip(result.content, WEB_FETCH_PREVIEW_LIMIT),
        "page": result.page,
        "total_pages": result.total_pages,
        "page_chars": result.page_chars,
        "total_chars": result.total_chars,
        "has_more": result.has_more,
        "next_page": result.next_page,
        "source_truncated": result.source_truncated,
        "truncated": result.truncated,
        "cached": result.cached,
        "retrieved_at": retrieved_at,
    }
    return content, data, None


def _web_fetch_footer(result: WebFetchResponse) -> str:
    """Return the plain-text continuation hint for the ``<fetch_hint>`` child.

    Pages are contiguous, so ``next_page`` is always exact when ``has_more`` is
    true. All values are integers from the service, so the footer cannot smuggle
    unescaped user content into XML.
    """
    if result.page < 1 or result.page > result.total_pages:
        footer = f"Page {result.page} is past the end; this URL has {result.total_pages} pages."
    elif result.has_more:
        next_page = result.next_page or result.page + 1
        footer = (
            f"Page {result.page} of {result.total_pages}. More content: call "
            f"web_fetch again with page={next_page}."
        )
    else:
        footer = f"Page {result.page} of {result.total_pages}. End of extracted content."
        if looks_structurally_incomplete(result.content):
            footer += (
                " A heading has no body before the next heading; the extractor "
                "may have skipped that section. Do not treat it as empty without "
                "another source."
            )
    if result.source_truncated:
        footer += " The source exceeded the fetch cache cap and was truncated."
    return footer


def _compressed_view(
    *,
    coverage_start: str | None,
    coverage_end: str | None,
    memory_count: int,
) -> str:
    """Render the explicit compressed-view marker for a summary.

    Why this goes into the XML instead of only the system prompt: the model may
    ignore the prompt, but it always reads the tool result it is citing.
    ``coverage_start`` / ``coverage_end`` describe the period the summary covers,
    ``source_memory_count`` is the number of original memories, and the fixed body
    tells the model outright to use ``read_memory`` or ``read_timeline`` when exact
    wording matters. The body is deliberately in English, matching the language of
    the other tool results.
    """
    notice = (
        f"This is a compressed summary of {memory_count} original memories, "
        "not the complete original content. Use read_memory for a specific memory "
        "or read_timeline for the covered period when exact wording matters."
    )
    # Do not emit coverage_start="None" when the coverage is unknown; only a period
    # that really exists goes into the XML, so the model never treats the string
    # "None" as a valid date.
    values: dict[str, object] = {"source_memory_count": memory_count}
    if coverage_start is not None:
        values["coverage_start"] = coverage_start
    if coverage_end is not None:
        values["coverage_end"] = coverage_end
    return _open("compressed_view", values) + xml_text(notice) + _close("compressed_view")


def _excerpt(value: str | None, limit: int = PREVIEW_EXCERPT_LIMIT) -> str:
    """Return a whitespace-normalized, bounded UI excerpt."""
    if not value:
        return ""
    return clip(" ".join(value.split()), limit)


def _file_viewer_url(file_id: int, chunk: int | None = None, page: int | None = None) -> str:
    query = [
        f"{key}={value}" for key, value in (("chunk", chunk), ("page", page)) if value is not None
    ]
    url = f"/viewer/file/{file_id}"
    return url + ("?" + "&".join(query) if query else "")


def page_attributes(page_start: int | None, page_end: int | None) -> dict[str, object]:
    """The page attribute of a file result: ``page="N"``, ``pages="N-M"``, or none."""
    if page_start is None or page_end is None:
        return {}
    if page_start == page_end:
        return {"page": page_start}
    return {"pages": f"{page_start}-{page_end}"}


def _memory_viewer_url(memory_id: int) -> str:
    return f"/viewer/memory/{memory_id}"


def _memory_preview(memory: MemorySchema) -> dict[str, Any]:
    """Return the bounded memory fields used by the inspector."""
    return {
        "memory_id": memory.memory_id,
        "title": memory.title,
        "status": memory.status,
        "content": _excerpt(memory.content),
        "update_time": memory.update_time.isoformat(),
    }


def _timeline_viewer_url(event: TimelineEventSchema) -> str | None:
    if event.memory_id is not None:
        return _memory_viewer_url(event.memory_id)
    if event.file_id is not None:
        return _file_viewer_url(event.file_id)
    return None


def _memory_element(name: str, memory: MemorySchema, *, limit: int = MEMORY_EXCERPT_LIMIT) -> str:
    return (
        _open(
            name,
            {
                "id": memory.memory_id,
                "title": memory.title,
                "status": memory.status,
                "updated": memory.update_time.isoformat(),
            },
        )
        + clipped_text(memory.content, limit)
        + _close(name)
    )


def _error(name: str, code: str, detail: str, duration_ms: int) -> ToolOutcome:
    normalized = " ".join(detail.split())
    safe_detail = clip(normalized, ERROR_DETAIL_LIMIT)
    content = (
        f"<error{attributes({'code': code})}>{clipped_text(normalized, ERROR_DETAIL_LIMIT)}</error>"
    )
    return ToolOutcome(
        content=content,
        data={
            "tool": name,
            "status": "error",
            "error_code": code,
            "detail": safe_detail,
            "duration_ms": duration_ms,
        },
        status="error",
        error_code=code,
    )


# Tools whose data["truncated"] says more text follows the slice they read.
READ_TOOL_NAMES = frozenset({"read_file", "read_memory"})
# Argument errors that carry their own error code instead of
# invalid_tool_arguments (the PydanticCustomError types the argument models
# raise), so the caller can tell a conflict from a malformed value.
TOOL_ARGUMENT_ERROR_CODES = frozenset(
    {
        "offset_chunk_conflict",
        "page_offset_conflict",
        "page_chunk_conflict",
        "grep_place_conflict",
        "grep_show_char_length_conflict",
        "memory_id_type_error",
        "legacy_ref_unmapped",
    }
)
# Arguments a tool no longer takes, with what replaces them.
REMOVED_ARGUMENTS = {
    ("read_file", "chunk_range"): CHUNK_RANGE_REMOVED,
    ("read_memory", "memory_range"): MEMORY_RANGE_RENAMED,
}


def _validation_code(exc: ValidationError) -> str:
    """A rejected call's error code: a single own-coded error, else the generic one."""
    types = {str(error.get("type")) for error in exc.errors()}
    if len(types) == 1 and (code := next(iter(types))) in TOOL_ARGUMENT_ERROR_CODES:
        return code
    return "invalid_tool_arguments"


def _format_validation(exc: ValidationError, tool_name: str) -> str:
    """Explain each rejected argument in words the model can act on.

    A too-long string states its length and the limit; an unknown argument says
    it is not part of the tool's schema. A too-long calculate expression also
    says to split the work, because that is the only fix.
    """
    messages: list[str] = []
    split_hint = False
    for error in exc.errors()[:8]:
        location = ".".join(str(part) for part in error.get("loc", ()))
        error_type = error.get("type")
        context = error.get("ctx") or {}
        value = error.get("input")
        if error_type == "string_too_long" and isinstance(value, str):
            message = (
                f"is {len(value)} characters long; the maximum is "
                f"{context.get('max_length')} characters"
            )
            split_hint = split_hint or (tool_name == "calculate" and location == "expression")
        elif error_type == "extra_forbidden" and (tool_name, location) in REMOVED_ARGUMENTS:
            message = REMOVED_ARGUMENTS[(tool_name, location)]
        elif error_type == "extra_forbidden":
            message = f"is not an argument of {tool_name}; use only the arguments in its schema"
        else:
            message = str(error.get("msg", "invalid value"))
        messages.append(f"{location}: {message}" if location else message)
    detail = "; ".join(messages) or "Invalid tool arguments."
    if split_hint:
        detail += ". Split the work into several calculate calls."
    return clip(detail, ERROR_DETAIL_LIMIT)


def _exception_code(exc: Exception) -> str:
    if isinstance(exc, StoryMemoryReadOnlyError):
        return "story_memory_read_only"
    if isinstance(exc, LifeStoryReadOnlyError):
        return "life_story_read_only"
    if isinstance(exc, MemoryNotFoundInScopeError):
        return "memory_not_found"
    if isinstance(exc, AgentApprovalStaleError):
        return STALE_CODE
    if isinstance(exc, UrlDownloadError):
        # The download codes are the stable API codes (url_download_*).
        return exc.code
    if isinstance(exc, SystemFolderLockedError):
        # The same stable code as the File Library's 409.
        return "system_folder_locked"
    return re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).lower()


# save_memory's subject for the agent's own memory (no approval).
MEMORY_SUBJECT_AGENT = "agent"


def schedule_requests_grants(arguments: Mapping[str, Any] | None) -> bool:
    """Whether a manage_schedule call asks for mail and calendar permissions."""
    return (
        isinstance(arguments, Mapping)
        and arguments.get("request_mail_calendar_writes") is True
        and arguments.get("action") in {"create", "update"}
    )


def _writes_agent_memory(name: str, arguments: Mapping[str, Any] | None) -> bool:
    """Return whether a call writes the agent's own memory (no approval needed)."""
    return (
        name == "save_memory"
        and isinstance(arguments, Mapping)
        and arguments.get("subject") == MEMORY_SUBJECT_AGENT
    )


_WEB_DEFAULT_CODES = {
    "web_search": "web_provider_error",
    "web_fetch": "web_fetch_failed",
}


def _web_error_code(exc: WebResearchError, tool_name: str) -> str:
    """Map a web-research failure to one of the six stable tool error codes.

    Classification always uses ``isinstance`` because ``web_research`` already
    defines the leaf exceptions as a stable domain contract; an unknown leaf falls
    through to that tool's generic code (search -> ``web_provider_error``,
    fetch -> ``web_fetch_failed``), and the model can still use the code to decide
    whether to rewrite the query or explain the limitation.

    Why the generic codes are split per tool: the same provider failure is "the
    query failed" in a search context and "this page could not be fetched" in a
    fetch context, and the two suggest different next actions to the model.
    not-configured deliberately maps to each capability as well, so the user knows
    which slot to configure in Settings.
    """
    if isinstance(exc, WebUrlInvalidError):
        return "web_url_invalid"
    if isinstance(exc, WebSearchNotConfiguredError):
        return "web_search_not_configured"
    if isinstance(exc, WebFetchNotConfiguredError):
        return "web_fetch_not_configured"
    if isinstance(exc, WebUsageLimitExceededError):
        return "web_usage_limit_exceeded"
    return _WEB_DEFAULT_CODES.get(tool_name, "web_provider_error")


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _open(name: str, values: Mapping[str, object] | None = None) -> str:
    return f"<{name}{attributes(_defined(values))}>"


def _empty(name: str, values: Mapping[str, object] | None = None) -> str:
    return f"<{name}{attributes(_defined(values))}/>"


def _close(name: str) -> str:
    return f"</{name}>"


def _defined(values: Mapping[str, object] | None) -> dict[str, object]:
    return {key: value for key, value in (values or {}).items() if value is not None}


def _xml_bool(value: bool) -> str:
    """Render a Python bool as the lowercase XML attribute form."""
    return "true" if value else "false"
