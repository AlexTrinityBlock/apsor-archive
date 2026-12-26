"""Conversation orchestration, the Pi-shaped tool loop, and SSE turn events."""

import asyncio
import itertools
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast
from uuid import uuid4

from app.infrastructure.ai.model_catalog import (
    chars_per_token_for,
    model_supports_vision,
    spec_for,
)
from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.domain.agent_domain import (
    ERROR_FINISH_REASONS,
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_COMPACTION_REQUEST,
    KIND_FULL_SUMMARY,
    KIND_NOTICE,
    KIND_PAGE_CONTEXT,
    KIND_RESET,
    KIND_TOOL_RESULT,
    KIND_USER,
    MAX_ASSISTANT_REASONING_CHARS,
    RUN_CANCELLED,
    RUN_COMPLETED,
    RUN_FAILED,
    RUN_PURPOSE_COMPACTION,
    RUN_WAITING,
    AgentStreamEvent,
    ApprovalDraft,
    EntryDraft,
    ProviderContext,
    ToolOutcome,
    TranscriptEntry,
    full_summary_max_chars,
    full_summary_part_chars,
    transcript_from_stored_text,
)
from app.module.agent.domain.agent_status_domain import (
    REASON_NO_LIBRARIAN,
    REASON_NO_MCP_SERVER,
    REASON_NO_PROVIDER,
    REASON_NOT_ALLOWED,
    AgentStatus,
    RelationshipStatus,
    WithheldTool,
    relationship_status,
    render_agent_status,
    render_continuation_notice,
    render_invalid_arguments_notice,
    render_recovery_notice,
    render_tool_status,
    render_truncated_call_notice,
    unavailable_tool_names_attribute,
)
from app.module.agent.domain.compaction_domain import (
    build_compaction_draft,
    compactable_context_entries,
    estimate_messages_tokens,
    estimate_provider_context_tokens,
)
from app.module.agent.domain.compaction_summary_domain import (
    FALLBACK_EMPTY,
    FALLBACK_NOT_CONFIGURED,
    FALLBACK_NOTHING_TO_SUMMARIZE,
    FALLBACK_OUTPUT_LIMIT,
    FALLBACK_PROVIDER_ERROR,
    FALLBACK_QUOTA,
    FALLBACK_STOPPED,
    FALLBACK_TIMEOUT,
    FALLBACK_TOO_LONG,
    SUMMARY_SOURCE_AGENT,
    SUMMARY_SOURCE_DETERMINISTIC,
    fit_model_summary,
    missing_summary_sections,
)
from app.module.agent.domain.companion_context_domain import (
    CompanionTurnContext,
    render_contributions,
    signal_text,
)
from app.module.agent.domain.companion_persona_domain import (
    COMPANION_HANDOFF_KEY,
    COMPANION_PERSONA_HEADING,
    COMPANION_SWITCH_KEY,
    GUIDANCE_VERSION_KEY,
    SPEAKER_RULE,
    CompanionPersona,
    SpeakerAttributionFilter,
    render_handoff,
    render_refresh,
    strip_speaker_attribution,
    switch_record,
)
from app.module.agent.domain.context_count_domain import SERVED_BY_KEY, AnsweringEndpoint
from app.module.agent.domain.context_domain import (
    build_context,
    prefix_hash,
    render_tool_result,
)
from app.module.agent.domain.context_fit_domain import (
    MIN_FITTED_CHARS,
    fit_drafts,
    fit_transcript,
    sent_chars,
)
from app.module.agent.domain.librarian_access_domain import FILE_CHANGE_TOOLS
from app.module.agent.domain.plot_spec_domain import PlotLimits
from app.module.agent.domain.provider_failure_domain import (
    CODE_CONTEXT_TOO_LONG,
    CODE_OUTPUT_LIMIT,
    failure_code,
    is_transient,
    provider_error_details,
    redact,
    render_failure_record,
    render_provider_error_notice,
    retry_delay,
)
from app.module.agent.domain.run_code_domain import (
    CALL_TOOL_FUNCTION,
    RUN_CODE_NAME,
    STATE_KEY,
    CodeLimits,
    CodeRunState,
    HostAnswer,
    SandboxCall,
    SandboxOutcome,
    code_argument,
    invalid_code_argument,
    run_code_definition,
)
from app.module.agent.domain.schedule_domain import AUTO_APPROVED_BY_SCHEDULE, normalize_grants
from app.module.agent.domain.self_compaction_domain import (
    CARRIED_FROM_KEY,
    COMPACTION_RUN_KEY,
    COMPACTION_STATUS_AGENT,
    COMPACTION_STATUS_ENDED,
    COMPACTION_STATUS_FALLBACK,
    COMPACTION_STATUS_STOPPED,
    MANUAL_COMPACTION_TIMEOUT_SECONDS,
    SELF_COMPACTION_MAX_ATTEMPTS,
    SELF_COMPACTION_MAX_TOOL_STEPS,
    SELF_COMPACTION_PROMPT_VERSION,
    SELF_COMPACTION_TIMEOUT_SECONDS,
    carried_turn_drafts,
    carried_user_draft,
    compaction_note_budget,
    compaction_turn_counts,
    effective_display_chars,
    fallback_summary,
    handoff_failure,
    is_carried_copy,
    is_compaction_turn_entry,
    latest_part,
    min_new_context_tokens,
    render_compaction_request,
    render_compaction_retry,
    without_stale_compaction_turns,
)
from app.module.agent.domain.summary_parts_domain import build_model_compaction_draft
from app.module.agent.domain.system_entry_domain import build_system_data, build_system_model
from app.module.agent.domain.time_context_domain import current_time_block, resolve_timezone
from app.module.agent.domain.tool_catalog import (
    GOOGLE_APPROVAL_TOOL_NAMES,
    MCP_TOOL_NAMES,
    PROMPT_VERSION,
    SCHEDULE_TOOL_NAME,
    TOOLS_VERSION,
    display_arguments,
    latest_tool_definitions,
    tool_status_explained,
)
from app.module.agent.domain.tool_search_domain import (
    CALL_TOOL_NAME,
    GET_TOOLS_NAME,
    META_TOOL_NAMES,
    SEARCH_TOOLS_NAME,
    Unwrapped,
)
from app.module.agent.domain.user_profile_domain import UserProfile
from app.module.agent.domain.xml_domain import (
    attributes,
    clip,
    clip_markup,
    clipped_text,
    xml_text,
)
from app.module.agent.exception.domain_error import (
    AgentApprovalGrantsInvalidError,
    AgentApprovalNotFoundError,
    AgentCompactionFailedError,
    AgentConversationArchivedError,
    AgentConversationNotFoundError,
    AgentEndpointNotSelectableError,
    AgentInvalidEntryError,
    AgentNotConfiguredError,
    AgentOutputLimitError,
    AgentRunNotActiveError,
    AgentRunNotFoundError,
    AgentRunNotRetryableError,
    AgentUsageLimitExceededError,
    ModelNotAssignedError,
    ProviderInactiveError,
)
from app.module.agent.model.agent_model import (
    AgentApprovalModel,
    AgentConversationModel,
    AgentEntryModel,
    AgentRunModel,
)
from app.module.agent.protocol.agent_repository_protocol import AgentRepositoryProtocol
from app.module.agent.protocol.chat_file_protocol import ChatFilesProtocol
from app.module.agent.protocol.chat_generator_protocol import (
    CallbackStreamListener,
    ChatGeneratorProtocol,
    ChatResult,
    ChatToolCall,
    ContextTokenCounterProtocol,
    ToolCallDelta,
)
from app.module.agent.protocol.code_sandbox_protocol import CodeSandboxProtocol
from app.module.agent.protocol.companion_protocol import (
    CompanionContextContributorProtocol,
    CompanionHandoffProtocol,
    CompanionRunObserverProtocol,
    ContextContribution,
    ContextSignal,
    ContextSite,
    SpeakerOverride,
)
from app.module.agent.protocol.endpoint_choice_protocol import (
    EndpointChoice,
    EndpointChoiceProtocol,
    EndpointChoiceUpdate,
)
from app.module.agent.protocol.tool_image_protocol import ToolImageServiceProtocol
from app.module.agent.protocol.usage_quota_protocol import AgentQuotaProtocol
from app.module.agent.schema.agent_schema import (
    AgentActiveRunSchema,
    AgentApprovalSchema,
    AgentConversationCreateSchema,
    AgentConversationDetailSchema,
    AgentConversationForkSchema,
    AgentConversationPatchSchema,
    AgentConversationSchema,
    AgentConversationViewSchema,
    AgentEntryPageSchema,
    AgentEntrySchema,
    AgentMessageCreateSchema,
    AgentPageContextSchema,
    AgentRetrySchema,
    AgentRunSchema,
    AgentRunSnapshotSchema,
    AgentRunStatus,
    AgentToolCatalogSchema,
    AgentToolSchema,
    AgentTurnResultSchema,
    AgentWebSourceSchema,
    approval_list_response,
)
from app.module.agent.service.code_mode import (
    CallPlan,
    CodeModeHost,
    CodeModePort,
    CodeRun,
    NestedCall,
    finish,
    invalid_code_outcome,
    nested_answer,
    run_program,
    with_auto_approved,
)
from app.module.agent.service.context_token_meter import ContextMeasure, ContextTokenMeter
from app.module.agent.service.file_approval import DECLINED_CODE as FILE_DECLINED_CODE
from app.module.agent.service.file_approval import DECLINED_DETAIL as FILE_DECLINED_DETAIL
from app.module.agent.service.google_tools import static_approval_preview as google_static_preview
from app.module.agent.service.system_prompt_service import SystemPromptService
from app.module.agent.service.tool_registry import (
    TOOL_ARGUMENT_ERROR_CODES,
    AgentToolRegistry,
)
from app.module.agent.service.tool_search_service import ToolSearchService
from app.module.knowledge.exception.domain_error import (
    CATEGORY_AUTH_FAILED,
    CATEGORY_EMPTY_RESPONSE,
    CATEGORY_INSUFFICIENT_BALANCE,
    CATEGORY_INVALID_REQUEST,
    CATEGORY_MODEL_NOT_FOUND,
    CATEGORY_NETWORK_ERROR,
    CATEGORY_OVERLOADED,
    CATEGORY_PERMISSION_DENIED,
    CATEGORY_RATE_LIMITED,
    CATEGORY_SERVER_ERROR,
    CATEGORY_TIMEOUT,
    AiContextWindowError,
    AiNotConfiguredError,
    AiOutputLimitError,
    AiProviderError,
)
from app.shared.cpu_runner import CpuRunner, run_inline
from app.shared.phase_timer import PhaseTimer
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

# Pasted briefs and IME output may use full-width brackets around a token.
CITATION_PATTERN = re.compile(
    r"[\[［](?:(?:file|memory|summary):\d+(?:#\d+)?|history:\d+|web:w[1-9]\d{0,8})[\]］]"
)
_PAGE_CONTEXT_LINE_WS = re.compile(r"[ \t\f\v]+")
_PAGE_CONTEXT_BLANK_LINES = re.compile(r"\n{3,}")
DUPLICATE_PLOT_STOP_TEXT = (
    "The chart is already visible in the chat, so I did not render another copy. "
    "If you want a different chart, describe it in your next message."
)
# A transient upstream failure (transport error, 5xx, timeout, empty reply) is
# retried automatically, also after output began to stream: the partial step
# was never stored, and a ``step_retry`` event tells the client to discard it.
# Only a transient category (rate limit, overload, server error, timeout,
# network) is retried: up to three retries, one second apart (or the provider's
# Retry-After, up to a few seconds), then the honest failure.
_PROVIDER_MAX_RETRIES = 3
# Two rejected tool calls in a row get an actionable retry notice; a third one
# switches the next provider call to text-only so the run cannot burn its whole
# step budget on the same invalid arguments. Any other tool outcome resets the
# streak.
_INVALID_ARGUMENT_ERROR_CODES = frozenset({"invalid_tool_arguments"})
# Errors after which tool search mode appends the built-in tool's schema.
_SCHEMA_HINT_ERROR_CODES = frozenset({"invalid_tool_arguments", *TOOL_ARGUMENT_ERROR_CODES})
_INVALID_ARGUMENTS_NOTICE_THRESHOLD = 2
_INVALID_ARGUMENTS_TEXT_ONLY_THRESHOLD = 3
# ``context_used`` renders its own estimate, so the trailing status block needs
# a bounded fixed-point pass. The digits settle after at most one change.
_AGENT_STATUS_ESTIMATE_ATTEMPTS = 3


class AgentModelPlanProtocol(Protocol):
    """One primary endpoint plus its optional single escalation target."""

    def next_model(self, current_model: str) -> str | None: ...

    def generator_for(self, model: str) -> ChatGeneratorProtocol: ...


@dataclass(frozen=True)
class AgentTurnState:
    """The durable state needed to run one assistant turn."""

    conversation: AgentConversationSchema
    run: AgentRunSchema
    user_entry: AgentEntrySchema
    cutoff_entry_id: int
    page_context_entry_id: int | None = None


@dataclass(frozen=True)
class AgentApprovalTurn:
    """A resolved approval plus the loop snapshot used to resume its run."""

    turn: AgentTurnState
    approval: AgentApprovalSchema
    call: ChatToolCall
    outcome: ToolOutcome
    tool_entry: AgentEntrySchema
    remaining: list[AgentApprovalSchema]
    resume_state: dict[str, Any]
    # A run_code call the approval belonged to: every step the resolution
    # stored (the approved nested call first, then the program's later
    # calls, then its own result when it ended), each with its parent id.
    steps: tuple["_ResolvedStep", ...] = ()


@dataclass(frozen=True)
class _ResolvedStep:
    """One stored tool result of an approval's resolution."""

    call: ChatToolCall
    outcome: ToolOutcome
    entry: AgentEntrySchema
    parent_call_id: str | None


@dataclass
class _CompletionOutcome:
    """Mutable holder for an async-generator completion.

    ``text`` keeps every delta already sent to the client so a provider timeout
    can persist the visible prefix instead of losing it behind an empty error
    entry.
    """

    result: ChatResult | None = None
    error: Exception | None = None
    text: str = ""
    # Provider-reported reasoning streamed before the visible answer. It is
    # transport/UI telemetry and never part of the provider messages.
    reasoning: str = ""
    # Wall-clock milliseconds spent streaming reasoning, summed over every
    # reasoning span. ``reasoning_since`` is the monotonic start of the open
    # span; text, a result, or an error closes it.
    reasoning_ms: int = 0
    reasoning_since: float | None = None
    # Provider attempts made for this step (automatic retries included).
    attempts: int = 1

    def open_reasoning(self) -> None:
        if self.reasoning_since is None:
            self.reasoning_since = time.monotonic()

    def close_reasoning(self) -> None:
        if self.reasoning_since is not None:
            elapsed = time.monotonic() - self.reasoning_since
            self.reasoning_ms += max(0, int(elapsed * 1000))
            self.reasoning_since = None


class AgentService:
    """Own conversation CRUD and the durable multi-step turn loop.

    The composition root builds exactly one instance per authenticated request.
    Its owner-scoped repository and tool service scope capture the acting
    ``user_id``/role, so the SSE turn loop keeps using that account for every
    later short transaction even after the request session is gone. A service
    instance must never be reused for another account.

    Provider and model selection come from the existing database-backed AI
    runtime settings (``/api/v1/settings/ai``). Run-loop limits come from the
    immutable ``AgentRuntimeConfig`` snapshot passed by the dependency. A new
    request loads a fresh snapshot, while an already running SSE stream keeps the
    snapshot it started with.
    """

    # Class defaults keep a bare test instance (built with ``__new__``) usable.
    code_sandbox: CodeSandboxProtocol | None = None
    code_limits: CodeLimits = CodeLimits()

    def __init__(
        self,
        *,
        repository: AgentRepositoryProtocol,
        chat_generator: ChatGeneratorProtocol,
        tool_registry: AgentToolRegistry,
        default_provider: str,
        default_model: str,
        endpoint_choice: EndpointChoiceProtocol | None = None,
        config: AgentRuntimeConfig,
        system_prompt_service: SystemPromptService,
        chat_files: ChatFilesProtocol,
        tool_search: ToolSearchService,
        server_timezone: str = "Asia/Taipei",
        active_provider: str = "",
        web_search_provider: str = "none",
        web_fetch_provider: str = "none",
        quota: AgentQuotaProtocol | None = None,
        model_plan: AgentModelPlanProtocol | None = None,
        model_status: str = "assigned",
        companion_runs: CompanionRunObserverProtocol | None = None,
        companion_context: CompanionContextContributorProtocol | None = None,
        companion_handoff: CompanionHandoffProtocol | None = None,
        tool_images: ToolImageServiceProtocol | None = None,
        vision_override: bool | None = None,
        compaction_timeout_seconds: float = SELF_COMPACTION_TIMEOUT_SECONDS,
        endpoint_label: str = "",
        endpoint_name: str = "",
        cpu_runner: CpuRunner = run_inline,
        code_sandbox: CodeSandboxProtocol | None = None,
        code_limits: CodeLimits | None = None,
    ) -> None:
        self.repository = repository
        # The provider gets only run_code; the program reaches every other
        # tool through search_tools, get_tools, and call_tool, which use this.
        self.tool_search = tool_search
        # The process's Monty pool and the per-run limits of run_code.
        self.code_sandbox = code_sandbox
        self.code_limits = code_limits or CodeLimits()
        # The run_code calls of the current step, by call id, once run.
        self._code_runs: dict[str, CodeRun] = {}
        # The offered built-in definitions tool search ranks this request.
        self._searchable_definitions: tuple[dict[str, Any], ...] = ()
        # The process's bounded CPU pool (``state.cpu_runner``): the stored
        # transcript's JSON is decoded there, off the event loop.
        self.cpu_runner = cpu_runner
        # The assigned endpoint's display label, named in failure details.
        self.endpoint_label = endpoint_label
        # The primary endpoint row's chain entry name (slot, role, row id,
        # provider), recorded with each reply as ``served_by``.
        self.endpoint_name = endpoint_name
        # The whole compaction turn (both attempts) must finish by then; the
        # deadline is checked between its steps.
        self.compaction_timeout_seconds = compaction_timeout_seconds
        # Re-materializes the images earlier image read_file results showed. The
        # endpoint row's explicit image-input setting (None = automatic) is
        # combined with the current model at every step, so an escalated model
        # is judged on its own.
        self.tool_images = tool_images
        self.vision_override = vision_override
        self.chat_generator = chat_generator
        # Measures the active context (provider baseline plus an officially
        # counted delta) for the compaction trigger and the status block.
        self._token_meter = ContextTokenMeter()
        # Where the current step's context assembly spends its time; logged
        # once per provider call ("agent step phases") and started afresh.
        self._step_timer = PhaseTimer()
        # The transcript this step already loaded: the compaction check, the
        # context, and the status measure all read the same entries.
        self._transcript_memo: tuple[tuple[int, int, str | None], list[TranscriptEntry]] | None = (
            None
        )
        self.tool_registry = tool_registry
        self.default_provider = default_provider
        self.default_model = default_model
        self.endpoint_choice = endpoint_choice
        self.config = config
        self.system_prompt_service = system_prompt_service
        self.chat_files = chat_files
        self.server_timezone = server_timezone
        self.companion_runs = companion_runs
        self.companion_context = companion_context
        self.companion_handoff = companion_handoff
        # Whether the run this instance drives speaks as a companion (resolved at
        # run start from the latest handoff, else the frozen system entry).
        self._companion_active: bool | None = None
        # The current librarian's relationship with the person, recomputed at
        # the start of every run for the per-request <agent_status> block.
        self._relationship: RelationshipStatus | None = None
        # Per-run companion state for the run this service instance drives;
        # every tool result of the run shares it.
        self._companion_turn: CompanionTurnContext | None = None
        # The run whose tool calls ``_plan_call`` decides (a schedule's
        # Google opt-in is read from this run's row).
        self._plan_run_id: int | None = None
        # The compaction turn now running, whose entries the context keeps;
        # the entries of every other compaction turn are never replayed.
        self._compaction_run_key: str | None = None
        # Provider availability is resolved by the composition root from the
        # account assignment. They are safe names only; keys and base URLs never
        # reach the agent service.
        self.active_provider = active_provider or default_provider or "none"
        self.web_search_provider = _web_provider_name(web_search_provider)
        self.web_fetch_provider = _web_provider_name(web_fetch_provider)
        # The composition root passes the captured account's allowance. It is
        # optional so isolated tests that exercise conversation mechanics keep
        # working with no quota policy.
        self.quota = quota
        # Web tools this account cannot use and why, resolved once at run start
        # (see ``_unavailable_tool_reasons``). The web-research service still
        # enforces the account toggles on every call, so a mid-run change is
        # caught there.
        self._unavailable_tools: dict[int, dict[str, str]] = {}
        # The catalog tools withheld from the current request (sorted, with a
        # reason each), their names for the legacy status attribute, and the
        # frozen catalog's tool names before withholding.
        self._withheld: tuple[WithheldTool, ...] = ()
        self._withheld_tools: tuple[str, ...] = ()
        self._catalog_tool_names: frozenset[str] = frozenset()
        # Provider calls use the current model, not the conversation's
        # creation-time metadata. Escalation is capped at one swap per run and
        # every generator in the plan comes from the same primary endpoint row.
        self._current_model = default_model
        self._model_plan = model_plan
        self._model_status = model_status
        self._escalations = 0

    async def _complete_run(
        self,
        *,
        conversation_id: int,
        run_id: int,
        last_entry_id: int | None,
    ) -> None:
        """Settle a completed run, then count it toward the companion bond.

        The bond is best-effort: a failure there is logged and never turns a
        finished answer into a failed run.
        """
        await self.repository.complete_run(
            conversation_id=conversation_id,
            run_id=run_id,
            last_entry_id=last_entry_id,
            now=utcnow(),
        )
        if self.companion_runs is None:
            return
        try:
            await self.companion_runs.run_completed(conversation_id)
        except Exception:
            logger.warning(
                "companion bond update failed conversation_id=%s run_id=%s",
                conversation_id,
                run_id,
                exc_info=True,
            )

    async def _message_contributions(
        self,
        conversation_id: int,
        *,
        content: str,
        page_context: AgentPageContextSchema | None,
        attachment_names: Sequence[str],
        speaker: SpeakerOverride | None = None,
    ) -> list[ContextContribution]:
        """Offer the companion's memories for a new message; best-effort.

        One signal per input site (the user's own words, the page they are
        viewing, the names of attached images), sharing one offered set, so the
        per-run cap and the no-repeat rule hold across all of them.
        """
        if self.companion_context is None:
            return []
        if speaker is not None and speaker.ref is None:
            # Handed to the plain archive assistant: no librarian's memories.
            return []
        page_text = None
        if page_context is not None:
            page_text = signal_text(page_context.title, page_context.text)
        signals: list[tuple[ContextSite, str, str | None]] = [
            ("user_message", signal_text(content), content or None),
            ("page_context", page_text or "", None),
            ("attachment", signal_text(*attachment_names), None),
        ]
        offered: list[ContextContribution] = []
        for site, text, query in signals:
            if not text:
                continue
            signal = ContextSignal(
                site=site,
                conversation_id=conversation_id,
                text=text,
                offered_this_run=frozenset(item.id for item in offered),
                query=query,
                speaker=speaker,
            )
            try:
                offered.extend(await self.companion_context.contribute(signal))
            except Exception:
                logger.warning(
                    "companion context failed conversation_id=%s site=%s",
                    conversation_id,
                    site,
                    exc_info=True,
                )
        return offered

    async def _relationship_status(self, turn: AgentTurnState) -> RelationshipStatus | None:
        """Return the current librarian's relationship facts for this run; best-effort.

        Days are counted between local dates in the person's timezone (the
        browser zone or offset stored on the user entry, else the server zone).
        """
        lookup = getattr(self.companion_handoff, "relationship", None)
        if lookup is None:
            return None
        try:
            facts = await lookup(turn.conversation.id)
        except Exception:
            logger.warning(
                "companion relationship lookup failed conversation_id=%s",
                turn.conversation.id,
                exc_info=True,
            )
            return None
        if facts is None:
            return None
        data = turn.user_entry.data if isinstance(turn.user_entry.data, dict) else {}
        raw_zone = data.get("client_timezone")
        raw_offset = data.get("client_utc_offset_minutes")
        zone = resolve_timezone(
            raw_zone if isinstance(raw_zone, str) else None,
            raw_offset if isinstance(raw_offset, int) else None,
            self.server_timezone,
        )
        return relationship_status(
            of=facts.companion_name,
            first_met_at=facts.first_met_at,
            conversation_count=facts.conversations,
            now=utcnow(),
            tz=zone,
        )

    async def _current_companion_active(self, conversation_id: int) -> bool | None:
        """Return whether the conversation speaks as a companion now; ``None`` if unknown."""
        if self.companion_handoff is None:
            return None
        try:
            return await self.companion_handoff.current(conversation_id) is not None
        except Exception:
            logger.warning(
                "companion lookup failed conversation_id=%s",
                conversation_id,
                exc_info=True,
            )
            return None

    async def _companion_handoff(
        self,
        conversation_id: int,
    ) -> tuple[dict[str, str | None] | None, str] | None:
        """Return ``(switch_record | None, handoff_text)`` to attach to this message.

        A switch: the account chose another companion (or disabled it) since the
        conversation started; the record makes later turns and the speaker stamp
        follow the new companion. A refresh (no record): the speaker is unchanged
        but the conversation's guidance predates ``PROMPT_VERSION``, so the current
        persona and rules ride on this message once. The frozen system entry never
        changes. Best-effort.
        """
        if self.companion_handoff is None:
            return None
        try:
            current = await self.companion_handoff.current(conversation_id)
            locale = current.get("locale") if current is not None else None
            active = await self.companion_handoff.active(locale)
            current_ref = current.get("ref") if current is not None else None
            active_ref = active.ref if active is not None else None
            if current_ref != active_ref:
                previous = current.get("name") if current is not None else None
                return switch_record(active), render_handoff(active, previous)
            if active is None:
                return None
            version = await self.companion_handoff.guidance_version(conversation_id)
        except Exception:
            logger.warning(
                "companion handoff lookup failed conversation_id=%s",
                conversation_id,
                exc_info=True,
            )
            return None
        if version is None or version == PROMPT_VERSION:
            return None
        return None, render_refresh(active)

    async def _ensure_chat_allowed(self) -> None:
        if self.quota is not None and not await self.quota.chat_allowed():
            raise AgentUsageLimitExceededError()

    async def create_conversation(
        self,
        payload: AgentConversationCreateSchema,
        *,
        user_profile: UserProfile | None = None,
        companion: CompanionPersona | None = None,
    ) -> AgentConversationSchema:
        provider = payload.provider or self.default_provider
        if provider not in {"deepseek", "openai-compatible", "anthropic", "openai", "gemini"}:
            provider = "deepseek"
        model = payload.model or self.default_model or "deepseek-flash"
        chosen = (
            self._choose_endpoint(payload.chat_endpoint_id)
            if payload.chat_endpoint_id is not None
            else None
        )
        if chosen is not None:
            provider, model = chosen.provider, chosen.model
        now = utcnow()
        sections = await self.system_prompt_service.get_active_sections()
        system_data = build_system_data(
            provider=provider,
            model=model,
            sections=sections,
            user_profile=user_profile,
            companion=companion,
        )
        system_model = build_system_model(system_data)
        conversation, _entry = await self.repository.create_conversation(
            title=payload.title or "New conversation",
            provider=provider,
            model=model,
            provider_session_id=uuid4(),
            system_model=system_model,
            system_data=system_data,
            now=now,
            chat_endpoint_id=chosen.endpoint_id if chosen is not None else None,
        )
        return _conversation_schema(conversation)

    def _choose_endpoint(self, endpoint_id: int) -> EndpointChoice:
        """The chosen endpoint, if the account may choose it and it is usable."""
        if self.endpoint_choice is None:
            raise AgentEndpointNotSelectableError(endpoint_id)
        return self.endpoint_choice.choose(endpoint_id)

    async def fork_conversation(
        self,
        conversation_id: int,
        payload: AgentConversationForkSchema,
    ) -> AgentConversationSchema:
        """Copy a transcript through an inclusive entry cutoff.

        The new conversation is active, gets a fresh provider session id, and
        owns independent entry rows. Runs and approval state are not copied;
        the next user message starts a new run against the copied context.
        """
        source = await self.repository.get_conversation(conversation_id)
        if source is None:
            raise AgentConversationNotFoundError(conversation_id)
        title = (payload.title or "").strip() or f"Fork of {source.title}"
        title = title[:200]
        forked = await self.repository.fork_conversation(
            source_id=conversation_id,
            at_entry_id=payload.at_entry_id,
            title=title,
            provider_session_id=uuid4(),
            now=utcnow(),
        )
        return _conversation_schema(forked)

    async def list_conversations(
        self,
        *,
        status: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[AgentConversationSchema], int]:
        conversations = await self.repository.list_conversations(
            status=status,
            limit=limit,
            offset=offset,
        )
        total = await self.repository.count_conversations(status=status)
        return [_conversation_schema(item) for item in conversations], total

    async def get_conversation(
        self,
        conversation_id: int,
        *,
        limit: int,
    ) -> AgentConversationDetailSchema:
        """Return the conversation and its newest entry page, read in one transaction."""
        async with self.repository.read_scope():
            return await self._conversation_detail(conversation_id, limit=limit)

    async def _conversation_detail(
        self,
        conversation_id: int,
        *,
        limit: int,
    ) -> AgentConversationDetailSchema:
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        entries, has_previous = await self.repository.list_latest_entries(
            conversation_id,
            limit=limit,
        )
        total = await self.repository.count_entries(conversation_id)
        page = _entry_page(
            conversation_id,
            entries,
            total,
            has_previous=has_previous,
        )
        base = _conversation_schema(conversation)
        last_page_context_key = await self.repository.last_page_context_key(conversation_id)
        return AgentConversationDetailSchema(
            **base.model_dump(),
            entries=page.entries,
            entries_total=page.total_results,
            entries_next_after_id=page.next_after_id,
            entries_has_more=page.has_more,
            entries_previous_before_id=page.previous_before_id,
            entries_has_previous=page.has_previous,
            last_page_context_key=last_page_context_key,
            compaction_run_statuses=await self._compaction_run_statuses(page.entries),
            active_run=await self._active_run_schema(conversation_id),
        )

    async def conversation_view(
        self,
        conversation_id: int,
        *,
        limit: int,
    ) -> AgentConversationViewSchema:
        """Compose what the chat page reads to open a conversation.

        The same service reads the individual endpoints use, run inside one
        owner-scoped read transaction instead of one transaction per read.
        """
        async with self.repository.read_scope():
            conversation = await self.get_conversation(conversation_id, limit=limit)
            pending = await self.list_approvals(conversation_id, status="pending")
            expired = await self.list_approvals(conversation_id, status="expired")
            web_sources = await self.list_web_sources(conversation_id)
        return AgentConversationViewSchema(
            conversation=conversation,
            active_run=AgentActiveRunSchema(run=conversation.active_run),
            pending_approvals=approval_list_response(pending),
            expired_approvals=approval_list_response(expired),
            web_sources=web_sources,
        )

    async def _active_run_schema(self, conversation_id: int) -> AgentRunSchema | None:
        run = await self.repository.get_active_run(conversation_id)
        return _run_schema(run) if run is not None else None

    async def active_run(self, conversation_id: int) -> AgentActiveRunSchema:
        """The conversation's running or waiting run (request-bound or headless)."""
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        return AgentActiveRunSchema(run=await self._active_run_schema(conversation_id))

    async def _owned_run(self, conversation_id: int, run_id: int) -> AgentRunSchema:
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        run = await self.repository.get_run(run_id)
        if run is None or run.conversation_id != conversation_id:
            raise AgentRunNotFoundError(run_id)
        return _run_schema(run)

    async def run_status(self, conversation_id: int, run_id: int) -> AgentRunSchema:
        """One of this conversation's runs; 404 for another conversation's."""
        return await self._owned_run(conversation_id, run_id)

    async def run_snapshot(
        self,
        conversation_id: int,
        run_id: int,
        *,
        live: bool,
    ) -> AgentRunSnapshotSchema:
        """What a client attaching to a run needs before live events.

        The run, its opening entry (the message or wake-up notification it
        answers), every entry it wrote so far, and its pending approvals.
        """
        run = await self._owned_run(conversation_id, run_id)
        rows = await self.repository.list_run_entries(run_id)
        entries = [_entry_schema(row) for row in rows]
        if not any(entry.id == run.user_entry_id for entry in entries):
            opening = await self.repository.get_entry(run.user_entry_id)
            if opening is not None:
                entries.insert(0, _entry_schema(opening))
        entries.sort(key=lambda entry: entry.id)
        pending = await self.repository.list_pending_approvals(run_id)
        return AgentRunSnapshotSchema(
            run=run,
            entries=entries,
            pending_approvals=[_approval_schema(item) for item in pending],
            live=live,
        )

    async def cancel_run(self, conversation_id: int, run_id: int) -> AgentRunSchema:
        """Ask a run to stop (headless or request-bound); idempotent."""
        await self._owned_run(conversation_id, run_id)
        run = await self.repository.request_cancel(conversation_id, run_id, now=utcnow())
        logger.info(
            "agent run cancel requested run_id=%s conversation_id=%s status=%s headless=%s",
            run_id,
            conversation_id,
            run.status,
            run.headless,
        )
        return _run_schema(run)

    async def mark_seen(self, conversation_id: int) -> AgentConversationSchema:
        """Record that the person has seen the conversation."""
        return _conversation_schema(await self.repository.mark_seen(conversation_id, now=utcnow()))

    async def begin_headless(self, conversation_id: int, run_id: int) -> AgentTurnState:
        """Load a headless run the worker claimed, as a turn to stream.

        The run and its opening entry already exist (the wake-up dispatcher
        wrote both in one transaction). Configuration errors raise exactly as
        they do before a message turn's SSE response starts.
        """
        self._ensure_configured()
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        run = await self.repository.get_run(run_id)
        if run is None or run.conversation_id != conversation_id:
            raise AgentRunNotFoundError(run_id)
        user_entry = await self.repository.get_entry(run.user_entry_id)
        if user_entry is None:
            raise AgentRunNotFoundError(run_id)
        await self._ensure_chat_allowed()
        return AgentTurnState(
            conversation=_conversation_schema(conversation),
            run=_run_schema(run),
            user_entry=_entry_schema(user_entry),
            cutoff_entry_id=run.last_entry_id or user_entry.id,
            page_context_entry_id=None,
        )

    async def fail_headless(
        self,
        conversation_id: int,
        run_id: int,
        *,
        code: str,
        detail: str,
    ) -> None:
        """Settle a headless run that could not start (configuration, quota)."""
        await self.repository.fail_run(
            conversation_id=conversation_id,
            run_id=run_id,
            error_code=code,
            error_detail=detail,
            last_entry_id=None,
            now=utcnow(),
        )

    async def _compaction_run_statuses(
        self,
        entries: Sequence[AgentEntrySchema],
    ) -> dict[int, AgentRunStatus]:
        """Return the status of each run that wrote a compaction-turn entry."""
        run_ids = sorted(
            {
                entry.by_run_id
                for entry in entries
                if entry.by_run_id is not None and _in_compaction_turn(entry)
            }
        )
        if not run_ids:
            return {}
        statuses = await self.repository.run_statuses(run_ids)
        return {run_id: cast(AgentRunStatus, status) for run_id, status in statuses.items()}

    async def list_web_sources(self, conversation_id: int) -> list[AgentWebSourceSchema]:
        """Return the short ids of every web page the conversation has seen."""
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        return [
            AgentWebSourceSchema(ref=source.ref, url=source.url, title=source.title)
            for source in await self.repository.list_web_sources(conversation_id)
        ]

    async def list_entries(
        self,
        conversation_id: int,
        *,
        after_id: int | None,
        before_id: int | None,
        limit: int,
    ) -> AgentEntryPageSchema:
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        if after_id is not None and before_id is not None:
            raise AgentInvalidEntryError("Use after_id or before_id, not both.")
        total = await self.repository.count_entries(conversation_id)
        if before_id is not None:
            entries, has_previous = await self.repository.list_entries_before(
                conversation_id,
                before_id=before_id,
                limit=limit,
            )
            page = _entry_page(
                conversation_id,
                entries,
                total,
                has_previous=has_previous,
            )
        else:
            entries, has_more = await self.repository.list_entries(
                conversation_id,
                after_id=after_id,
                limit=limit,
            )
            page = _entry_page(conversation_id, entries, total, has_more=has_more)
        return page.model_copy(
            update={"compaction_run_statuses": await self._compaction_run_statuses(page.entries)}
        )

    async def update_conversation(
        self,
        conversation_id: int,
        payload: AgentConversationPatchSchema,
    ) -> AgentConversationSchema:
        endpoint: EndpointChoiceUpdate | None = None
        if "chat_endpoint_id" in payload.model_fields_set:
            if payload.chat_endpoint_id is None:
                endpoint = EndpointChoiceUpdate(endpoint_id=None)
            else:
                chosen = self._choose_endpoint(payload.chat_endpoint_id)
                endpoint = EndpointChoiceUpdate(
                    endpoint_id=chosen.endpoint_id,
                    provider=chosen.provider,
                    model=chosen.model,
                )
        conversation = await self.repository.update_conversation(
            conversation_id,
            title=payload.title,
            status=payload.status,
            now=utcnow(),
            endpoint=endpoint,
        )
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        return _conversation_schema(conversation)

    async def delete_conversation(self, conversation_id: int) -> None:
        deleted = await self.repository.soft_delete_conversation(
            conversation_id,
            now=utcnow(),
        )
        if not deleted:
            raise AgentConversationNotFoundError(conversation_id)

    def tools_catalog(self) -> AgentToolCatalogSchema:
        return AgentToolCatalogSchema(
            prompt_version=PROMPT_VERSION,
            tools_version=TOOLS_VERSION,
            tools=[AgentToolSchema(**item) for item in self.tool_registry.catalog()],
        )

    async def begin_message(
        self,
        conversation_id: int,
        payload: AgentMessageCreateSchema,
    ) -> AgentTurnState:
        """Persist the user entry and running run before any provider call."""
        self._ensure_configured()
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        if conversation.status != "active":
            raise AgentConversationArchivedError(conversation_id)
        content = payload.content.strip()
        attachments = await self.chat_files.prepare(
            tuple(payload.file_ids),
            vision_enabled=self._vision_enabled(),
        )
        if not content and not attachments:
            raise AgentInvalidEntryError("A message needs text or at least one file.")
        await self._ensure_chat_allowed()
        now = utcnow()
        time_context = current_time_block(
            now=now,
            client_timezone=payload.client_timezone,
            client_utc_offset_minutes=payload.client_utc_offset_minutes,
            server_timezone=self.server_timezone,
        )
        data: dict[str, Any] = {
            "request_id": payload.request_id,
            "client_timezone": payload.client_timezone,
            "client_utc_offset_minutes": payload.client_utc_offset_minutes,
            "time_context": time_context,
        }
        if attachments:
            data["attachments"] = [attachment.to_entry_data() for attachment in attachments]
        handoff = await self._companion_handoff(conversation_id)
        speaker: SpeakerOverride | None = None
        if handoff is not None:
            record, text = handoff
            if record is not None:
                data[COMPANION_SWITCH_KEY] = record
                # The switch is saved with this entry, so the conversation still
                # names the previous speaker; this message's memories must come
                # from the new one.
                speaker = SpeakerOverride(
                    ref=record.get("ref"),
                    name=record.get("name"),
                    locale=record.get("locale"),
                )
            data[COMPANION_HANDOFF_KEY] = text
            data[GUIDANCE_VERSION_KEY] = PROMPT_VERSION
        contributions = await self._message_contributions(
            conversation_id,
            content=content,
            page_context=payload.page_context,
            attachment_names=[attachment.file_name for attachment in attachments],
            speaker=speaker,
        )
        if contributions:
            data["companion_context"] = render_contributions(contributions)
            data["companion_context_ids"] = [item.id for item in contributions]
        # A context near its limit is compacted by the agent itself at the
        # start of the run (``_self_compaction``), after this message is saved.
        page_context_draft, page_context_key = _page_context_draft(
            payload.page_context,
            max_chars=self.config.max_page_context_chars,
        )
        (
            conversation_model,
            user_entry,
            run,
            page_context_entry,
            _compaction_entry,
        ) = await self.repository.append_user_and_run(
            conversation_id=conversation_id,
            draft=EntryDraft(
                kind=KIND_USER,
                messages=[{"role": "user", "content": content}],
                data=data,
            ),
            compaction_draft=None,
            page_context_draft=page_context_draft,
            page_context_key=page_context_key,
            request_id=payload.request_id,
            now=now,
        )
        return AgentTurnState(
            conversation=_conversation_schema(conversation_model),
            run=_run_schema(run),
            user_entry=_entry_schema(user_entry),
            cutoff_entry_id=user_entry.id,
            page_context_entry_id=(
                page_context_entry.id if page_context_entry is not None else None
            ),
        )

    async def begin_retry(
        self,
        conversation_id: int,
        payload: AgentRetrySchema,
    ) -> AgentTurnState:
        """Create a new run for the latest failed or cancelled user entry."""
        self._ensure_configured()
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        if conversation.status != "active":
            raise AgentConversationArchivedError(conversation_id)
        latest = await self.repository.get_latest_run(conversation_id)
        if latest is None:
            raise AgentRunNotFoundError()
        if latest.status not in {"failed", "cancelled"}:
            raise AgentRunNotRetryableError(latest.status)
        user_entry = await self.repository.get_entry(latest.user_entry_id)
        if user_entry is None:
            raise AgentRunNotFoundError(latest.id)
        await self._ensure_chat_allowed()
        last_entry_id = await self.repository.latest_entry_id(conversation_id)
        cutoff_entry_id = last_entry_id or user_entry.id
        run = await self.repository.create_run(
            conversation_id=conversation_id,
            user_entry_id=user_entry.id,
            last_entry_id=cutoff_entry_id,
            request_id=payload.request_id,
            now=utcnow(),
        )
        return AgentTurnState(
            conversation=_conversation_schema(conversation),
            run=_run_schema(run),
            user_entry=_entry_schema(user_entry),
            cutoff_entry_id=cutoff_entry_id,
            page_context_entry_id=None,
        )

    async def begin_compaction(self, conversation_id: int) -> "AgentCompactionStart":
        """Start a manual compaction: a short run of its own, or a code-only boundary.

        The agent writes its own handoff note in a compaction turn, exactly as
        an automatic compaction does, inside a run whose ``purpose`` is
        ``compaction`` (Retry never re-runs it). The run itself happens in
        ``stream_compaction``, streamed to the chat like a message turn, so
        the request returns as soon as the run exists. Without a configured
        model, or with nothing after the newest boundary, the boundary is
        built by code (previous summary and recent turns) right here and no
        run is created.
        """
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        if conversation.status != "active":
            raise AgentConversationArchivedError(conversation_id)
        await self.repository.ensure_run_can_begin(conversation_id, request_id=None)
        transcript = await self._load_transcript(conversation_id, None)
        user_entries = [entry for entry in transcript if entry.kind == KIND_USER]
        configured = self._model_status == "assigned" and self.chat_generator.configured
        new_entries = _entries_after_boundary(transcript)
        if not new_entries or not user_entries or not configured:
            draft = self._fallback_compaction_draft(
                transcript,
                reason="manual",
                auto=False,
                failure=(
                    FALLBACK_NOT_CONFIGURED
                    if new_entries and user_entries
                    else FALLBACK_NOTHING_TO_SUMMARIZE
                ),
            )
            entry = await self.repository.append_boundary_entry(
                conversation_id=conversation_id,
                draft=draft,
                now=utcnow(),
            )
            return AgentCompactionStart(turn=None, entry=_entry_schema(entry))
        await self._ensure_chat_allowed()
        last_entry_id = transcript[-1].id
        user_row = await self.repository.get_entry(user_entries[-1].id)
        if user_row is None:
            raise AgentRunNotFoundError()
        run = await self.repository.create_run(
            conversation_id=conversation_id,
            user_entry_id=user_row.id,
            last_entry_id=last_entry_id,
            request_id=None,
            now=utcnow(),
            purpose=RUN_PURPOSE_COMPACTION,
        )
        turn = AgentTurnState(
            conversation=_conversation_schema(conversation),
            run=_run_schema(run),
            user_entry=_entry_schema(user_row),
            cutoff_entry_id=last_entry_id,
        )
        return AgentCompactionStart(
            turn=turn,
            entry=None,
            pending_user_turn=_is_unanswered(transcript, user_row.id),
        )

    async def stream_compaction(
        self,
        start: "AgentCompactionStart",
    ) -> AsyncIterator[AgentStreamEvent]:
        """Run a manual compaction and yield its events, like a message turn.

        A code-only boundary yields only ``compaction_start`` and
        ``compaction_end``. A compaction run yields ``run_start``, the
        compaction turn, and ``run_end``; a stop, a client disconnect, or an
        unexpected error settles the run exactly as ``_run_loop`` does.
        """
        if start.turn is None:
            assert start.entry is not None
            data = start.entry.data if isinstance(start.entry.data, dict) else {}
            yield AgentStreamEvent(
                "compaction_start",
                {"compaction_run_id": None, "reason": "manual", "auto": False},
            )
            yield AgentStreamEvent(
                "compaction_end",
                {
                    "compaction_run_id": None,
                    "entry_id": start.entry.id,
                    "status": COMPACTION_STATUS_FALLBACK,
                    "fallback_reason": data.get("fallback_reason"),
                },
            )
            return
        turn = start.turn
        conversation_id = turn.conversation.id
        run_id = turn.run.id
        state = _SelfCompactionState(last_entry_id=turn.cutoff_entry_id)
        terminal = False
        try:
            self._companion_turn = _companion_turn(turn)
            self._companion_active = await self._current_companion_active(conversation_id)
            yield AgentStreamEvent(
                "run_start",
                {
                    "run_id": run_id,
                    "user_entry_id": turn.user_entry.id,
                    "page_context_entry_id": None,
                    "page_context_attached": False,
                    "resumed": False,
                    "purpose": RUN_PURPOSE_COMPACTION,
                },
            )
            try:
                async for event in self._self_compaction(
                    turn,
                    state,
                    reason="manual",
                    auto=False,
                    pending_user_turn=start.pending_user_turn,
                    timeout_seconds=start.timeout_seconds,
                ):
                    yield event
            except AgentRunNotActiveError:
                state.cancelled = True
            if state.cancelled or state.boundary_id is None:
                await self._best_effort_cancel(turn, state.last_entry_id)
                terminal = True
                yield AgentStreamEvent("run_end", {"run_id": run_id, "status": RUN_CANCELLED})
                return
            await self._complete_run(
                conversation_id=conversation_id,
                run_id=run_id,
                last_entry_id=state.last_entry_id,
            )
            start.boundary_id = state.boundary_id
            terminal = True
            yield AgentStreamEvent("run_end", {"run_id": run_id, "status": RUN_COMPLETED})
        except asyncio.CancelledError:
            await self._best_effort_cancel(turn, state.last_entry_id)
            terminal = True
            raise
        except Exception:
            logger.exception("Manual compaction run %s failed", run_id)
            await self._best_effort_fail(
                turn,
                state.last_entry_id,
                "internal_error",
                "The compaction failed.",
            )
            terminal = True
            if state.boundary_id is None:
                # The card must not keep spinning: the turn ended before its
                # boundary.
                yield AgentStreamEvent(
                    "compaction_end",
                    {
                        "compaction_run_id": state.run_key,
                        "entry_id": None,
                        "status": COMPACTION_STATUS_ENDED,
                        "fallback_reason": None,
                    },
                )
            yield AgentStreamEvent(
                "error",
                {"code": "internal_error", "detail": "The compaction failed."},
            )
            yield AgentStreamEvent("run_end", {"run_id": run_id, "status": RUN_FAILED})
        finally:
            if not terminal:
                await self._best_effort_cancel(turn, state.last_entry_id)

    async def finish_compaction(self, start: "AgentCompactionStart") -> AgentEntrySchema:
        """Consume a manual compaction and return its boundary (the JSON path)."""
        if start.turn is None:
            assert start.entry is not None
            return start.entry
        # One JSON response must finish inside a reverse proxy's limit.
        start.timeout_seconds = min(
            self.compaction_timeout_seconds, MANUAL_COMPACTION_TIMEOUT_SECONDS
        )
        failed = False
        async for event in self.stream_compaction(start):
            if event.event == "error":
                failed = True
        if start.boundary_id is None:
            if failed:
                raise AgentCompactionFailedError(start.turn.run.id)
            raise AgentRunNotActiveError(start.turn.run.id)
        boundary = await self.repository.get_entry(start.boundary_id)
        if boundary is None:
            raise AgentRunNotFoundError(start.turn.run.id)
        return _entry_schema(boundary)

    async def clear_conversation(self, conversation_id: int) -> AgentEntrySchema:
        """Append a manual reset boundary; the transcript itself is preserved."""
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        if conversation.status != "active":
            raise AgentConversationArchivedError(conversation_id)
        entry = await self.repository.append_boundary_entry(
            conversation_id=conversation_id,
            draft=EntryDraft(
                kind=KIND_RESET,
                messages=[],
                data={"reason": "manual_clear"},
            ),
            now=utcnow(),
        )
        return _entry_schema(entry)

    async def _load_transcript(
        self,
        conversation_id: int,
        cutoff_entry_id: int | None,
    ) -> list[TranscriptEntry]:
        """Load the transcript without the entries of stopped compaction turns.

        Only the compaction turn now running (``self._compaction_run_key``)
        keeps its request and replies; every other compaction-turn entry is
        either before its boundary or was left by a stopped turn, and is never
        replayed (``without_stale_compaction_turns``).
        """
        # Entries are append-only and nothing is written between the loads
        # of one step's assembly, so a load with the same cutoff is reused
        # within the step (``_start_step`` forgets it).
        key = (
            (conversation_id, cutoff_entry_id, self._compaction_run_key)
            if cutoff_entry_id is not None
            else None
        )
        memo = self._transcript_memo
        if key is not None and memo is not None and memo[0] == key:
            return list(memo[1])
        with self._step_timer.phase("load"):
            # Only the query runs on the loop; the JSON text is decoded into
            # plain entries on the CPU pool.
            rows = await self.repository.load_context_entries(
                conversation_id,
                cutoff_entry_id=cutoff_entry_id,
            )
            try:
                decoded = await self.cpu_runner(transcript_from_stored_text, rows)
            except ValueError as exc:
                raise AgentInvalidEntryError(str(exc)) from exc
            transcript = without_stale_compaction_turns(decoded, self._compaction_run_key)
        if key is not None:
            self._transcript_memo = (key, list(transcript))
        return transcript

    def _answering(self) -> AnsweringEndpoint:
        """The endpoint and model the next provider call goes to first.

        A backup chain always tries its primary first, so this is the primary
        endpoint with the current (possibly escalated) model.
        """
        return AnsweringEndpoint(endpoint=self.endpoint_name, model=self._current_model)

    def _start_step(self) -> None:
        """Start a new step's context assembly: a fresh timer and transcript."""
        self._step_timer = PhaseTimer()
        self._token_meter.timer = self._step_timer
        self._transcript_memo = None

    def _log_step_phases(
        self, run_id: int, step: int, provider_messages: Sequence[dict[str, Any]]
    ) -> None:
        """Log where the context assembly before this provider call spent its time.

        ``compaction_check`` includes the load and count it ran; the other
        phases do not overlap. The timer starts afresh for the next call, and
        the reused transcript is released: the context is built, and every
        later load of the step follows newly written entries.
        """
        self._transcript_memo = None
        logger.info(
            "agent step phases run_id=%s step=%d messages=%d total_ms=%d %s",
            run_id,
            step,
            len(provider_messages),
            self._step_timer.total_ms(),
            self._step_timer.render(),
        )
        self._step_timer = PhaseTimer()
        self._token_meter.timer = self._step_timer

    def _counter(self) -> ContextTokenCounterProtocol | None:
        generator = self.chat_generator
        return generator if isinstance(generator, ContextTokenCounterProtocol) else None

    async def _measure_transcript(
        self,
        transcript: Sequence[TranscriptEntry],
        *,
        run_id: int,
        fitted: bool = False,
    ) -> ContextMeasure:
        """Measure an active transcript: provider baseline plus the counted delta.

        See ``context_token_meter``: the newest completed call's reported input
        tokens, when this endpoint and model served it, plus the messages
        appended since, counted by the endpoint's official counter (Anthropic
        token counting, DeepSeek's tokenizer) or estimated; without a baseline
        the whole request is counted the same way. ``run_id`` renders the
        context as ``_context_for_step`` does, with the tools this run
        offers (``_offered_tools_only``), so withheld tools are not counted.
        A ``fitted`` request (the compaction turn's shortened retry) is
        counted whole, unshortened, because the baseline describes another
        text; that never undercounts.
        A counter failure uses the estimate and never fails the turn.
        """
        return await self._token_meter.measure(
            transcript,
            counter=self._counter(),
            answering=self._answering(),
            chars_per_token=self._chars_per_token(),
            keep_plot_run_id=run_id,
            use_baseline=not fitted,
            offered_tools=lambda context: self._offered_tool_list(context, run_id),
            vision_enabled=self._vision_enabled(),
        )

    async def _offered_tool_list(
        self, context: ProviderContext, run_id: int
    ) -> list[dict[str, Any]]:
        with self._step_timer.phase("tools"):
            return (await self._offered_tools_only(context, run_id)).tools

    async def _measure_context(
        self,
        conversation_id: int,
        last_entry_id: int,
        *,
        run_id: int,
        fitted: bool = False,
    ) -> ContextMeasure:
        """Measure the active transcript ending at ``last_entry_id``."""
        return await self._measure_transcript(
            await self._load_transcript(conversation_id, last_entry_id),
            run_id=run_id,
            fitted=fitted,
        )

    async def _self_compaction_due(
        self,
        conversation_id: int,
        last_entry_id: int,
        last_compaction_entry_id: int | None,
        *,
        run_id: int,
    ) -> bool:
        """Return whether the agent should write its handoff note before this step.

        The measure of the active context is compared with the trigger
        (``compaction_trigger_percent`` of the threshold), so the compaction
        turn has room for its tool results and the note. Nothing is compacted
        while the newest boundary is still followed only by the person's input
        (a fresh compaction already carries it), or right after this run's
        own compaction. After a boundary, at least ``min_new_context_tokens``
        of new context must have joined what the boundary brought (its own
        text and the copies it carried) before the next compaction: every
        compaction folds real progress, so a boundary near the trigger can
        never start one compaction after another, and none is skipped for
        good either.
        """
        if not self.config.auto_compaction_enabled:
            return False
        if last_entry_id == last_compaction_entry_id:
            return False
        transcript = await self._load_transcript(conversation_id, last_entry_id)
        active = compactable_context_entries(transcript)
        if not any(entry.kind == KIND_USER for entry in active) and not any(
            entry.kind == KIND_COMPACTION for entry in active
        ):
            return False
        compactions = [entry.id for entry in active if entry.kind == KIND_COMPACTION]
        latest_compaction = max(compactions) if compactions else None
        if latest_compaction is not None and not any(
            entry.id > latest_compaction and entry.kind not in {KIND_USER, KIND_PAGE_CONTEXT}
            for entry in active
        ):
            return False
        trigger = self.config.compaction_trigger_tokens
        current = (await self._measure_transcript(transcript, run_id=run_id)).tokens
        if current <= trigger:
            return False
        if latest_compaction is None:
            return True
        boundary = [
            entry for entry in transcript if entry.id <= latest_compaction or is_carried_copy(entry)
        ]
        # What joined since the boundary, counted as one slice with one source;
        # the difference of two measures only when that slice is not clean.
        joined = await self._token_meter.measure_joined(
            transcript,
            boundary,
            counter=self._counter(),
            model=self._current_model or None,
            chars_per_token=self._chars_per_token(),
            keep_plot_run_id=run_id,
            vision_enabled=self._vision_enabled(),
        )
        if joined is None:
            joined = current - (await self._measure_transcript(boundary, run_id=run_id)).tokens
        return joined >= min_new_context_tokens(trigger)

    async def _context_for_step(
        self,
        conversation_id: int,
        run_id: int,
        last_entry_id: int,
    ) -> ProviderContext:
        """Build the outbound context before a provider call.

        The context is sent as built. The only total-context control is the
        compaction trigger (``_self_compaction_due``) that runs before this,
        plus the one safety-net compaction after a provider rejects a request
        as too long; nothing is clipped or dropped per request.
        """
        context = await self._context(
            conversation_id,
            last_entry_id,
            keep_plot_run_id=run_id,
        )
        with self._step_timer.phase("tools"):
            return await self._offered_tools_only(context, run_id)

    async def _unavailable_tool_reasons(self, run_id: int) -> dict[str, str]:
        """Return the web tools this account cannot use and why, once per run.

        A web tool is withheld when no provider is configured for it
        (``no_provider``) or the account's web toggle or allowance forbids it.
        The account quota names which (``disabled_for_account`` or
        ``allowance_exhausted``) when it can; a quota that only answers yes or
        no gives ``not_allowed``. The model is never offered a tool that can
        only fail.
        """
        cached = self._unavailable_tools.get(run_id)
        if cached is not None:
            return cached
        unavailable: dict[str, str] = {}
        checks = (
            ("web_search", self.web_search_provider, "web_search_allowed"),
            ("web_fetch", self.web_fetch_provider, "web_fetch_allowed"),
        )
        for tool_name, provider, allowed_name in checks:
            if provider == "none":
                unavailable[tool_name] = REASON_NO_PROVIDER
                continue
            if self.quota is None:
                continue
            denial = getattr(self.quota, "web_tool_denial", None)
            if denial is not None:
                reason = await denial(tool_name)
                if reason:
                    unavailable[tool_name] = str(reason)
                continue
            allowed = getattr(self.quota, allowed_name, None)
            if allowed is not None and not await allowed():
                unavailable[tool_name] = REASON_NOT_ALLOWED
        self._unavailable_tools[run_id] = unavailable
        return unavailable

    async def _unavailable_mcp_reasons(self, run_id: int) -> dict[str, str]:
        """Report the MCP tools withheld while no MCP server is usable, once per run.

        The ``mcp`` tool is never offered directly (MCP tools are found with
        search_tools and run through call_tool); this only tells the model, in
        ``<tool_status>``, that no MCP server is connected. The account's MCP
        Library is read in a short session; a lookup failure reports the same.
        """
        cache: dict[int, dict[str, str]] = self.__dict__.setdefault("_mcp_unavailable", {})
        cached = cache.get(run_id)
        if cached is not None:
            return cached
        registry = getattr(self, "tool_registry", None)
        if registry is None:
            # A bare test service has no tool layer to ask.
            return {}
        available = getattr(registry, "mcp_available", None)
        usable = bool(available is not None and await available())
        reasons = {} if usable else {name: REASON_NO_MCP_SERVER for name in sorted(MCP_TOOL_NAMES)}
        cache[run_id] = reasons
        return reasons

    async def _unavailable_google_reasons(self, run_id: int) -> dict[str, str]:
        """The Google tools this account cannot use, once per run.

        Read in a short owner-scoped session through the tool registry; a
        registry without the Google port (a bare test service) withholds none
        of them, because it has none to offer.
        """
        cache: dict[int, dict[str, str]] = self.__dict__.setdefault("_google_unavailable", {})
        cached = cache.get(run_id)
        if cached is not None:
            return cached
        registry = getattr(self, "tool_registry", None)
        lookup = getattr(registry, "google_withheld", None)
        reasons: dict[str, str] = dict(await lookup()) if lookup is not None else {}
        cache[run_id] = reasons
        return reasons

    async def _google_preview(
        self, name: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """The approval card of a Google action, or the error it would end with.

        The card shows what Google holds now, when readable, and the inline
        images a send embeds (resolved for the conversation's speaker).
        """
        preview = getattr(self.tool_registry, "google_preview", None)
        if preview is None:
            return google_static_preview(name, arguments), None
        turn = getattr(self, "_companion_turn", None)
        result: tuple[dict[str, Any] | None, ToolOutcome | None] = await preview(
            name,
            arguments,
            conversation_id=turn.conversation_id if turn is not None else None,
        )
        return result

    async def _file_change_preview(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """The approval card of a library change, or the error it would end with."""
        preview = getattr(self.tool_registry, "file_change_preview", None)
        if preview is None:
            return None, None
        result: tuple[dict[str, Any] | None, ToolOutcome | None] = await preview(name, arguments)
        return result

    async def _schedule_preview(
        self, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, ToolOutcome | None]:
        """The approval card of a schedule request (the run row decides what it may do)."""
        preview = getattr(self.tool_registry, "schedule_preview", None)
        if preview is None:
            return None, None
        result: tuple[dict[str, Any] | None, ToolOutcome | None] = await preview(
            arguments, run_id=self._plan_run_id
        )
        return result

    async def _call_needs_approval(self, call: ChatToolCall) -> bool:
        if call.name in META_TOOL_NAMES or call.name == RUN_CODE_NAME:
            # run_code asks for each of its calls that needs it; the retired
            # search_tools and get_tools only read; an unresolved call_tool
            # runs nothing.
            return False
        check = getattr(self.tool_registry, "call_needs_approval", None)
        if check is None:
            return bool(self.tool_registry.requires_confirmation(call.name, call.arguments))
        return bool(await check(call.name, call.arguments))

    async def _schedule_allows(self, tool_name: str) -> bool:
        """Whether this run's schedule lets ``tool_name`` run without approval."""
        if self._plan_run_id is None or tool_name not in GOOGLE_APPROVAL_TOOL_NAMES:
            return False
        return await self.repository.schedule_auto_approves(self._plan_run_id, tool_name)

    async def _plan_call(self, call: ChatToolCall) -> CallPlan:
        """Decide how one call proceeds: run it, ask the person, or settle it now.

        An MCP call, a library change, and a Google action that need approval
        always wait for the person; another confirmation write waits only
        while ``save_memory_requires_approval`` is on, else the backend
        authorizes it itself (a model-supplied flag never takes part). A call
        that waits is validated first, and a library change gets a dry run: a
        call that would fail anyway fails now and never asks.
        """
        if not await self._call_needs_approval(call):
            return CallPlan()
        if call.name in GOOGLE_APPROVAL_TOOL_NAMES and await self._schedule_allows(call.name):
            # The run's schedule opted in: its Google actions run without a
            # card. Decided from the run and schedule rows, never the model.
            return CallPlan(approved=True, auto_approved=AUTO_APPROVED_BY_SCHEDULE)
        if not (
            call.name in MCP_CALL_TOOLS
            or call.name in FILE_CHANGE_TOOLS
            or call.name in GOOGLE_APPROVAL_TOOL_NAMES
            or call.name == SCHEDULE_TOOL_NAME
            or self.config.save_memory_requires_approval
        ):
            return CallPlan(approved=True)
        validated, validation_error = self.tool_registry.validate_arguments(
            call.name,
            call.arguments,
            parse_error=call.parse_error,
        )
        if validation_error is not None:
            return CallPlan(outcome=self._with_parameters_hint(call, validation_error))
        arguments = validated or {}
        preview: dict[str, Any] | None = None
        if call.name in FILE_CHANGE_TOOLS:
            preview, doomed = await self._file_change_preview(call.name, arguments)
            if doomed is not None:
                return CallPlan(outcome=self._with_parameters_hint(call, doomed))
        elif call.name in GOOGLE_APPROVAL_TOOL_NAMES:
            preview, doomed = await self._google_preview(call.name, arguments)
            if doomed is not None:
                return CallPlan(outcome=self._with_parameters_hint(call, doomed))
        elif call.name == SCHEDULE_TOOL_NAME:
            preview, doomed = await self._schedule_preview(arguments)
            if doomed is not None:
                return CallPlan(outcome=self._with_parameters_hint(call, doomed))
        return CallPlan(
            approval=arguments,
            preview=preview or _approval_preview(call.name, arguments),
        )

    async def _offered_tools_only(
        self,
        context: ProviderContext,
        run_id: int,
    ) -> ProviderContext:
        """Send only ``run_code``; the transcript is unchanged.

        Tools are always the latest (archive-tools-v38): every conversation,
        whatever version it froze, searches the current definitions
        (``latest_tool_definitions``), while the stored snapshot and the
        replayed history stay verbatim. Tools withheld this run are reported,
        each with its reason, for the trailing status block, and are never
        searchable; the offered ones (with their companion-aware definitions)
        are what a program's search_tools ranks, get_tools reads, and
        call_tool may run.
        A context without tools (no system entry) is sent none.
        """
        latest = latest_tool_definitions(context.tools, companion=_has_companion_persona(context))
        reasons = dict(await self._unavailable_tool_reasons(run_id))
        reasons.update(await self._unavailable_mcp_reasons(run_id))
        reasons.update(await self._unavailable_google_reasons(run_id))
        # A run that never resolved its speaker (or a bare test service) falls
        # back to the frozen persona in the context.
        active = getattr(self, "_companion_active", None)
        has_companion = active if active is not None else _has_companion_persona(context)
        if not has_companion:
            # Only a conversation with a companion has own memories to recall.
            reasons.setdefault(COMPANION_MEMORY_TOOL, REASON_NO_LIBRARIAN)
        catalog = frozenset(
            name for name in (_tool_definition_name(tool) for tool in latest) if name
        )
        self._catalog_tool_names = catalog
        self._withheld = tuple(
            WithheldTool(name=name, reason=reasons[name])
            for name in sorted(reasons)
            if name in catalog
        )
        self._withheld_tools = tuple(tool.name for tool in self._withheld)
        self._searchable_definitions = tuple(
            tool for tool in latest if _tool_definition_name(tool) not in reasons
        )
        if not latest:
            return context
        offered = [run_code_definition(self.code_limits, self.tool_search.max_results)]
        # The prefix hash describes what the provider actually receives.
        return replace(
            context,
            tools=offered,
            cache_prefix_hash=prefix_hash(context.system_message, offered),
        )

    async def _unwrap_tool_calls(self, result: ChatResult) -> ChatResult:
        """Rewrite each valid ``call_tool`` into the real call.

        Runs before the assistant entry is stored, so the transcript, the
        approval cards, MCP permissions, and the tool cards all see the real
        tool: a built-in id becomes that tool, an MCP id ``mcp(server, tool,
        arguments)``. The call id and provider state are kept. A call that
        cannot be resolved stays ``call_tool`` and its execution explains why.
        """
        if not any(call.name == CALL_TOOL_NAME for call in result.tool_calls):
            return result
        definitions = self._searchable_definitions
        calls: list[ChatToolCall] = []
        for call in result.tool_calls:
            if call.name != CALL_TOOL_NAME:
                calls.append(call)
                continue
            unwrapped = await self.tool_search.unwrap(
                call.arguments,
                parse_error=call.parse_error,
                definitions=definitions,
            )
            if unwrapped.name is None or unwrapped.arguments is None:
                calls.append(call)
                continue
            calls.append(
                replace(
                    call,
                    name=unwrapped.name,
                    arguments=unwrapped.arguments,
                    raw_arguments=json.dumps(
                        unwrapped.arguments,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    parse_error=None,
                )
            )
        return replace(result, tool_calls=calls)

    async def _tool_search_outcome(self, call: ChatToolCall) -> ToolOutcome | None:
        """Run a retired meta tool in the service; ``None`` for every other call.

        They are no longer offered (run_code calls the same functions), but a
        model continuing an old transcript may still emit them. search_tools
        and get_tools only read, so they never need approval. A
        ``call_tool`` that reaches execution could not be resolved and
        returns its error.
        """
        if call.name not in META_TOOL_NAMES:
            return None
        tool_search = self.tool_search
        definitions = self._searchable_definitions
        if call.parse_error is not None and call.name != CALL_TOOL_NAME:
            return tool_search.invalid_call(
                Unwrapped(error_code="invalid_tool_arguments", error=call.parse_error),
                call.name,
            )
        if call.name == SEARCH_TOOLS_NAME:
            return await tool_search.search(call.arguments, definitions)
        if call.name == GET_TOOLS_NAME:
            return await tool_search.get(call.arguments, definitions)
        unwrapped = await tool_search.unwrap(
            call.arguments,
            parse_error=call.parse_error,
            definitions=definitions,
        )
        if unwrapped.name is not None:
            # Resolvable now (a tool became usable after the step was
            # stored); the stored call still says call_tool, so ask again.
            unwrapped = Unwrapped(
                error_code="call_tool_retry",
                error="This tool is available now; send the same call_tool again.",
            )
        return tool_search.invalid_call(unwrapped, call.name)

    def _with_parameters_hint(self, call: ChatToolCall, outcome: ToolOutcome) -> ToolOutcome:
        """Append the tool's schema to a built-in call that failed validation.

        The model may call a tool it never read with get_tools; the schema in
        the error lets it repair the call at once.
        """
        if outcome.status != "error" or outcome.error_code not in _SCHEMA_HINT_ERROR_CODES:
            return outcome
        hint = self.tool_search.parameters_hint(call.name, self._searchable_definitions)
        if hint is None:
            return outcome
        return replace(outcome, content=outcome.content + hint)

    def _agent_compaction_draft(
        self,
        transcript: Sequence[TranscriptEntry],
        *,
        reason: str,
        auto: bool,
        handoff: str,
        meta: Mapping[str, Any],
        display_chars: int,
    ) -> EntryDraft:
        """Build the boundary whose summary is the agent's own handoff note.

        The note is stored exactly like a model-written summary: when it is
        longer than the soft display target (``compaction_display_summary_chars``)
        it is kept whole as the full summary in linked parts beside the
        boundary, and the boundary shows a display summary that keeps the
        protected sections whole and points to the parts by id
        (``summary_parts_domain``). The full-summary ceiling only stops runaway
        output. The request log and the verbatim latest request stay
        mechanical.
        """
        summary, truncated = fit_model_summary(handoff, full_summary_max_chars(display_chars))
        previous = _previous_compaction(compactable_context_entries(transcript))
        draft = build_model_compaction_draft(
            transcript,
            reason=reason,
            auto=auto,
            full_summary=summary,
            display_chars=display_chars,
            part_chars=full_summary_part_chars(display_chars),
            max_last_user_chars=self.config.max_compaction_last_user_chars,
            max_requests_chars=self.config.max_compaction_requests_chars,
            source_entry_ids=_compacted_entry_ids(transcript),
            prev_summary_id=previous.id if previous is not None else None,
            summary_meta={
                **meta,
                "summary_source": SUMMARY_SOURCE_AGENT,
                "summary_model": self._current_model,
                "summary_truncated": truncated,
                "summary_prompt_version": SELF_COMPACTION_PROMPT_VERSION,
                "summary_missing_sections": missing_summary_sections(summary),
                "compaction_status": COMPACTION_STATUS_AGENT,
            },
        )
        return _with_carried_attachments(draft, transcript)

    def _fallback_compaction_draft(
        self,
        transcript: Sequence[TranscriptEntry],
        *,
        reason: str,
        auto: bool,
        failure: str,
        meta: Mapping[str, Any] | None = None,
        unfinished_reasoning: str | None = None,
    ) -> EntryDraft:
        """Build a boundary without any model: previous summary + recent turns.

        Used when the agent produced no usable handoff note after one retry,
        when a provider rejected the context as too long, and for a manual
        compaction with no model or nothing to summarize. ``data`` records
        ``compaction_status = 'fallback'`` and the reason; the summary text
        says so too.
        """
        active = compactable_context_entries(transcript)
        text = fallback_summary(
            active,
            reason=failure,
            previous_chars=self.config.compaction_display_summary_chars,
            recent_chars=self.config.max_compaction_summary_chars,
            unfinished_reasoning=unfinished_reasoning,
        )
        previous = _previous_compaction(active)
        draft = build_compaction_draft(
            transcript,
            reason=reason,
            auto=auto,
            max_summary_chars=max(1, len(text)),
            max_last_user_chars=self.config.max_compaction_last_user_chars,
            max_requests_chars=self.config.max_compaction_requests_chars,
            model_summary=text,
            model_summary_entry_ids=_compacted_entry_ids(transcript),
            summary_meta={
                **(dict(meta) if meta else {}),
                "summary_source": SUMMARY_SOURCE_DETERMINISTIC,
                "summary_fallback": failure,
                "compaction_status": COMPACTION_STATUS_FALLBACK,
                "fallback_reason": failure,
                "prev_summary_id": previous.id if previous is not None else None,
            },
        )
        return _with_carried_attachments(draft, transcript)

    def _chars_per_token(self) -> float:
        """Return the current model's catalog density (2.3 when unknown)."""
        return chars_per_token_for(self._current_model)

    async def _append_cut_off_call(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        result: ChatResult,
        call: ChatToolCall,
        step: int,
    ) -> "_StoredFailure":
        """Store a step cut off inside a tool call's arguments, honestly.

        The error entry keeps the raw details (finish reason, usage, endpoint
        and model, the tool, and how many argument characters arrived), and a
        permanent record tells the agent what failed; the returned notice
        tells it how to make the call fit.
        """
        argument_chars = len(call.raw_arguments or "")
        details = provider_error_details(
            AiOutputLimitError(),
            endpoint=self.endpoint_label,
            model=self._current_model,
            attempt=1,
            max_attempts=2,
            finish_reason=result.finish_reason or "length",
            tool=call.name,
            argument_chars=argument_chars,
        )
        detail = (
            f"The reply was cut off at the output limit while writing the "
            f"arguments of {call.name} ({argument_chars:,} characters received). "
            "Nothing was run or written; the step is being tried again."
        )
        entry_id = await self._append_failure_assistant(
            turn,
            last_entry_id,
            CODE_OUTPUT_LIMIT,
            detail,
            step,
            usage=dict(result.usage) or None,
            extra_data={"recovery": "retry"},
            provider=details,
        )
        failed_event = _step_failed_event(entry_id, CODE_OUTPUT_LIMIT, detail, details, "retry")
        last = await self._append_failure_record(turn, entry_id, details, action="retry")
        return _StoredFailure(
            last_entry_id=last,
            details=details,
            notice=(
                f"{render_truncated_call_notice(call.name, argument_chars)}\n"
                f"{render_provider_error_notice(details, retried=True)}"
            ),
            failed_event=failed_event,
        )

    async def _append_failure_record(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        details: Mapping[str, Any],
        *,
        action: str,
    ) -> int:
        """Append the permanent record of a failure that the agent keeps seeing.

        A ``ui.notice`` whose one user-role message is ``<provider_failure>``:
        failed assistant entries are left out of every later request, so this
        record is what keeps the failure (category, endpoint and model,
        status, provider code, redacted message, and what was done) in the
        agent's context. It is appended, so earlier requests stay
        byte-identical.
        """
        data: dict[str, Any] = {
            "reason": "provider_failure",
            "action": action,
            **{
                key: details[key]
                for key in (
                    "category",
                    "endpoint",
                    "model",
                    "status_code",
                    "error_code",
                    "message",
                    "tool",
                )
                if key in details
            },
        }
        draft = EntryDraft(
            kind=KIND_NOTICE,
            messages=[{"role": "user", "content": render_failure_record(details, action=action)}],
            data=data,
        )
        try:
            entries = await self.repository.append_tool_results(
                conversation_id=turn.conversation.id,
                run_id=turn.run.id,
                drafts=[draft],
                now=utcnow(),
            )
        except AgentRunNotActiveError:
            return last_entry_id
        return entries[-1].id if entries else last_entry_id

    def _recovery_for(
        self,
        error: Exception,
        *,
        reasoning: str,
        usage: dict[str, int],
    ) -> "_Recovery":
        """Describe a step that did not fit, for ``_recover_by_compaction``."""
        output_limit = isinstance(error, AiOutputLimitError)
        details = provider_error_details(
            error,
            endpoint=self.endpoint_label,
            model=self._current_model,
            attempt=1,
            max_attempts=2,
            finish_reason="length" if output_limit else None,
        )
        provider_notice = render_provider_error_notice(details, retried=True)
        return _Recovery(
            reason="output_limit" if output_limit else "provider_context_overflow",
            error=error,
            details=details,
            provider_notice=provider_notice,
            notice=f"{render_recovery_notice(details['category'])}\n{provider_notice}",
            reasoning=reasoning if reasoning.strip() else None,
            usage=dict(usage),
        )

    async def _recover_by_compaction(
        self,
        turn: AgentTurnState,
        state: "_SelfCompactionState",
        due: "_Recovery | None",
        *,
        step: int,
    ) -> AsyncIterator[AgentStreamEvent]:
        """The one recovery path for every case where the context did not fit.

        ``due`` is ``None`` for the proactive compaction threshold. Otherwise
        a step failed (the provider rejected the context as too long, or the
        step used its whole output budget): an honest error entry with the
        provider's redacted details is appended first, visible to the person,
        and the compaction request carries the same details for the
        librarian. Then the standard self-compaction runs; its input is the
        current context plus this turn's progress, its request also carries
        the step's cut-off thinking, and after a failure the turn's own steps
        and tool results follow the boundary whole. The caller then retries
        the step on the compacted context in the same run, once per step.
        """
        if due is not None:
            code = failure_code(due.error)
            detail = _recovered_detail(code)
            entry_id = await self._append_failure_assistant(
                turn,
                state.last_entry_id,
                code,
                detail,
                step,
                usage=due.usage or None,
                extra_data={"recovery": "compaction"},
                provider=due.details,
            )
            yield _step_failed_event(entry_id, code, detail, due.details, "compaction")
            state.last_entry_id = await self._append_failure_record(
                turn, entry_id, due.details, action="compaction"
            )
            state.fit_chars = await self._recovery_fit_chars(turn, state, due)
        async for event in self._self_compaction(
            turn,
            state,
            reason=due.reason if due is not None else "auto_context_threshold",
            auto=True,
            pending_user_turn=True,
            carry_turn=due is not None,
            unfinished_reasoning=due.reasoning if due is not None else None,
            provider_notice=due.provider_notice if due is not None else None,
        ):
            yield event

    async def _recovery_fit_chars(
        self,
        turn: AgentTurnState,
        state: "_SelfCompactionState",
        due: "_Recovery",
    ) -> int:
        """The characters a recovery compaction's outbound context may use.

        The compaction threshold, converted to characters; after the provider
        rejected the context as too long, also at most three quarters of the
        context it rejected, so the compaction request is always smaller.
        """
        threshold_chars = int(self.config.compaction_threshold_tokens * self._chars_per_token())
        if not isinstance(due.error, AiContextWindowError):
            return threshold_chars
        transcript = await self._load_transcript(turn.conversation.id, state.last_entry_id)
        # Only what the rejected request carried: the active segment without
        # failed replies (the error entry just appended is one of those).
        sent = sent_chars(transcript)
        return max(MIN_FITTED_CHARS, min(threshold_chars, sent * 3 // 4))

    async def _self_compaction(
        self,
        turn: AgentTurnState,
        state: "_SelfCompactionState",
        *,
        reason: str,
        auto: bool,
        pending_user_turn: bool,
        timeout_seconds: float | None = None,
        carry_turn: bool = False,
        unfinished_reasoning: str | None = None,
        provider_notice: str | None = None,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Run the agent's own compaction turn and append its boundary.

        The system appends a ``pi.compaction-request`` entry (a user-role
        message); the main agent answers it with its own model, may use its
        tools for at most ``SELF_COMPACTION_MAX_TOOL_STEPS`` steps, and its
        final text reply is the handoff note. A reply that is not usable gets
        one repeated request; if that fails too, the boundary keeps the
        previous summary and the most recent turns without any model call and
        records ``fallback`` with the reason. No separate summariser model is
        ever called. Every entry of the turn carries one
        ``data.compaction_run_id``. ``state`` receives the last entry id, the
        boundary id, and whether the run was stopped (then no boundary is
        written, and the turn's entries are never replayed).

        With ``pending_user_turn`` the person's waiting message is not folded:
        the boundary leaves it out, and a copy of it (every message and data
        key, ``carried_from_entry_id``) follows the boundary, then the page
        they are viewing, so the agent answers the message whole. With
        ``carry_turn`` (the safety net after a provider overflow) the turn's
        own steps and tool results follow them too, whether the boundary holds
        the agent's note or the code-built fallback. ``unfinished_reasoning``
        (a step that spent its whole output budget on reasoning) is the
        agent's own cut-off thinking: the request carries its latest part,
        labelled, so the note distills it; a fallback boundary quotes it.
        ``provider_notice`` is the provider error that made the context not
        fit, shown to the agent in the request.
        """
        run_key = uuid4().hex
        self._compaction_run_key = run_key
        state.run_key = run_key
        try:
            async for event in self._self_compaction_turn(
                turn,
                state,
                run_key=run_key,
                reason=reason,
                auto=auto,
                pending_user_turn=pending_user_turn,
                timeout_seconds=timeout_seconds,
                carry_turn=carry_turn,
                unfinished_reasoning=unfinished_reasoning,
                provider_notice=provider_notice,
            ):
                yield event
        finally:
            self._compaction_run_key = None

    async def _self_compaction_turn(
        self,
        turn: AgentTurnState,
        state: "_SelfCompactionState",
        *,
        run_key: str,
        reason: str,
        auto: bool,
        pending_user_turn: bool,
        timeout_seconds: float | None,
        carry_turn: bool = False,
        unfinished_reasoning: str | None = None,
        provider_notice: str | None = None,
    ) -> AsyncIterator[AgentStreamEvent]:
        """The body of ``_self_compaction`` while its run key is active."""
        conversation_id = turn.conversation.id
        run_id = turn.run.id
        deadline = time.monotonic() + (
            self.compaction_timeout_seconds if timeout_seconds is None else timeout_seconds
        )
        chars_per_token = self._chars_per_token()
        display_chars = effective_display_chars(
            self.config.compaction_display_summary_chars,
            trigger_tokens=self.config.compaction_trigger_tokens,
            chars_per_token=chars_per_token,
        )
        # The note fits the output the endpoint really allows; the cap is
        # never raised past the endpoint's or the model's limit.
        spec = spec_for(self._current_model) if self._current_model else None
        budget = compaction_note_budget(
            display_chars,
            chars_per_token=chars_per_token,
            endpoint_cap=int(getattr(self.chat_generator, "max_output_tokens", 0) or 0),
            catalog_cap=spec.max_output_tokens if spec is not None else None,
        )
        display_chars = budget.display_chars
        max_chars = budget.max_chars
        prompt_tokens = budget.max_tokens
        # The cut-off thinking may take one tool result's share of the
        # threshold; its latest part is kept.
        thinking_chars = self.config.tool_result_max_chars(chars_per_token)
        if state.fit_chars is not None:
            thinking_chars = min(thinking_chars, max(MIN_FITTED_CHARS, state.fit_chars // 8))
        thinking = (
            latest_part(unfinished_reasoning, thinking_chars) if unfinished_reasoning else None
        )
        transcript = await self._load_transcript(conversation_id, state.last_entry_id)
        estimated = (
            await self._measure_transcript(
                transcript, run_id=run_id, fitted=state.fit_chars is not None
            )
        ).tokens
        logger.info(
            "agent compaction started run_id=%s conversation_id=%s reason=%s "
            "estimated_tokens=%d trigger_tokens=%d",
            run_id,
            conversation_id,
            reason,
            estimated,
            self.config.compaction_trigger_tokens,
        )
        budget_seconds = max(0.0, deadline - time.monotonic())
        yield AgentStreamEvent(
            "compaction_start",
            {
                "compaction_run_id": run_key,
                "reason": reason,
                "auto": auto,
                "max_attempts": SELF_COMPACTION_MAX_ATTEMPTS,
                "max_tool_steps": SELF_COMPACTION_MAX_TOOL_STEPS,
                "timeout_s": round(budget_seconds),
                "estimated_tokens": estimated,
                "trigger_tokens": self.config.compaction_trigger_tokens,
            },
        )
        handoff: str | None = None
        handoff_entry_id: int | None = None
        failure = FALLBACK_EMPTY
        request_ids: list[int] = []
        for attempt in range(1, SELF_COMPACTION_MAX_ATTEMPTS + 1):
            content = (
                render_compaction_request(
                    display_chars=display_chars,
                    max_chars=max_chars,
                    max_tokens=prompt_tokens,
                    pending_user_turn=pending_user_turn,
                    reason=reason,
                    unfinished_reasoning=thinking,
                    provider_notice=provider_notice,
                )
                if attempt == 1
                else render_compaction_retry(failure)
            )
            requests = await self.repository.append_tool_results(
                conversation_id=conversation_id,
                run_id=run_id,
                drafts=[
                    EntryDraft(
                        kind=KIND_COMPACTION_REQUEST,
                        messages=[{"role": "user", "content": content}],
                        data={
                            COMPACTION_RUN_KEY: run_key,
                            "attempt": attempt,
                            "reason": reason,
                            "auto": auto,
                            "prompt_version": SELF_COMPACTION_PROMPT_VERSION,
                            "estimated_tokens": estimated,
                            "trigger_tokens": self.config.compaction_trigger_tokens,
                            "threshold_tokens": self.config.compaction_threshold_tokens,
                        },
                    )
                ],
                now=utcnow(),
            )
            state.last_entry_id = requests[-1].id
            request_ids.append(requests[-1].id)
            attempt_outcome = _CompactionAttempt()
            async for event in self._compaction_attempt(
                turn,
                state,
                attempt_outcome,
                run_key=run_key,
                deadline=deadline,
                attempt=attempt,
                retry_reason=None if attempt == 1 else failure,
            ):
                yield event
            if attempt_outcome.handoff is not None:
                handoff = attempt_outcome.handoff
                handoff_entry_id = attempt_outcome.handoff_entry_id
                break
            failure = attempt_outcome.failure
            if failure in _FINAL_COMPACTION_FAILURES:
                # Asking again cannot help: the run was stopped, the
                # allowance is used up, the deadline passed, or the context
                # is already too long for the provider.
                break
        if state.cancelled:
            logger.info(
                "agent compaction stopped run_id=%s conversation_id=%s",
                run_id,
                conversation_id,
            )
            yield AgentStreamEvent(
                "compaction_end",
                {
                    "compaction_run_id": run_key,
                    "entry_id": None,
                    "status": COMPACTION_STATUS_STOPPED,
                    "fallback_reason": None,
                },
            )
            return
        # The note is finished (or the code-built fallback replaces it); only
        # the boundary remains to be written.
        yield _compaction_progress_event(
            run_key,
            phase=COMPACTION_PHASE_SAVING,
            attempt=len(request_ids),
            step=None,
            tools_offered=False,
            deadline=deadline,
            fallback=handoff is None,
            fallback_reason=None if handoff is not None else failure,
        )
        transcript = await self._load_transcript(conversation_id, state.last_entry_id)
        pending = _pending_user_entry(transcript, turn.user_entry.id) if pending_user_turn else None
        # The waiting message is never folded: it follows the boundary whole.
        folded = [entry for entry in transcript if pending is None or entry.id != pending.id]
        meta: dict[str, Any] = {
            COMPACTION_RUN_KEY: run_key,
            "compaction_request_entry_ids": request_ids,
            "handoff_entry_id": handoff_entry_id,
            "folded_turns": _folded_turns(folded),
            **compaction_turn_counts(transcript, run_key),
        }
        if handoff is not None:
            draft = self._agent_compaction_draft(
                folded,
                reason=reason,
                auto=auto,
                handoff=handoff,
                meta=meta,
                display_chars=display_chars,
            )
            status = COMPACTION_STATUS_AGENT
        else:
            draft = self._fallback_compaction_draft(
                folded,
                reason=reason,
                auto=auto,
                failure=failure,
                meta=meta,
                unfinished_reasoning=thinking,
            )
            status = COMPACTION_STATUS_FALLBACK
        entry = await self.repository.append_run_compaction(
            conversation_id=conversation_id,
            run_id=run_id,
            draft=draft,
            now=utcnow(),
        )
        state.last_entry_id = entry.id
        state.boundary_id = entry.id
        if pending_user_turn:
            carried_drafts: list[EntryDraft] = []
            if pending is not None:
                carried_drafts.append(carried_user_draft(pending))
            page = _pending_page_context(folded)
            if page is not None:
                # The person's turn still needs the page they are viewing; the
                # boundary folded it, so a copy follows the boundary.
                carried_drafts.append(page)
            if carry_turn and pending is not None:
                # The safety net keeps what the turn already did: its steps
                # and tool results follow the boundary, the results shortened
                # to what remains below the compaction trigger.
                turn_drafts = carried_turn_drafts(folded, pending.id)
                used = sum(
                    len(str(message.get("content") or ""))
                    for item in (draft, *carried_drafts)
                    for message in item.messages
                )
                trigger_chars = int(self.config.compaction_trigger_tokens * chars_per_token)
                carried_drafts.extend(
                    fit_drafts(
                        turn_drafts,
                        budget_chars=max(MIN_FITTED_CHARS, trigger_chars - used),
                    )
                )
            if carried_drafts:
                carried = await self.repository.append_tool_results(
                    conversation_id=conversation_id,
                    run_id=run_id,
                    drafts=carried_drafts,
                    now=utcnow(),
                )
                if carried:
                    state.last_entry_id = carried[-1].id
        logger.info(
            "agent compaction completed run_id=%s conversation_id=%s status=%s "
            "fallback_reason=%s entry_id=%s attempts=%d",
            run_id,
            conversation_id,
            status,
            "-" if handoff is not None else failure,
            entry.id,
            len(request_ids),
        )
        yield AgentStreamEvent(
            "compaction_end",
            {
                "compaction_run_id": run_key,
                "entry_id": entry.id,
                "status": status,
                "fallback_reason": None if handoff is not None else failure,
            },
        )

    async def _compaction_attempt(
        self,
        turn: AgentTurnState,
        state: "_SelfCompactionState",
        outcome: "_CompactionAttempt",
        *,
        run_key: str,
        deadline: float,
        attempt: int = 1,
        retry_reason: str | None = None,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Run one attempt of the compaction turn: tool steps, then the note.

        Before each step a transport-only ``compaction_progress`` event names
        the attempt and step and whether tools are still offered, so the chat
        can show the turn's progress; nothing of it is stored.

        A step after ``SELF_COMPACTION_MAX_TOOL_STEPS``, or one whose context
        already passes the compaction threshold, is offered no tools, so the
        turn cannot outgrow its room. A call that would need the person's
        approval does not run here; it gets a tool error instead. Every step
        has the endpoint's own output cap, which the note was sized to fit. A reply is the
        note only when it finished normally: one cut off at the output cap,
        withheld by a filter, refused, or ended by an error is unusable
        (``handoff_failure``), and so is a tool-call step that was cut off.
        """
        conversation_id = turn.conversation.id
        run_id = turn.run.id
        for step in range(1, SELF_COMPACTION_MAX_TOOL_STEPS + 2):
            if await self.repository.is_abort_requested(conversation_id, run_id):
                state.cancelled = True
                outcome.failure = FALLBACK_STOPPED
                return
            if time.monotonic() > deadline:
                outcome.failure = FALLBACK_TIMEOUT
                return
            if self.quota is not None and not await self.quota.chat_allowed():
                outcome.failure = FALLBACK_QUOTA
                return
            if state.fit_chars is None:
                context = await self._context(
                    conversation_id,
                    state.last_entry_id,
                    keep_plot_run_id=run_id,
                )
            else:
                context = await self._fitted_context(
                    conversation_id, state.last_entry_id, run_id, state.fit_chars
                )
            context = await self._offered_tools_only(context, run_id)
            # The same measure the trigger uses: past the hard threshold no
            # more tool results may join, only the note.
            measure = await self._measure_context(
                conversation_id,
                state.last_entry_id,
                run_id=run_id,
                fitted=state.fit_chars is not None,
            )
            text_only = (
                step > SELF_COMPACTION_MAX_TOOL_STEPS
                or measure.tokens >= self.config.compaction_threshold_tokens
            )
            agent_status = self._agent_status_message(context, retry_notice=None, measure=measure)
            yield _compaction_progress_event(
                run_key,
                phase=COMPACTION_PHASE_NOTE if text_only else COMPACTION_PHASE_WORKING,
                attempt=attempt,
                step=step,
                tools_offered=not text_only,
                deadline=deadline,
                retry_reason=retry_reason if step == 1 else None,
            )
            yield AgentStreamEvent(
                "message_start",
                {"entry_id": None, "kind": KIND_ASSISTANT, "role": "assistant"},
            )
            completion = _CompletionOutcome()
            async for event in self._completion_events(
                context,
                self._current_model,
                completion,
                run_id=run_id,
                step=step,
                agent_status=agent_status,
                tools=[] if text_only else None,
            ):
                yield event
            result = completion.result
            if result is None:
                error = completion.error
                if isinstance(error, AiContextWindowError):
                    outcome.failure = FALLBACK_TOO_LONG
                elif isinstance(error, AiOutputLimitError):
                    outcome.failure = FALLBACK_OUTPUT_LIMIT
                else:
                    outcome.failure = FALLBACK_PROVIDER_ERROR
                (
                    state.last_entry_id,
                    _code,
                    _detail,
                    _provider,
                ) = await self._append_provider_failure(
                    turn,
                    state.last_entry_id,
                    error,
                    step,
                    partial_text=completion.text,
                    extra_data={COMPACTION_RUN_KEY: run_key},
                    attempts=completion.attempts,
                )
                yield AgentStreamEvent(
                    "message_end",
                    {"entry_id": state.last_entry_id, "usage": {}, "finish_reason": "error"},
                )
                return
            result = await self._unwrap_tool_calls(result)
            raw_finish = (result.finish_reason or "").lower()
            runs_tools = _normalize_finish(result) == "tool_calls" and not text_only
            calls = list(result.tool_calls) if runs_tools else []
            failure: str | None = None
            if calls:
                finish_reason = "tool_calls"
            else:
                # No tool runs in this step: a stray call on a text-only step
                # is dropped, a cut-off one makes the step unusable.
                stray = bool(result.tool_calls) and raw_finish in {"", "stop", "tool_calls"}
                if result.tool_calls:
                    result = replace(result, tool_calls=[])
                finish_reason = "stop" if stray else (raw_finish or "stop")
                failure = handoff_failure(finish_reason, result.text)
            data = _assistant_data(
                result,
                turn,
                step,
                finish_reason,
                context.cache_prefix_hash,
                answering=self._answering(),
                reasoning_ms=completion.reasoning_ms,
            )
            data[COMPACTION_RUN_KEY] = run_key
            usable = not calls and failure is None
            if usable:
                data["compaction_handoff"] = True
            elif failure is not None:
                data["compaction_failure"] = failure
            entry = await self.repository.append_assistant(
                conversation_id=conversation_id,
                run_id=run_id,
                draft=EntryDraft(
                    kind=KIND_ASSISTANT,
                    messages=[_assistant_message(result)],
                    data=data,
                ),
                now=utcnow(),
                usage=result.usage,
            )
            state.last_entry_id = entry.id
            yield AgentStreamEvent(
                "message_end",
                {
                    "entry_id": entry.id,
                    "usage": dict(result.usage),
                    "finish_reason": finish_reason,
                },
            )
            if not calls:
                if usable:
                    outcome.handoff = strip_speaker_attribution(result.text)
                    outcome.handoff_entry_id = entry.id
                else:
                    outcome.failure = failure or FALLBACK_EMPTY
                return
            for index, call in enumerate(calls):
                yield AgentStreamEvent(
                    "tool_start",
                    {
                        "entry_id": None,
                        "tool_call_id": call.call_id,
                        "name": call.name,
                        "arguments": display_arguments(call.name, call.arguments),
                        "parallel": False,
                        "batch_size": len(calls),
                        "parallel_index": index,
                    },
                )
            planned: list[tuple[ChatToolCall, ToolOutcome] | None] = []
            code_runs: dict[int, CodeRun] = {}
            for index, call in enumerate(calls):
                if await self._call_needs_approval(call):
                    planned.append((call, _compaction_approval_outcome(call.name)))
                    continue
                # A program's calls that need approval fail here instead.
                tool_outcome = await self._execute_tool(call, allow_approval=False)
                code_run = self._code_run_store().pop(call.call_id, None)
                if code_run is not None:
                    code_runs[index] = code_run
                planned.append((call, tool_outcome))
            step_results = _step_results(planned, code_runs)
            drafts: list[EntryDraft] = []
            for item in step_results:
                tool_data = item.draft.data if isinstance(item.draft.data, dict) else {}
                drafts.append(replace(item.draft, data={**tool_data, COMPACTION_RUN_KEY: run_key}))
            results = await self.repository.append_tool_results(
                conversation_id=conversation_id,
                run_id=run_id,
                drafts=drafts,
                now=utcnow(),
            )
            if results:
                state.last_entry_id = results[-1].id
            for event in _step_result_events(
                step_results,
                results,
                parallel=False,
                batch_size=len(calls),
            ):
                yield event
        outcome.failure = FALLBACK_EMPTY

    async def stream_turn(self, turn: AgentTurnState) -> AsyncIterator[AgentStreamEvent]:
        """Run the model/tool loop and yield transport-only events."""
        async for event in self._run_loop(
            turn,
            start_step=1,
            total_usage={},
            last_entry_id=turn.cutoff_entry_id,
            resumed=False,
            emit_start=True,
        ):
            yield event

    async def _record_conversation_model(self, conversation: AgentConversationSchema) -> None:
        """Keep the conversation's provider and model labels on the endpoint in use.

        A conversation may choose another endpoint, or follow the schedule
        slot, after it was created. The labels are display metadata only;
        the system entry stays as it was written.
        """
        if self._model_status != "assigned" or not self.default_model:
            return
        if (conversation.provider, conversation.model) == (
            self.default_provider,
            self.default_model,
        ):
            return
        await self.repository.record_conversation_model(
            conversation.id, provider=self.default_provider, model=self.default_model
        )

    async def _run_loop(
        self,
        turn: AgentTurnState,
        *,
        start_step: int,
        total_usage: dict[str, int],
        last_entry_id: int,
        resumed: bool,
        emit_start: bool,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Continue one durable turn from a deterministic loop snapshot."""
        conversation_id = turn.conversation.id
        run_id = turn.run.id
        self._companion_turn = _companion_turn(turn)
        self._plan_run_id = run_id
        self._companion_active = await self._current_companion_active(conversation_id)
        self._relationship = await self._relationship_status(turn)
        terminal = False
        loop_started = time.monotonic()
        completed_steps = 0
        # A compaction turn moves the run's last entry on; a stop or failure
        # in the middle of it must settle the run at that entry, not before it.
        compaction: _SelfCompactionState | None = None
        logger.info(
            "agent run started run_id=%s conversation_id=%s provider=%s "
            "model=%s resumed=%s page_context=%s",
            run_id,
            conversation_id,
            turn.conversation.provider,
            turn.conversation.model or "-",
            resumed,
            turn.page_context_entry_id is not None,
        )
        await self._record_conversation_model(turn.conversation)

        try:
            if emit_start:
                yield AgentStreamEvent(
                    "run_start",
                    {
                        "run_id": run_id,
                        "user_entry_id": turn.user_entry.id,
                        "page_context_entry_id": turn.page_context_entry_id,
                        "page_context_attached": turn.page_context_entry_id is not None,
                        "resumed": resumed,
                        "purpose": turn.run.purpose,
                        "origin": turn.run.origin,
                        "headless": turn.run.headless,
                    },
                )
            last_compaction_entry_id: int | None = None
            # Every "does not fit" failure (the provider rejected the context
            # as too long, or the step used its whole output budget) recovers
            # the one way the threshold does: the next step starts with the
            # agent's own compaction (``_recover_by_compaction``). Once per
            # step: ``recovery_used`` clears only when a step completes, so a
            # step that fails again stops with the honest warning.
            recovery: _Recovery | None = None
            recovery_used = False
            rendered_plot_titles: set[str] = set()
            # An answer cut off at the output limit is continued once per run;
            # the next assistant entry names the entry it continues.
            continuation_used = False
            continued_from: int | None = None
            duplicate_plot_count = 0
            invalid_arguments_streak = 0
            pending_retry_notice: str | None = None

            for step in itertools.count(start_step):
                if await self.repository.is_abort_requested(conversation_id, run_id):
                    await self._best_effort_cancel(turn, last_entry_id)
                    terminal = True
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_CANCELLED},
                    )
                    return

                if self.quota is not None and not await self.quota.chat_allowed():
                    # The account may have exhausted its grant in an earlier
                    # step of this same run. Stop before the provider call and
                    # persist the same failure shape as a provider error so the
                    # transcript and UI stay auditable.
                    detail = AgentUsageLimitExceededError.DETAIL
                    last_entry_id = await self._append_failure_assistant(
                        turn,
                        last_entry_id,
                        "usage_limit_exceeded",
                        detail,
                        step,
                    )
                    await self._fail_run(
                        turn,
                        last_entry_id,
                        "usage_limit_exceeded",
                        detail,
                    )
                    terminal = True
                    yield AgentStreamEvent(
                        "message_end",
                        {
                            "entry_id": last_entry_id,
                            "usage": {},
                            "finish_reason": "error",
                        },
                    )
                    yield AgentStreamEvent(
                        "error",
                        {"code": "usage_limit_exceeded", "detail": detail},
                    )
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_FAILED},
                    )
                    return

                self._start_step()
                try:
                    due = recovery
                    recovery = None
                    with self._step_timer.phase("compaction_check"):
                        compaction_due = due is not None or await self._self_compaction_due(
                            conversation_id,
                            last_entry_id,
                            last_compaction_entry_id,
                            run_id=run_id,
                        )
                    if compaction_due:
                        # The agent writes its own handoff note first; the
                        # person's turn then continues on the compacted
                        # context in this same run.
                        compaction = _SelfCompactionState(last_entry_id=last_entry_id)
                        async for event in self._recover_by_compaction(
                            turn, compaction, due, step=step
                        ):
                            yield event
                        if due is not None:
                            pending_retry_notice = due.notice
                        last_entry_id = compaction.last_entry_id
                        if compaction.cancelled:
                            await self._best_effort_cancel(turn, last_entry_id)
                            terminal = True
                            yield AgentStreamEvent(
                                "run_end",
                                {"run_id": run_id, "status": RUN_CANCELLED},
                            )
                            return
                        last_compaction_entry_id = compaction.boundary_id
                    context = await self._context_for_step(
                        conversation_id,
                        run_id,
                        last_entry_id,
                    )
                except AgentRunNotActiveError:
                    # A stop during the compaction turn: settle the run at the
                    # newest entry it wrote (a no-op when already settled).
                    last_entry_id = _settled_entry_id(last_entry_id, compaction)
                    await self._best_effort_cancel(turn, last_entry_id)
                    terminal = True
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_CANCELLED},
                    )
                    return

                step_started = time.monotonic()
                logger.info(
                    "agent step started run_id=%s conversation_id=%s step=%d "
                    "messages=%d tools=%d message_chars=%d tool_chars=%d",
                    run_id,
                    conversation_id,
                    step,
                    len(context.messages) + (1 if context.system_message.get("content") else 0),
                    len(context.tools),
                    _context_chars([context.system_message, *context.messages]),
                    len(json.dumps(context.tools, ensure_ascii=False)),
                )
                yield AgentStreamEvent(
                    "message_start",
                    {"entry_id": None, "kind": KIND_ASSISTANT, "role": "assistant"},
                )
                retry_usage: dict[str, int] = {}
                retry_next_step = False
                # A tool call cut off inside its arguments is retried once.
                cut_call_retried = False
                while True:
                    measure = await self._measure_context(
                        conversation_id, last_entry_id, run_id=run_id
                    )
                    with self._step_timer.phase("status"):
                        agent_status = self._agent_status_message(
                            context,
                            retry_notice=pending_retry_notice,
                            measure=measure,
                        )
                    pending_retry_notice = None
                    completion = _CompletionOutcome()
                    async for event in self._completion_events(
                        context,
                        self._current_model,
                        completion,
                        run_id=run_id,
                        step=step,
                        agent_status=agent_status,
                    ):
                        yield event
                    result = completion.result
                    provider_error = completion.error
                    result_reasoning = result.reasoning if result is not None else ""
                    cut_call = _cut_off_tool_call(result) if result is not None else None
                    if result is not None and cut_call is not None and not cut_call_retried:
                        # Cut off while writing a tool call: nothing runs and
                        # nothing is salvaged. No compaction: the error entry
                        # and a tool-specific notice, then the step once more.
                        cut_call_retried = True
                        cut = await self._append_cut_off_call(
                            turn, last_entry_id, result, cut_call, step
                        )
                        last_entry_id = cut.last_entry_id
                        pending_retry_notice = cut.notice
                        yield cut.failed_event
                        yield AgentStreamEvent(
                            "step_retry",
                            {
                                "kind": "tool_retry",
                                "reason": CODE_OUTPUT_LIMIT,
                                "retry": 1,
                                "max_retries": 1,
                                "delay_s": 0,
                                "discarded": True,
                                "provider": cut.details,
                            },
                        )
                        continue
                    if result is not None and (cut_call is not None or _hit_output_limit(result)):
                        # Cut off at the output cap with no answer and no
                        # complete call: the same failure the adapters raise.
                        _merge_usage(retry_usage, result.usage)
                        provider_error = AiOutputLimitError(
                            reasoning_chars=len(completion.reasoning or result.reasoning),
                        )
                        result = None
                    if result is None:
                        if (
                            isinstance(provider_error, (AiOutputLimitError, AiContextWindowError))
                            and cut_call is None
                            and self.config.auto_compaction_enabled
                            and not recovery_used
                        ):
                            # It did not fit: the next step starts with the
                            # one recovery compaction, then retries.
                            recovery_used = True
                            recovery = self._recovery_for(
                                provider_error,
                                reasoning=completion.reasoning or result_reasoning,
                                usage=retry_usage,
                            )
                            yield recovery.retry_event()
                            retry_next_step = True
                            break
                        (
                            last_entry_id,
                            provider_code,
                            provider_detail,
                            provider_details,
                        ) = await self._append_provider_failure(
                            turn,
                            last_entry_id,
                            provider_error,
                            step,
                            partial_text=completion.text,
                            attempts=completion.attempts,
                            record=True,
                        )
                        await self._fail_run(
                            turn,
                            last_entry_id,
                            provider_code,
                            provider_detail,
                        )
                        terminal = True
                        yield AgentStreamEvent(
                            "message_end",
                            {
                                "entry_id": last_entry_id,
                                "usage": {},
                                "finish_reason": "error",
                            },
                        )
                        yield AgentStreamEvent(
                            "error",
                            _error_event(provider_code, provider_detail, provider_details),
                        )
                        yield AgentStreamEvent(
                            "run_end",
                            {"run_id": run_id, "status": RUN_FAILED},
                        )
                        return

                    finish_reason = _normalize_finish(result)
                    if finish_reason == "refusal":
                        # A refusal is a model/endpoint signal, not a user input
                        # error. One same-endpoint escalation gets one chance; if
                        # it is unavailable, a refusal that carries text is still
                        # a valid answer and an empty one stays unusable.
                        escalated, last_entry_id = await self._maybe_escalate(
                            turn,
                            "refusal",
                            last_entry_id=last_entry_id,
                        )
                        if escalated:
                            _merge_usage(retry_usage, result.usage)
                            continue
                        if not result.text.strip():
                            finish_reason = None
                    if finish_reason is not None:
                        if retry_usage:
                            merged_usage = dict(retry_usage)
                            _merge_usage(merged_usage, result.usage)
                            result = replace(result, usage=merged_usage)
                            retry_usage = {}
                        break

                    logger.warning(
                        "agent completion unusable run_id=%s conversation_id=%s "
                        "step=%d finish_reason=%s completion_tokens=%d "
                        "text_chars=%d tool_calls=%d",
                        run_id,
                        conversation_id,
                        step,
                        result.finish_reason or "-",
                        result.usage.get("completion_tokens", 0),
                        len(result.text),
                        len(result.tool_calls),
                    )
                    if (
                        (result.finish_reason or "").lower() == "length"
                        and self.config.auto_compaction_enabled
                        and not recovery_used
                    ):
                        # Cut off at the output cap after some text: the same
                        # recovery, with the cut-off text as unfinished work.
                        _merge_usage(retry_usage, result.usage)
                        recovery_used = True
                        unfinished = "\n\n".join(
                            part
                            for part in (
                                completion.reasoning or result.reasoning,
                                result.text,
                            )
                            if part.strip()
                        )
                        recovery = self._recovery_for(
                            AiOutputLimitError(reasoning_chars=len(unfinished)),
                            reasoning=unfinished,
                            usage=retry_usage,
                        )
                        yield recovery.retry_event()
                        retry_next_step = True
                        break
                    completion_error: Exception
                    if (result.finish_reason or "").lower() == "length":
                        # Non-recoverable truncation (for example visible text was
                        # already emitted) keeps the actionable output_limit code.
                        completion_error = AgentOutputLimitError()
                    else:
                        completion_error = RuntimeError("truncated or malformed completion")
                    if not isinstance(completion_error, AgentOutputLimitError):
                        escalated, last_entry_id = await self._maybe_escalate(
                            turn,
                            "unusable_completion",
                            last_entry_id=last_entry_id,
                        )
                        if escalated:
                            _merge_usage(retry_usage, result.usage)
                            continue
                    (
                        last_entry_id,
                        provider_code,
                        provider_detail,
                        provider_details,
                    ) = await self._append_provider_failure(
                        turn,
                        last_entry_id,
                        completion_error,
                        step,
                        usage=result.usage,
                        partial_text=result.text,
                        attempts=completion.attempts,
                        finish_reason=result.finish_reason,
                        record=True,
                    )
                    await self._fail_run(
                        turn,
                        last_entry_id,
                        provider_code,
                        provider_detail,
                    )
                    terminal = True
                    yield AgentStreamEvent(
                        "message_end",
                        {
                            "entry_id": last_entry_id,
                            "usage": {},
                            "finish_reason": "error",
                        },
                    )
                    yield AgentStreamEvent(
                        "error",
                        _error_event(provider_code, provider_detail, provider_details),
                    )
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_FAILED},
                    )
                    return

                if retry_next_step:
                    continue
                assert result is not None
                assert finish_reason is not None

                completed_steps += 1
                recovery_used = False
                result = await self._unwrap_tool_calls(result)
                logger.info(
                    "agent step completed run_id=%s conversation_id=%s step=%d "
                    "duration_ms=%d finish_reason=%s text_chars=%d "
                    "tool_calls=%d tool_names=%s prompt_tokens=%d "
                    "completion_tokens=%d total_tokens=%d cached_tokens=%d",
                    run_id,
                    conversation_id,
                    step,
                    int((time.monotonic() - step_started) * 1000),
                    finish_reason,
                    len(result.text),
                    len(result.tool_calls),
                    ",".join(call.name for call in result.tool_calls) or "-",
                    result.usage.get("prompt_tokens", 0),
                    result.usage.get("completion_tokens", 0),
                    result.usage.get("total_tokens", 0),
                    result.usage.get("prompt_cache_hit_tokens", 0),
                )
                assistant_message = _assistant_message(result)
                assistant_data = _assistant_data(
                    result,
                    turn,
                    step,
                    finish_reason,
                    context.cache_prefix_hash,
                    answering=self._answering(),
                    reasoning_ms=completion.reasoning_ms,
                )
                tool_status_record = self._tool_status_record(context, agent_status)
                if tool_status_record is not None:
                    assistant_data["tool_status"] = tool_status_record
                if continued_from is not None:
                    assistant_data[CONTINUED_FROM_KEY] = continued_from
                    continued_from = None
                truncated = finish_reason == "length" and not result.tool_calls
                if truncated:
                    # Cut off at the output limit: a real partial answer, never
                    # stored as if it were complete.
                    assistant_data["truncated"] = True
                try:
                    assistant_entry = await self.repository.append_assistant(
                        conversation_id=conversation_id,
                        run_id=run_id,
                        draft=EntryDraft(
                            kind=KIND_ASSISTANT,
                            messages=[assistant_message],
                            data=assistant_data,
                        ),
                        now=utcnow(),
                        usage=result.usage,
                    )
                except AgentRunNotActiveError:
                    await self._best_effort_cancel(turn, last_entry_id)
                    terminal = True
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_CANCELLED},
                    )
                    return
                last_entry_id = assistant_entry.id
                _merge_usage(total_usage, result.usage)
                yield AgentStreamEvent(
                    "message_end",
                    {
                        "entry_id": assistant_entry.id,
                        "usage": dict(result.usage),
                        "finish_reason": finish_reason,
                    },
                )

                if truncated and not continuation_used:
                    # The answer is kept as it is and continued once, with
                    # an append-only notice in the next request's status.
                    continuation_used = True
                    continued_from = assistant_entry.id
                    pending_retry_notice = render_continuation_notice()
                    yield AgentStreamEvent(
                        "step_retry",
                        {
                            "kind": "continue",
                            "reason": CODE_OUTPUT_LIMIT,
                            "retry": 1,
                            "max_retries": 1,
                            "delay_s": 0,
                            "discarded": False,
                            "provider": {
                                "category": CODE_OUTPUT_LIMIT,
                                "endpoint": self.endpoint_label,
                                "model": self._current_model,
                                "finish_reason": "length",
                            },
                        },
                    )
                    continue
                if not result.tool_calls:
                    await self._complete_run(
                        conversation_id=conversation_id,
                        run_id=run_id,
                        last_entry_id=last_entry_id,
                    )
                    logger.info(
                        "agent run completed run_id=%s conversation_id=%s "
                        "duration_ms=%d steps=%d finish_reason=%s "
                        "last_entry_id=%s",
                        run_id,
                        conversation_id,
                        int((time.monotonic() - loop_started) * 1000),
                        completed_steps,
                        finish_reason,
                        last_entry_id,
                    )
                    terminal = True
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_COMPLETED},
                    )
                    return

                calls = result.tool_calls
                batch_size = len(calls)
                parallel = self.config.parallel_tools_enabled and batch_size > 1
                planned: list[tuple[ChatToolCall, ToolOutcome] | None] = [None] * batch_size
                eligible_indices: list[int] = []
                approval_specs: list[tuple[int, ChatToolCall, dict[str, Any]]] = []
                # Approval-card previews of library changes, by call index.
                file_previews: dict[int, dict[str, Any]] = {}
                backend_approved_indices: set[int] = set()
                auto_approved: dict[int, str] = {}
                batch_plot_titles: set[str] = set()
                for index, call in enumerate(calls):
                    yield AgentStreamEvent(
                        "tool_start",
                        {
                            "entry_id": None,
                            "tool_call_id": call.call_id,
                            "name": call.name,
                            "arguments": display_arguments(call.name, call.arguments),
                            "parallel": parallel,
                            "batch_size": batch_size,
                            "parallel_index": index,
                        },
                    )
                    plot_title = (
                        _plot_title_key(call.arguments) if call.name == "render_plot" else None
                    )
                    if plot_title is not None and (
                        plot_title in rendered_plot_titles or plot_title in batch_plot_titles
                    ):
                        # The same title already rendered in this run. Suppress
                        # the call so the UI cannot show a second identical chart.
                        duplicate_plot_count += 1
                        planned[index] = (
                            call,
                            _duplicate_plot_outcome(call.arguments.get("title")),
                        )
                        continue
                    if plot_title is not None:
                        batch_plot_titles.add(plot_title)
                    plan = await self._plan_call(call)
                    if plan.outcome is not None:
                        planned[index] = (call, plan.outcome)
                        continue
                    if plan.approval is not None:
                        approval_specs.append((index, call, plan.approval))
                        if plan.preview is not None:
                            file_previews[index] = plan.preview
                        continue
                    if plan.approved:
                        # The human gate is disabled for this run snapshot. The
                        # backend authorizes the write itself; a model-supplied
                        # user_confirmed never participates in this decision.
                        backend_approved_indices.add(index)
                    if plan.auto_approved is not None:
                        auto_approved[index] = plan.auto_approved
                    eligible_indices.append(index)

                code_runs: dict[int, CodeRun] = {}
                if eligible_indices:
                    if self.config.parallel_tools_enabled:
                        executed = await self._gather_tools(
                            calls,
                            eligible_indices,
                            backend_approved_indices,
                        )
                    else:
                        executed = []
                        for index in eligible_indices:
                            executed.append(
                                await self._execute_tool(
                                    calls[index],
                                    approved=index in backend_approved_indices,
                                )
                            )
                    for index, outcome in zip(
                        eligible_indices,
                        executed,
                        strict=True,
                    ):
                        if index in auto_approved:
                            outcome = with_auto_approved(outcome, auto_approved[index])
                        code_run = self._code_run_store().pop(calls[index].call_id, None)
                        if code_run is not None:
                            code_runs[index] = code_run
                            if code_run.outcome is None:
                                # It waits for the person: no result yet.
                                continue
                        planned[index] = (calls[index], outcome)

                for planned_outcome in planned:
                    if planned_outcome is None:
                        continue
                    planned_call, planned_result = planned_outcome
                    if planned_call.name != "render_plot":
                        continue
                    plot_title = _plot_title_key(planned_call.arguments)
                    if plot_title is not None and _is_rendered_plot(planned_result):
                        rendered_plot_titles.add(plot_title)

                # Every stored result of this step in source order: a program's
                # nested calls first, then each call's own result.
                step_results = _step_results(planned, code_runs)
                suspended_runs = [
                    (index, code_run)
                    for index, code_run in sorted(code_runs.items())
                    if code_run.state is not None
                ]

                if approval_specs or suspended_runs:
                    # Batch rule: every non-confirmation call runs normally;
                    # each valid confirmation call (or a program waiting on
                    # one) becomes a pending approval in assistant call order.
                    # No result is invented for a pending call. Resolutions
                    # follow call order, and the context places every result
                    # next to its call.
                    common_state: dict[str, Any] = {
                        "step": step,
                        "total_usage": dict(total_usage),
                        "assistant_entry_id": assistant_entry.id,
                        "batch_size": batch_size,
                        "parallel": parallel,
                    }
                    approval_drafts = sorted(
                        [
                            (
                                index,
                                ApprovalDraft(
                                    tool_call_id=call.call_id,
                                    tool_name=call.name,
                                    arguments=arguments,
                                    preview=file_previews.get(index)
                                    or _approval_preview(call.name, arguments),
                                    resume_state={**common_state, "parallel_index": index},
                                ),
                            )
                            for index, call, arguments in approval_specs
                        ]
                        + [
                            (index, _code_approval_draft(code_run, common_state, index))
                            for index, code_run in suspended_runs
                        ],
                        key=lambda item: item[0],
                    )
                    try:
                        result_entries, approvals = await self.repository.pause_run_with_approvals(
                            conversation_id=conversation_id,
                            run_id=run_id,
                            result_drafts=[item.draft for item in step_results],
                            approval_drafts=[draft for _index, draft in approval_drafts],
                            last_entry_id=last_entry_id,
                            now=utcnow(),
                        )
                    except AgentRunNotActiveError:
                        await self._best_effort_cancel(turn, last_entry_id)
                        terminal = True
                        yield AgentStreamEvent(
                            "run_end",
                            {"run_id": run_id, "status": RUN_CANCELLED},
                        )
                        return
                    if result_entries:
                        last_entry_id = result_entries[-1].id
                    for event in _step_result_events(
                        step_results,
                        result_entries,
                        parallel=parallel,
                        batch_size=batch_size,
                    ):
                        yield event
                    for approval in approvals:
                        yield _approval_required_event(_approval_schema(approval))
                    logger.info(
                        "agent run waiting run_id=%s conversation_id=%s "
                        "duration_ms=%d steps=%d approvals=%d last_entry_id=%s",
                        run_id,
                        conversation_id,
                        int((time.monotonic() - loop_started) * 1000),
                        completed_steps,
                        len(approvals),
                        last_entry_id,
                    )
                    terminal = True
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_WAITING},
                    )
                    return

                # Each executed outcome was already clipped to the per-result
                # cap by the tool registry. Calls over the per-turn call limit
                # carry a small synthetic limit outcome; no result is dropped
                # or summarized with a second model call.
                outcomes = _planned_outcomes(calls, planned)

                try:
                    result_entries = await self.repository.append_tool_results(
                        conversation_id=conversation_id,
                        run_id=run_id,
                        drafts=[item.draft for item in step_results],
                        now=utcnow(),
                    )
                except AgentRunNotActiveError:
                    await self._best_effort_cancel(turn, last_entry_id)
                    terminal = True
                    yield AgentStreamEvent(
                        "run_end",
                        {"run_id": run_id, "status": RUN_CANCELLED},
                    )
                    return
                last_entry_id = result_entries[-1].id if result_entries else last_entry_id
                for event in _step_result_events(
                    step_results,
                    result_entries,
                    parallel=parallel,
                    batch_size=batch_size,
                ):
                    yield event

                for _call, outcome in outcomes:
                    if outcome.error_code in _INVALID_ARGUMENT_ERROR_CODES:
                        invalid_arguments_streak += 1
                    else:
                        invalid_arguments_streak = 0

                if invalid_arguments_streak >= _INVALID_ARGUMENTS_TEXT_ONLY_THRESHOLD:
                    # One same-endpoint escalation is preferred over removing
                    # tools; a successful arguments escalation resets the streak.
                    escalated, last_entry_id = await self._maybe_escalate(
                        turn,
                        "invalid_tool_arguments",
                        last_entry_id=last_entry_id,
                    )
                    if escalated:
                        invalid_arguments_streak = 0
                        continue
                    # The same invalid call survived the retry notice, so offer
                    # no tools for one call and let the model answer in text.
                    # Rebuild the context first so the final call sees the tool
                    # results appended above, not the pre-step snapshot.
                    try:
                        context = await self._context_for_step(
                            conversation_id,
                            run_id,
                            last_entry_id,
                        )
                    except AgentRunNotActiveError:
                        terminal = True
                        yield AgentStreamEvent(
                            "run_end",
                            {"run_id": run_id, "status": RUN_CANCELLED},
                        )
                        return
                    async for event in self._stream_text_only_answer(
                        turn,
                        context,
                        last_entry_id,
                        step=step,
                    ):
                        yield event
                    terminal = True
                    return
                if invalid_arguments_streak >= _INVALID_ARGUMENTS_NOTICE_THRESHOLD:
                    pending_retry_notice = render_invalid_arguments_notice()

                if duplicate_plot_count >= 2:
                    # Loop breaker: the model received one duplicate notice and
                    # still repeated the call, so answer in text and stop.
                    async for event in self._stream_assistant_text(
                        turn,
                        last_entry_id,
                        text=DUPLICATE_PLOT_STOP_TEXT,
                        step=step,
                        usage={},
                        cache_prefix_hash=context.cache_prefix_hash,
                        emit_message_start=True,
                        reasoning=completion.reasoning,
                    ):
                        yield event
                    terminal = True
                    return

        except asyncio.CancelledError:
            last_entry_id = _settled_entry_id(last_entry_id, compaction)
            await self._best_effort_cancel(turn, last_entry_id)
            terminal = True
            raise
        except Exception:
            logger.exception("Agent run %s failed", run_id)
            last_entry_id = _settled_entry_id(last_entry_id, compaction)
            await self._best_effort_fail(
                turn,
                last_entry_id,
                "internal_error",
                "The agent run failed.",
            )
            terminal = True
            yield AgentStreamEvent(
                "error",
                {"code": "internal_error", "detail": "The agent run failed."},
            )
            yield AgentStreamEvent(
                "run_end",
                {"run_id": run_id, "status": RUN_FAILED},
            )
        finally:
            if not terminal:
                await self._best_effort_cancel(turn, _settled_entry_id(last_entry_id, compaction))

    async def collect_turn(self, turn: AgentTurnState) -> AgentTurnResultSchema:
        """Consume a turn and return its completed durable state as JSON."""
        async for _event in self.stream_turn(turn):
            pass
        run = await self.repository.get_run(turn.run.id)
        if run is None:
            raise AgentRunNotFoundError(turn.run.id)
        rows = await self.repository.list_run_entries(run.id)
        entries = [_entry_schema(row) for row in rows]
        if not any(entry.id == turn.user_entry.id for entry in entries):
            entries.insert(0, turn.user_entry)
        # The compaction turn is the agent writing to itself, not the answer.
        answer_entries = [entry for entry in entries if not _in_compaction_turn(entry)]
        assistant_entries = [entry for entry in answer_entries if entry.kind == KIND_ASSISTANT]
        tool_results = [entry for entry in answer_entries if entry.kind == KIND_TOOL_RESULT]
        pending = await self.repository.list_pending_approvals(run.id)
        return AgentTurnResultSchema(
            run=_run_schema(run),
            user_entry=turn.user_entry,
            entries=entries,
            assistant_entry=assistant_entries[-1] if assistant_entries else None,
            tool_results=tool_results,
            answer=_answer_text(assistant_entries),
            usage=_usage_from_entries(entries),
            error_code=run.error_code,
            error_detail=run.error_detail,
            pending_approvals=[_approval_schema(item) for item in pending],
        )

    async def list_approvals(
        self,
        conversation_id: int,
        *,
        status: str | None,
    ) -> list[AgentApprovalSchema]:
        """Return durable approvals for one conversation, oldest first."""
        conversation = await self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise AgentConversationNotFoundError(conversation_id)
        rows = await self.repository.list_approvals(
            conversation_id,
            status=status,
        )
        return [_approval_schema(row) for row in rows]

    async def resolve_approval(
        self,
        approval_id: int,
        *,
        approved: bool,
        grants: Sequence[str] | None = None,
    ) -> AgentApprovalTurn:
        """Resolve exactly one pending approval and prepare its resumed loop.

        The approval row is claimed before the write executes, so a duplicate or
        concurrent resolution can never double-write. A rejected write appends a
        clear error tool result and resumes without touching memory.

        ``grants`` are the Google actions the person ticked on a schedule
        request's card; they are refused (``400``) for any other approval or a
        rejection, and omitted they grant everything the request asked for.
        """
        approval = await self.repository.get_approval(approval_id)
        if approval is None:
            raise AgentApprovalNotFoundError(approval_id)
        if grants is not None and (not approved or approval.tool_name != SCHEDULE_TOOL_NAME):
            raise AgentApprovalGrantsInvalidError()
        conversation_row = await self.repository.get_conversation(approval.conversation_id)
        if conversation_row is None:
            raise AgentConversationNotFoundError(approval.conversation_id)
        if conversation_row.status != "active":
            raise AgentConversationArchivedError(approval.conversation_id)

        claimed, run, conversation = await self.repository.claim_approval(
            approval_id=approval_id,
            approved=approved,
            now=utcnow(),
        )
        call = ChatToolCall(
            call_id=claimed.tool_call_id,
            name=claimed.tool_name,
            arguments=claimed.arguments,
            raw_arguments=json.dumps(
                claimed.arguments,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
        # A paused run_code program: the row asks about one of its nested
        # calls, whose own id the result and the card carry.
        code_state = CodeRunState.from_data(claimed.resume_state.get(STATE_KEY))
        if code_state is not None:
            call = replace(call, call_id=code_state.waiting.call_id)
        if approved:
            # Tools are always the latest: the approved call runs the current
            # tool; only an approval stored before file ids existed (its card
            # has no tools_version) keeps its by-path form (legacy_path).
            # A library change runs only if it still covers what its card
            # showed (the fingerprint the dry run stored in the preview).
            fingerprint = _approved_fingerprint(claimed.tool_name, claimed.preview)
            extra: dict[str, Any] = (
                {"expected_fingerprint": fingerprint} if fingerprint is not None else {}
            )
            if _approved_before_file_ids(claimed.tool_name, claimed.preview):
                extra["legacy_path"] = True
            if claimed.tool_name == SCHEDULE_TOOL_NAME and grants is not None:
                extra["schedule_grants"] = normalize_grants(list(grants))
            outcome = await self.tool_registry.execute(
                call.name,
                call.arguments,
                call_id=call.call_id,
                max_chars=self.config.tool_result_max_chars(self._chars_per_token()),
                approved=True,
                plot_limits=self._plot_limits(),
                companion=CompanionTurnContext(
                    conversation_id=approval.conversation_id,
                    run_id=run.id,
                ),
                **extra,
            )
        else:
            outcome = _rejection_outcome(call.name, approval_id)

        follow_up: ApprovalDraft | None = None
        if code_state is None:
            results = [
                _StepResult(
                    call=call, outcome=outcome, draft=_tool_result_draft(call, outcome), index=0
                )
            ]
        else:
            results, follow_up = await self._continue_program(
                claimed,
                code_state,
                call,
                outcome,
                approved=approved,
                run_id=run.id,
                last_entry_id=run.last_entry_id,
            )
        entries, run, conversation, remaining = await self.repository.record_approval_results(
            approval_id=approval_id,
            drafts=[item.draft for item in results],
            follow_up=follow_up,
            now=utcnow(),
        )
        steps = tuple(
            _ResolvedStep(
                call=item.call,
                outcome=item.outcome,
                entry=_entry_schema(entry),
                parent_call_id=item.parent_call_id,
            )
            for item, entry in zip(results, entries, strict=True)
        )
        tool_entry = entries[0]
        call, outcome = steps[0].call, steps[0].outcome
        user_entry = await self.repository.get_entry(run.user_entry_id)
        if user_entry is None:
            raise AgentRunNotFoundError(run.id)
        latest = await self.repository.get_approval(approval_id)
        if latest is None:
            raise AgentApprovalNotFoundError(approval_id)

        resume_state = dict(claimed.resume_state)
        return AgentApprovalTurn(
            turn=AgentTurnState(
                conversation=_conversation_schema(conversation),
                run=_run_schema(run),
                user_entry=_entry_schema(user_entry),
                cutoff_entry_id=run.last_entry_id or tool_entry.id,
                page_context_entry_id=None,
            ),
            approval=_approval_schema(latest),
            call=call,
            outcome=outcome,
            tool_entry=_entry_schema(tool_entry),
            remaining=[_approval_schema(item) for item in remaining],
            resume_state=resume_state,
            steps=steps if code_state is not None else (),
        )

    async def _continue_program(
        self,
        claimed: AgentApprovalModel,
        state: CodeRunState,
        call: ChatToolCall,
        outcome: ToolOutcome,
        *,
        approved: bool,
        run_id: int,
        last_entry_id: int | None,
    ) -> tuple[list["_StepResult"], ApprovalDraft | None]:
        """Continue a paused program with the person's decision.

        The dump is restored in a fresh sandbox and the waiting call resumed
        with the tool's result (approved) or a ``PermissionError`` (rejected).
        The program runs on like any run: its later calls are planned and run
        with the run's current tools, and it either ends (its ``run_code``
        result is stored after the nested steps) or waits on another call,
        which becomes the follow-up approval in the same place.
        """
        conversation_id = claimed.conversation_id
        # The state a run sets up at its start, for the program's later calls.
        self._companion_turn = CompanionTurnContext(conversation_id=conversation_id, run_id=run_id)
        self._plan_run_id = run_id
        self._companion_active = await self._current_companion_active(conversation_id)
        if last_entry_id is not None:
            await self._offered_tools_only(
                await self._context(conversation_id, last_entry_id, keep_plot_run_id=run_id),
                run_id,
            )
        parent = ChatToolCall(
            call_id=state.call_id,
            name=RUN_CODE_NAME,
            arguments={"code": state.code},
            raw_arguments=json.dumps({"code": state.code}, ensure_ascii=False),
        )
        host = CodeModeHost(
            self._code_port(state.share),
            parent=parent,
            limits=self.code_limits,
            share=state.share,
            allow_approval=True,
            host_calls=state.host_calls,
            ordinal=state.ordinal,
            deferred=state.deferred,
            image_ref=state.image_ref,
            images_omitted=state.images_omitted,
        )
        decided = host.take_image(outcome)
        answer: HostAnswer = nested_answer(state.waiting.tool_id, outcome, rejected=not approved)
        started = time.perf_counter()
        snapshot = claimed.sandbox_snapshot
        if snapshot is None or self.code_sandbox is None:
            sandboxed = SandboxOutcome(
                status="error",
                output=state.output,
                output_truncated=state.output_truncated,
                error_kind="crashed",
                error="The paused program could not be restored; run it again.",
            )
        else:
            sandboxed = await self.code_sandbox.resume(
                snapshot,
                {state.waiting.sandbox_call_id: answer},
                [
                    SandboxCall(call_id=item.sandbox_call_id, function=CALL_TOOL_FUNCTION)
                    for item in state.deferred
                ],
                output=state.output,
                output_truncated=state.output_truncated,
                host=host,
                limits=self.code_limits,
            )
        code_run = finish(
            host,
            sandboxed,
            code=state.code,
            started=started,
            elapsed_ms=state.elapsed_ms,
            max_chars=self.config.tool_result_max_chars(self._chars_per_token(), share=state.share),
        )
        index = _resume_index(claimed.resume_state)
        results = [
            _StepResult(
                call=call,
                outcome=decided,
                draft=_nested_draft(parent, NestedCall(call=call, outcome=decided, ordinal=0)),
                index=index,
                parent_call_id=parent.call_id,
            ),
            *_step_results(
                [(parent, code_run.outcome)] if code_run.outcome is not None else [None],
                {0: code_run},
            ),
        ]
        results = [replace(item, index=index) for item in results]
        follow_up = None
        if code_run.state is not None:
            common = {key: value for key, value in claimed.resume_state.items() if key != STATE_KEY}
            follow_up = _code_approval_draft(code_run, common, index)
        logger.info(
            "agent run_code resumed call_id=%s approved=%s status=%s nested=%d waiting=%s",
            parent.call_id,
            approved,
            code_run.outcome.status if code_run.outcome is not None else "waiting",
            len(code_run.nested),
            follow_up is not None,
        )
        return results, follow_up

    async def stream_approval(
        self,
        approval_turn: AgentApprovalTurn,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Stream the resolution and, when no approvals remain, the resume."""
        run_id = approval_turn.turn.run.id
        yield AgentStreamEvent(
            "run_start",
            {
                "run_id": run_id,
                "user_entry_id": approval_turn.turn.user_entry.id,
                "page_context_entry_id": None,
                "page_context_attached": False,
                "resumed": True,
            },
        )
        if approval_turn.steps:
            for resolved in approval_turn.steps:
                if resolved.parent_call_id is not None:
                    yield _tool_start_event(
                        resolved.call, resolved.entry.id, resolved.parent_call_id
                    )
                yield _tool_end_event(
                    resolved.call,
                    resolved.outcome,
                    resolved.entry.id,
                    parent_call_id=resolved.parent_call_id,
                )
        else:
            yield _tool_end_event(
                approval_turn.call,
                approval_turn.outcome,
                approval_turn.tool_entry.id,
            )
        if approval_turn.remaining:
            for approval in approval_turn.remaining:
                yield _approval_required_event(approval)
            yield AgentStreamEvent(
                "run_end",
                {"run_id": run_id, "status": RUN_WAITING},
            )
            return

        start_step = int(approval_turn.resume_state.get("step", 0)) + 1
        usage = approval_turn.resume_state.get("total_usage")
        total_usage = (
            {str(key): int(value) for key, value in usage.items()}
            if isinstance(usage, dict)
            else {}
        )
        async for event in self._run_loop(
            approval_turn.turn,
            start_step=start_step,
            total_usage=total_usage,
            last_entry_id=approval_turn.turn.cutoff_entry_id,
            resumed=True,
            emit_start=False,
        ):
            yield event

    async def collect_approval(
        self,
        approval_turn: AgentApprovalTurn,
    ) -> AgentTurnResultSchema:
        """Consume an approval resolution and return the final durable turn."""
        async for _event in self.stream_approval(approval_turn):
            pass
        return await self.collect_turn(approval_turn.turn)

    def _plot_limits(self) -> PlotLimits:
        """Return the snapshot's render_plot budgets for one tool call."""
        return PlotLimits(
            max_points=self.config.max_plot_points,
            max_bytes=self.config.max_plot_bytes,
            max_nodes=self.config.max_plot_nodes,
        )

    async def _execute_tool(
        self,
        call: ChatToolCall,
        *,
        approved: bool = False,
        share: int = 1,
        allow_approval: bool = True,
    ) -> ToolOutcome:
        """Execute one call with its share of the step's tool-result budget.

        ``approved`` is true only when the backend itself authorized a
        confirmation-required write for this snapshot; it never comes from the
        model's tool arguments. ``share`` is the number of calls of the step's
        batch: together they may use one step's budget.

        A ``run_code`` call runs its program; the whole run (its nested steps,
        or the pause while it waits for the person) is kept in
        ``_code_runs`` for the caller, and a paused one returns a placeholder.
        ``allow_approval`` is false where nobody can be asked (the compaction
        turn): a nested call that needs approval fails instead.
        """
        if call.name == RUN_CODE_NAME:
            code_run = await self._run_code(call, share=share, allow_approval=allow_approval)
            self._code_run_store()[call.call_id] = code_run
            return code_run.outcome or ToolOutcome(content="", data={}, status="waiting")
        started = time.monotonic()
        argument_keys = ",".join(sorted(call.arguments)) or "-"
        logger.info(
            "agent tool started tool=%s call_id=%s approved=%s "
            "parse_error=%s argument_keys=%s argument_chars=%d",
            call.name,
            call.call_id,
            approved,
            call.parse_error is not None,
            argument_keys,
            len(call.raw_arguments),
        )
        try:
            searched = await self._tool_search_outcome(call)
            max_chars = self.config.tool_result_max_chars(self._chars_per_token(), share=share)
            if searched is not None:
                outcome = _bounded_outcome(searched, max_chars)
            else:
                outcome = await self.tool_registry.execute(
                    call.name,
                    call.arguments,
                    call_id=call.call_id,
                    max_chars=max_chars,
                    parse_error=call.parse_error,
                    approved=approved,
                    plot_limits=self._plot_limits(),
                    companion=self._companion_turn,
                    vision_enabled=self._vision_enabled(),
                )
        except Exception:
            logger.exception(
                "agent tool crashed tool=%s call_id=%s duration_ms=%d",
                call.name,
                call.call_id,
                int((time.monotonic() - started) * 1000),
            )
            raise
        outcome = self._with_parameters_hint(call, outcome)
        logger.info(
            "agent tool completed tool=%s call_id=%s status=%s "
            "error_code=%s duration_ms=%d result_chars=%d",
            call.name,
            call.call_id,
            outcome.status,
            outcome.error_code or "-",
            int((time.monotonic() - started) * 1000),
            len(outcome.content),
        )
        return outcome

    def _code_run_store(self) -> dict[str, CodeRun]:
        store: dict[str, CodeRun] = self.__dict__.setdefault("_code_runs", {})
        return store

    def _code_port(self, share: int) -> CodeModePort:
        """The service paths a program's host functions take.

        Nested calls run at most ``max_parallel_tools`` at a time (one when
        parallel tools are off), however many the program gathers.
        """
        width = self.config.max_parallel_tools if self.config.parallel_tools_enabled else 1
        semaphore = asyncio.Semaphore(max(1, width))

        async def search(query: str, limit: int) -> Any:
            return await self.tool_search.ranked(query, self._searchable_definitions, limit=limit)

        async def describe(ids: Sequence[str]) -> list[dict[str, Any]]:
            return await self.tool_search.describe(ids, self._searchable_definitions)

        async def resolve(tool_id: str, arguments: Any) -> Unwrapped:
            return await self.tool_search.unwrap(
                {"id": tool_id, "arguments": arguments},
                parse_error=None,
                definitions=self._searchable_definitions,
            )

        async def execute(call: ChatToolCall, approved: bool, call_share: int) -> ToolOutcome:
            async with semaphore:
                return await self._execute_tool(call, approved=approved, share=call_share)

        return CodeModePort(
            search=search,
            describe=describe,
            resolve=resolve,
            plan=self._plan_call,
            execute=execute,
            unapprovable=_compaction_approval_outcome,
            search_limit=self.tool_search.max_results,
        )

    async def _run_code(
        self,
        call: ChatToolCall,
        *,
        share: int,
        allow_approval: bool,
    ) -> CodeRun:
        """Run one ``run_code`` program until it ends or waits for the person."""
        max_chars = self.code_limits.max_code_chars
        code = code_argument(call.arguments, call.parse_error, max_chars)
        if code is None:
            return CodeRun(
                call=call, outcome=invalid_code_outcome(invalid_code_argument(max_chars))
            )
        started = time.perf_counter()
        host = CodeModeHost(
            self._code_port(share),
            parent=call,
            limits=self.code_limits,
            share=share,
            allow_approval=allow_approval,
        )
        sandboxed = await run_program(self.code_sandbox, host, code)
        code_run = finish(
            host,
            sandboxed,
            code=code,
            started=started,
            elapsed_ms=0,
            max_chars=self.config.tool_result_max_chars(self._chars_per_token(), share=share),
        )
        logger.info(
            "agent run_code finished call_id=%s status=%s error_code=%s tool_calls=%d "
            "nested=%d waiting=%s duration_ms=%d",
            call.call_id,
            code_run.outcome.status if code_run.outcome is not None else "waiting",
            (code_run.outcome.error_code if code_run.outcome is not None else None) or "-",
            host.host_calls,
            len(code_run.nested),
            code_run.state is not None,
            int((time.perf_counter() - started) * 1000),
        )
        return code_run

    async def _gather_tools(
        self,
        calls: list[ChatToolCall],
        indices: list[int],
        approved_indices: set[int],
    ) -> list[ToolOutcome]:
        """Run eligible calls concurrently, bounded by max_parallel_tools.

        ``asyncio.gather`` returns results in input order, so the persisted tool
        results (and their tool_end events) stay deterministic.
        """
        semaphore = asyncio.Semaphore(self.config.max_parallel_tools)

        async def run(index: int) -> ToolOutcome:
            async with semaphore:
                return await self._execute_tool(
                    calls[index],
                    approved=index in approved_indices,
                    share=len(indices),
                )

        return list(await asyncio.gather(*(run(index) for index in indices)))

    async def _completion_events(
        self,
        context: ProviderContext,
        model: str,
        outcome: _CompletionOutcome,
        *,
        run_id: int,
        step: int,
        agent_status: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Run one provider call and yield its transport-only stream events.

        The provider's streamed output arrives through a ``ChatStreamListener``
        and becomes ``message_delta``, ``reasoning_delta``, and
        ``tool_call_delta`` events (``call_index``, ``name``,
        ``arguments_delta``: a raw JSON fragment of a tool call's arguments,
        display only). None of them is stored; a tool call still runs only
        from the result's complete, validated arguments.

        ``agent_status`` is the provider-only status feedback block. It is
        always the single last message, after the frozen system prefix and every
        replayed context message, so the cached prefix and the tool-call
        adjacency stay byte-identical. ``tools`` overrides the context's tool
        list for the bounded text-only loop breaker; ``None`` sends the normal
        snapshot.

        A retryable upstream failure is retried automatically, up to three
        times one second apart, even when part of the reply has already
        streamed. The
        partial step is never stored (entries are appended only after a
        result), so before each retry the partial text and reasoning are
        dropped here and a ``step_retry`` event tells the client to clear
        them. A non-retryable failure, or the last attempt's, is returned.
        """
        queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
        with self._step_timer.phase("request"):
            provider_messages = _provider_messages(context, agent_status)
        provider_tools = context.tools if tools is None else tools
        self._log_step_phases(run_id, step, provider_messages)
        max_attempts = _PROVIDER_MAX_RETRIES + 1

        async def run() -> None:
            for attempt in range(1, max_attempts + 1):
                emitted = False
                # Each attempt streams from a clean start, so a copied speaker
                # label or <reply> wrapper is held back and never reaches the UI.
                attribution = SpeakerAttributionFilter()

                async def emit_text(text: str) -> None:
                    nonlocal emitted
                    if not text:
                        return
                    emitted = True
                    outcome.close_reasoning()
                    outcome.text += text
                    await queue.put(("delta", text))

                async def emit_reasoning(delta: str) -> None:
                    nonlocal emitted
                    emitted = True
                    outcome.open_reasoning()
                    outcome.reasoning += delta
                    await queue.put(("reasoning", delta))

                async def emit_tool_call(delta: ToolCallDelta) -> None:
                    # Display only: never stored, and the call still runs
                    # from the result's complete, validated arguments.
                    nonlocal emitted
                    emitted = True
                    await queue.put(
                        (
                            "tool_call_delta",
                            {
                                "call_index": delta.index,
                                "name": delta.name,
                                "arguments_delta": delta.arguments,
                            },
                        )
                    )

                async def on_text(
                    delta: str,
                    attribution: SpeakerAttributionFilter = attribution,
                ) -> None:
                    await emit_text(attribution.feed(delta))

                listener = CallbackStreamListener(
                    on_text=on_text,
                    on_reasoning=emit_reasoning,
                    on_tool_call_delta=emit_tool_call,
                )
                attempt_started = time.monotonic()
                try:
                    result = await self.chat_generator.complete_chat(
                        provider_messages,
                        provider_tools,
                        model=model,
                        stream=True,
                        listener=listener,
                    )
                except AiProviderError as exc:
                    duration_ms = int((time.monotonic() - attempt_started) * 1000)
                    if is_transient(exc) and attempt < max_attempts:
                        delay = retry_delay(exc)
                        # The partial step is discarded, never stored.
                        outcome.text = ""
                        outcome.reasoning = ""
                        outcome.reasoning_ms = 0
                        outcome.reasoning_since = None
                        details = provider_error_details(
                            exc,
                            endpoint=self.endpoint_label,
                            model=model,
                            attempt=attempt,
                            max_attempts=max_attempts,
                        )
                        await queue.put(
                            (
                                "retry",
                                {
                                    "kind": "reconnect",
                                    "reason": details["category"],
                                    "retry": attempt,
                                    "max_retries": max_attempts - 1,
                                    "delay_s": delay,
                                    "discarded": emitted,
                                    "provider": details,
                                },
                            )
                        )
                        # The retried request tells the agent what failed, in
                        # the provider's words. Only the trailing, never
                        # stored status message changes; the replayed prefix
                        # stays byte-identical.
                        provider_messages[-1] = {
                            "role": "system",
                            "content": (
                                f"{agent_status}\n"
                                f"{render_provider_error_notice(details, retried=True)}"
                            ),
                        }
                        logger.warning(
                            "provider call retry scheduled run_id=%s step=%s "
                            "provider=deepseek model=%s attempt=%d "
                            "max_attempts=%d delay_s=%s duration_ms=%d "
                            "status=%s request_id=%s error_code=%s "
                            "error_message=%r streamed=%s",
                            run_id,
                            step,
                            model or "-",
                            attempt,
                            max_attempts,
                            delay,
                            duration_ms,
                            exc.status_code,
                            exc.provider_request_id or "-",
                            exc.provider_error_code or "-",
                            redact(str(exc), None),
                            emitted,
                        )
                        await asyncio.sleep(delay)
                        continue
                    logger.warning(
                        "provider call failed run_id=%s step=%s "
                        "provider=deepseek model=%s attempt=%d max_attempts=%d "
                        "streamed_text=%s duration_ms=%d status=%s "
                        "request_id=%s error_type=%s error_code=%s "
                        "error_message=%r",
                        run_id,
                        step,
                        model or "-",
                        attempt,
                        max_attempts,
                        emitted,
                        duration_ms,
                        exc.status_code,
                        exc.provider_request_id or "-",
                        type(exc).__name__,
                        exc.provider_error_code or "-",
                        redact(str(exc), None),
                        exc_info=(type(exc), exc, exc.__traceback__),
                    )
                    await emit_text(attribution.flush())
                    outcome.close_reasoning()
                    outcome.attempts = attempt
                    await queue.put(("error", exc))
                    return
                except Exception as exc:
                    logger.exception(
                        "provider call failed run_id=%s step=%s "
                        "provider=deepseek model=%s attempt=%d max_attempts=%d "
                        "streamed_text=%s duration_ms=%d error_type=%s",
                        run_id,
                        step,
                        model or "-",
                        attempt,
                        max_attempts,
                        emitted,
                        int((time.monotonic() - attempt_started) * 1000),
                        type(exc).__name__,
                    )
                    await emit_text(attribution.flush())
                    outcome.close_reasoning()
                    await queue.put(("error", exc))
                    return
                logger.info(
                    "provider call succeeded run_id=%s step=%s "
                    "provider=deepseek model=%s attempt=%d duration_ms=%d "
                    "finish_reason=%s text_chars=%d tool_calls=%d",
                    run_id,
                    step,
                    model or "-",
                    attempt,
                    int((time.monotonic() - attempt_started) * 1000),
                    result.finish_reason,
                    len(result.text),
                    len(result.tool_calls),
                )
                await emit_text(attribution.flush())
                outcome.close_reasoning()
                cleaned = strip_speaker_attribution(result.text)
                if cleaned != result.text:
                    result = replace(result, text=cleaned)
                await queue.put(("result", result))
                return

        task = asyncio.create_task(run())
        try:
            while True:
                kind, payload = await queue.get()
                if kind == "delta":
                    yield AgentStreamEvent(
                        "message_delta",
                        {"entry_id": None, "delta": payload},
                    )
                    continue
                if kind == "reasoning":
                    yield AgentStreamEvent(
                        "reasoning_delta",
                        {"entry_id": None, "delta": payload},
                    )
                    continue
                if kind == "tool_call_delta":
                    yield AgentStreamEvent(
                        "tool_call_delta",
                        dict(payload) if isinstance(payload, dict) else {},
                    )
                    continue
                if kind == "retry":
                    yield AgentStreamEvent(
                        "step_retry",
                        dict(payload) if isinstance(payload, dict) else {},
                    )
                    continue
                if kind == "result":
                    outcome.result = payload if isinstance(payload, ChatResult) else None
                    if outcome.result is None:
                        outcome.error = RuntimeError("provider returned an invalid result")
                    elif outcome.result.reasoning and not outcome.reasoning:
                        # A provider may report reasoning only in the final
                        # result (no streamed deltas). Keep it without inventing
                        # a duplicate stream.
                        outcome.reasoning = outcome.result.reasoning
                    return
                outcome.error = (
                    payload if isinstance(payload, Exception) else RuntimeError("provider")
                )
                return
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def _tool_status_fields(self, context: ProviderContext) -> dict[str, Any]:
        """Return how the withheld tools are reported in this conversation's status.

        A conversation whose frozen guide explains ``<tool_status>``
        (``archive-agent-v32`` on) gets the compact child; an earlier one keeps
        the legacy ``unavailable_tool_names`` attribute.
        """
        withheld = getattr(self, "_withheld", ())
        if tool_status_explained(context.prompt_version):
            return {
                "tool_status": render_tool_status(
                    withheld,
                    getattr(self, "_catalog_tool_names", frozenset()),
                )
            }
        return {"unavailable_tool_names": tuple(tool.name for tool in withheld)}

    def _tool_status_record(
        self,
        context: ProviderContext,
        agent_status: str,
    ) -> dict[str, Any] | None:
        """Return the UI-only record of the withheld-tool report sent this step.

        It is stored on the assistant entry as ``data.tool_status`` so the person
        can review exactly what the model was told: the injected element (or
        legacy attribute) verbatim, the whole trailing status block, and each
        withheld tool with its group and reason. ``data`` never reaches the
        provider. ``None`` when nothing was withheld, or when the report is not
        in the block that was actually sent.
        """
        withheld: tuple[WithheldTool, ...] = getattr(self, "_withheld", ())
        if not withheld:
            return None
        fields = self._tool_status_fields(context)
        if "tool_status" in fields:
            injected = fields["tool_status"]
            report_format = "tool_status"
        else:
            injected = unavailable_tool_names_attribute(fields["unavailable_tool_names"])
            report_format = "unavailable_tool_names"
        if not injected or injected not in agent_status:
            return None
        return {
            "format": report_format,
            "injected": injected,
            "agent_status": agent_status,
            "withheld": [
                {"tool": tool.name, "group": tool.group, "reason": tool.reason} for tool in withheld
            ],
        }

    def _agent_status_message(
        self,
        context: ProviderContext,
        *,
        retry_notice: str | None,
        measure: ContextMeasure | None = None,
    ) -> str:
        """Render the provider-only status message for this exact request.

        ``context_used`` covers the complete ordered request assembled by
        ``_provider_messages``: the frozen system message, every replayed context
        message in entry order, and this trailing block. With a ``measure`` of
        the same transcript that rests on a provider baseline or an official
        count (the compaction trigger's number, referenced images included at
        their pixel-area charge), the total is that measure plus this block's
        own estimate; the baseline already holds the previous call's block, so
        this errs high by about one block.
        Otherwise the whole request is estimated with the catalog
        chars-per-token ratio and raw base64 image payloads stripped, as the
        trigger's own fallback does. Either way it is reported as an
        estimate. The limit is the model's own context window from the catalog
        (omitted for an unknown model); the archive sets no per-request limit
        of its own.

        Because the block renders its own estimate, its digit count can change
        the total. A bounded fixed-point loop re-estimates after each render
        until the number stops moving. Rendering never calls a provider or a
        tokenizer; the measure is taken before.
        """
        chars_per_token = self._chars_per_token()
        spec = spec_for(self._current_model) if self._current_model else None
        limit = spec.context_window_tokens if spec is not None else None
        # The agent is asked for its handoff note at the trigger, not at the
        # threshold, so that is the point the block counts down to.
        compaction_at = self.config.compaction_trigger_tokens
        measured_base: int | None = None
        if measure is not None and measure.measured:
            measured_base = measure.tokens
            total = measured_base
        else:
            total = estimate_provider_context_tokens(
                context,
                strip_image_data=True,
                chars_per_token=chars_per_token,
            )

        def render(used: int) -> str:
            return render_agent_status(
                AgentStatus(
                    tool_result_text_max_chars=self.config.tool_result_max_chars(chars_per_token),
                    parallel_tool_results_text_max_chars_total=(
                        self.config.tool_result_max_chars(chars_per_token)
                        if self.config.parallel_tools_enabled and self.config.max_parallel_tools > 1
                        else None
                    ),
                    user_viewed_app_page_text_max_chars=self.config.max_page_context_chars,
                    reply_output_max_tokens=self.chat_generator.max_output_tokens,
                    retry_notice=retry_notice,
                    context_window_used_estimated_tokens=used,
                    context_window_limit_tokens=limit,
                    context_window_remaining_tokens=(
                        max(0, limit - used) if limit is not None else None
                    ),
                    auto_compaction_threshold_tokens=compaction_at,
                    tokens_until_auto_compaction=max(0, compaction_at - used),
                    **self._tool_status_fields(context),
                    speaker_rule=SPEAKER_RULE if context.labeled_speakers else None,
                    relationship=getattr(self, "_relationship", None),
                )
            )

        block = render(total)
        for _ in range(_AGENT_STATUS_ESTIMATE_ATTEMPTS):
            if measured_base is not None:
                with_block = measured_base + estimate_messages_tokens(
                    [{"role": "system", "content": block}],
                    chars_per_token=chars_per_token,
                )
            else:
                with_block = _estimated_provider_request_tokens(
                    context,
                    block,
                    chars_per_token=chars_per_token,
                )
            if with_block == total:
                return block
            total = with_block
            block = render(total)
        return block

    async def _stream_assistant_text(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        *,
        text: str,
        step: int,
        usage: dict[str, int],
        cache_prefix_hash: str,
        emit_message_start: bool,
        reasoning: str = "",
    ) -> AsyncIterator[AgentStreamEvent]:
        """Persist a normal assistant answer and complete the run.

        Recoverable limit outcomes use this path: the user receives an
        explanation, the run completes normally, and no error entry is written.
        ``reasoning`` is carried only when a caller already has provider
        reasoning for this exact completion; otherwise it stays empty.
        """
        run_id = turn.run.id
        conversation_id = turn.conversation.id
        if emit_message_start:
            yield AgentStreamEvent(
                "message_start",
                {"entry_id": None, "kind": KIND_ASSISTANT, "role": "assistant"},
            )
        yield AgentStreamEvent(
            "message_delta",
            {"entry_id": None, "delta": text},
        )
        result = ChatResult(
            text=text,
            finish_reason="stop",
            model=self._current_model,
            usage=dict(usage),
            reasoning=reasoning,
        )
        try:
            entry = await self.repository.append_assistant(
                conversation_id=conversation_id,
                run_id=run_id,
                draft=EntryDraft(
                    kind=KIND_ASSISTANT,
                    messages=[_assistant_message(result)],
                    data=_assistant_data(
                        result,
                        turn,
                        step,
                        "stop",
                        cache_prefix_hash,
                        answering=self._answering(),
                    ),
                ),
                now=utcnow(),
                usage=usage or None,
            )
        except AgentRunNotActiveError:
            await self._best_effort_cancel(turn, last_entry_id)
            yield AgentStreamEvent(
                "run_end",
                {"run_id": run_id, "status": RUN_CANCELLED},
            )
            return
        yield AgentStreamEvent(
            "message_end",
            {
                "entry_id": entry.id,
                "usage": dict(usage),
                "finish_reason": "stop",
            },
        )
        await self._complete_run(
            conversation_id=conversation_id,
            run_id=run_id,
            last_entry_id=entry.id,
        )
        logger.info(
            "agent run completed run_id=%s conversation_id=%s step=%d "
            "finish_reason=stop last_entry_id=%s",
            run_id,
            conversation_id,
            step,
            entry.id,
        )
        yield AgentStreamEvent(
            "run_end",
            {"run_id": run_id, "status": RUN_COMPLETED},
        )

    async def _stream_text_only_answer(
        self,
        turn: AgentTurnState,
        context: ProviderContext,
        last_entry_id: int,
        *,
        step: int,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Run one provider call with no tools and complete the run with its text.

        This is the bounded loop breaker for three consecutive rejected tool
        calls. A provider offered no tools can only answer in text, so the user
        receives a normal explanation instead of a failed run or another
        invalid call. Only a real provider failure on this final call uses the
        ordinary error path.
        """
        run_id = turn.run.id
        conversation_id = turn.conversation.id
        yield AgentStreamEvent(
            "message_start",
            {"entry_id": None, "kind": KIND_ASSISTANT, "role": "assistant"},
        )
        completion = _CompletionOutcome()
        agent_status = self._agent_status_message(
            context,
            retry_notice=render_invalid_arguments_notice(),
            measure=await self._measure_context(conversation_id, last_entry_id, run_id=run_id),
        )
        async for event in self._completion_events(
            context,
            self._current_model,
            completion,
            run_id=run_id,
            step=step,
            agent_status=agent_status,
            tools=[],
        ):
            yield event

        result = completion.result
        if result is not None and result.tool_calls:
            # No tools were offered, so a stray call cannot run. Keep whatever
            # text the completion produced and finish as a normal answer.
            result = replace(result, tool_calls=[], finish_reason="stop")
        finish_reason = _normalize_finish(result) if result is not None else None
        if result is None or finish_reason is None:
            error = completion.error or RuntimeError("empty text-only completion")
            (
                last_entry_id,
                provider_code,
                provider_detail,
                provider_details,
            ) = await self._append_provider_failure(
                turn,
                last_entry_id,
                error,
                step,
                partial_text=completion.text,
                attempts=completion.attempts,
            )
            await self._fail_run(
                turn,
                last_entry_id,
                provider_code,
                provider_detail,
            )
            yield AgentStreamEvent(
                "message_end",
                {"entry_id": last_entry_id, "usage": {}, "finish_reason": "error"},
            )
            yield AgentStreamEvent(
                "error",
                _error_event(provider_code, provider_detail, provider_details),
            )
            yield AgentStreamEvent(
                "run_end",
                {"run_id": run_id, "status": RUN_FAILED},
            )
            return

        try:
            entry = await self.repository.append_assistant(
                conversation_id=conversation_id,
                run_id=run_id,
                draft=EntryDraft(
                    kind=KIND_ASSISTANT,
                    messages=[_assistant_message(result)],
                    data=_with_tool_status(
                        _assistant_data(
                            result,
                            turn,
                            step,
                            finish_reason,
                            context.cache_prefix_hash,
                            answering=self._answering(),
                            reasoning_ms=completion.reasoning_ms,
                        ),
                        self._tool_status_record(context, agent_status),
                    ),
                ),
                now=utcnow(),
                usage=result.usage,
            )
        except AgentRunNotActiveError:
            await self._best_effort_cancel(turn, last_entry_id)
            yield AgentStreamEvent(
                "run_end",
                {"run_id": run_id, "status": RUN_CANCELLED},
            )
            return
        yield AgentStreamEvent(
            "message_end",
            {
                "entry_id": entry.id,
                "usage": dict(result.usage),
                "finish_reason": finish_reason,
            },
        )
        await self._complete_run(
            conversation_id=conversation_id,
            run_id=run_id,
            last_entry_id=entry.id,
        )
        logger.info(
            "agent run completed run_id=%s conversation_id=%s step=%s "
            "finish_reason=%s last_entry_id=%s reason=invalid_arguments_text_only",
            run_id,
            conversation_id,
            step,
            finish_reason,
            entry.id,
        )
        yield AgentStreamEvent(
            "run_end",
            {"run_id": run_id, "status": RUN_COMPLETED},
        )

    async def _context(
        self,
        conversation_id: int,
        cutoff_entry_id: int | None,
        *,
        keep_plot_run_id: int | None = None,
    ) -> ProviderContext:
        transcript = await self._load_transcript(conversation_id, cutoff_entry_id)
        with self._step_timer.phase("enrich"):
            enriched = await self._enrich_transcript(transcript)
        with self._step_timer.phase("build"):
            return build_context(enriched, keep_plot_run_id=keep_plot_run_id)

    async def _fitted_context(
        self,
        conversation_id: int,
        cutoff_entry_id: int,
        run_id: int,
        budget_chars: int,
    ) -> ProviderContext:
        """The outbound context with its longest texts shortened to fit.

        Only the request copy changes; the stored entries stay whole.
        """
        transcript = await self._load_transcript(conversation_id, cutoff_entry_id)
        enriched = await self._enrich_transcript(transcript)
        fitted = fit_transcript(enriched, budget_chars=budget_chars)
        return build_context(fitted, keep_plot_run_id=run_id)

    def _vision_enabled(self) -> bool:
        """Return whether the model this step calls accepts image input."""
        return model_supports_vision(
            self.active_provider,
            self._current_model,
            self.vision_override,
        )

    async def _enrich_transcript(
        self,
        entries: Sequence[TranscriptEntry],
    ) -> list[TranscriptEntry]:
        """Attach the files sent with messages and earlier read_file image renditions.

        Both are materialized from stored references at provider-call time, so
        the stored transcript never holds image bytes or extracted text, and a
        replayed request carries the same bytes as the first one.
        """
        vision_enabled = self._vision_enabled()
        enriched = await self.chat_files.enrich_transcript(
            entries,
            vision_enabled=vision_enabled,
        )
        if self.tool_images is None:
            return enriched
        return await self.tool_images.enrich_transcript(
            enriched,
            vision_enabled=vision_enabled,
        )

    async def _append_failure_assistant(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        code: str,
        detail: str,
        step: int,
        usage: dict[str, int] | None = None,
        partial_text: str = "",
        extra_data: Mapping[str, Any] | None = None,
        provider: Mapping[str, Any] | None = None,
    ) -> int:
        error: dict[str, Any] = {"code": code, "detail": detail}
        if provider:
            error["provider"] = dict(provider)
        data: dict[str, Any] = {
            "finish_reason": "error",
            "error": error,
            "model": self._current_model,
            "provider": self.default_provider or turn.conversation.provider,
            "step": step,
            **(dict(extra_data) if extra_data else {}),
        }
        if partial_text:
            data["partial"] = True
        if usage is not None:
            data["usage"] = dict(usage)
        draft = EntryDraft(
            kind=KIND_ASSISTANT,
            messages=[{"role": "assistant", "content": partial_text}],
            data=data,
        )
        try:
            entry = await self.repository.append_assistant(
                conversation_id=turn.conversation.id,
                run_id=turn.run.id,
                draft=draft,
                now=utcnow(),
                usage=usage,
            )
        except AgentRunNotActiveError:
            return last_entry_id
        return entry.id

    async def _append_provider_failure(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        error: Exception | None,
        step: int,
        usage: dict[str, int] | None = None,
        partial_text: str = "",
        extra_data: Mapping[str, Any] | None = None,
        attempts: int = 1,
        finish_reason: str | None = None,
        record: bool = False,
    ) -> tuple[int, str, str, dict[str, Any] | None]:
        """Store the failed step and return its id, code, headline, and details.

        The code names the true category (``output_limit``,
        ``context_too_long``, ``provider_timeout``, ``provider_network``,
        ``provider_unavailable``, ``provider_error``); the details are the
        provider's own redacted error, stored on the entry so they survive a
        reload and are shown in the failure card.
        """
        provider: dict[str, Any] | None = None
        if isinstance(error, AiNotConfiguredError):
            if self._model_status == "inactive":
                code = "provider_inactive"
                detail = "The assigned chat endpoint is not active or has no usable API key."
            elif self._model_status == "missing":
                code = "model_not_assigned"
                detail = "No chat model is assigned to this account."
            else:
                code = "not_configured"
                detail = "No chat provider is configured."
        else:
            code = failure_code(error)
            detail = self._failure_headline(code, error=error, attempts=attempts)
        logger.error(
            "agent provider failure run_id=%s conversation_id=%s step=%s "
            "provider=%s model=%s error_type=%s retryable=%s status=%s "
            "request_id=%s provider_error_code=%s error_message=%r",
            turn.run.id,
            turn.conversation.id,
            step,
            turn.conversation.provider,
            turn.conversation.model or "-",
            type(error).__name__ if error is not None else "unknown",
            isinstance(error, AiProviderError) and error.retryable,
            error.status_code if isinstance(error, AiProviderError) else None,
            (error.provider_request_id if isinstance(error, AiProviderError) else None) or "-",
            (error.provider_error_code if isinstance(error, AiProviderError) else None) or "-",
            redact(str(error), None) if error is not None else "unknown",
            exc_info=((type(error), error, error.__traceback__) if error is not None else None),
        )
        if not isinstance(error, AiNotConfiguredError):
            provider = provider_error_details(
                error,
                endpoint=self.endpoint_label,
                model=self._current_model,
                attempt=attempts,
                max_attempts=max(attempts, _PROVIDER_MAX_RETRIES + 1),
                finish_reason=finish_reason
                or ("length" if isinstance(error, AiOutputLimitError) else None),
            )
        entry_id = await self._append_failure_assistant(
            turn,
            last_entry_id,
            code,
            detail,
            step,
            usage=usage,
            partial_text=partial_text,
            extra_data=extra_data,
            provider=provider,
        )
        if record and provider:
            # The failed entry is left out of later requests; this record is
            # what keeps the failure in the agent's context.
            entry_id = await self._append_failure_record(turn, entry_id, provider, action="stopped")
        return entry_id, code, detail, provider

    def _failure_headline(
        self,
        code: str,
        *,
        error: BaseException | None = None,
        attempts: int = 1,
    ) -> str:
        """Return the plain-language headline for one failure category.

        It names the endpoint that really failed (a backup's failure names
        the backup) and says the call was retried only when it was.
        """
        endpoint = _endpoint_name(
            getattr(error, "failed_endpoint", None) or self.endpoint_label,
            getattr(error, "failed_model", None) or self._current_model,
        )
        if code == CODE_OUTPUT_LIMIT:
            cap = int(getattr(self.chat_generator, "max_output_tokens", 0) or 0)
            spec = spec_for(self._current_model)
            budget = f" of {cap:,} tokens" if cap > 0 else ""
            below_model = spec is not None and 0 < cap < spec.max_output_tokens
            advice = (
                "Lower the endpoint's reasoning effort, or ask the root account to "
                "raise the endpoint's output cap, which is below the model's maximum."
                if below_model
                else "Lower the endpoint's reasoning effort; the model's maximum "
                "output was reached."
            )
            return (
                f"The model {endpoint} used its whole output budget{budget} "
                f"before it wrote an answer, usually on reasoning. {advice}"
            )
        if code == CODE_CONTEXT_TOO_LONG:
            return (
                f"The conversation is longer than {endpoint} accepts, even after "
                "compaction. Start a new conversation, or ask the root account "
                "to lower this account's compaction threshold."
            )
        headline = _FAILURE_HEADLINES.get(code)
        text = (
            headline.format(endpoint=endpoint)
            if headline is not None
            else f"The provider of {endpoint} failed; the details show its error."
        )
        if attempts > 1:
            text += f" It was tried {attempts} times."
        return text

    async def _fail_run(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        code: str,
        detail: str,
    ) -> None:
        logger.warning(
            "agent run failed run_id=%s conversation_id=%s code=%s detail=%r last_entry_id=%s",
            turn.run.id,
            turn.conversation.id,
            code,
            detail,
            last_entry_id,
        )
        await self.repository.fail_run(
            conversation_id=turn.conversation.id,
            run_id=turn.run.id,
            error_code=code,
            error_detail=detail,
            last_entry_id=last_entry_id,
            now=utcnow(),
        )

    async def _best_effort_fail(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
        code: str,
        detail: str,
    ) -> None:
        try:
            await self._fail_run(turn, last_entry_id, code, detail)
        except Exception:
            logger.exception("Could not mark agent run %s as failed", turn.run.id)

    async def _best_effort_cancel(
        self,
        turn: AgentTurnState,
        last_entry_id: int,
    ) -> None:
        task = asyncio.create_task(
            self.repository.cancel_run(
                conversation_id=turn.conversation.id,
                run_id=turn.run.id,
                last_entry_id=last_entry_id,
                now=utcnow(),
            )
        )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            logger.info("Agent run %s cancellation is settling in the background", turn.run.id)
        except Exception:
            logger.exception("Could not mark agent run %s as cancelled", turn.run.id)

    async def _maybe_escalate(
        self,
        turn: AgentTurnState,
        reason: str,
        *,
        last_entry_id: int,
    ) -> tuple[bool, int]:
        """Swap to the next catalog tier once, on the same endpoint row.

        The kill switch, the one-per-run cap, and the plan's single target are
        all checked before any notice or client is built. A failed or cancelled
        run leaves the current generator untouched. A successful swap appends
        one ``ui.notice`` with the transition; no provider-visible message is
        sent.
        """
        if (
            self._model_plan is None
            or not self.config.model_escalation_enabled
            or self._escalations >= 1
        ):
            return False, last_entry_id
        next_model = self._model_plan.next_model(self._current_model)
        if next_model is None:
            return False, last_entry_id
        previous_model = self._current_model
        try:
            generator = self._model_plan.generator_for(next_model)
        except Exception:
            logger.exception(
                "agent escalation client build failed run_id=%s model=%s",
                turn.run.id,
                next_model,
            )
            return False, last_entry_id
        notice = EntryDraft(
            kind=KIND_NOTICE,
            messages=[],
            data={
                "reason": reason,
                "from_model": previous_model,
                "to_model": next_model,
            },
        )
        try:
            entries = await self.repository.append_tool_results(
                conversation_id=turn.conversation.id,
                run_id=turn.run.id,
                drafts=[notice],
                now=utcnow(),
            )
        except AgentRunNotActiveError:
            return False, last_entry_id
        self.chat_generator = generator
        self._current_model = next_model
        self._escalations += 1
        new_last_entry_id = entries[-1].id if entries else last_entry_id
        logger.info(
            "agent model escalated run_id=%s conversation_id=%s reason=%s "
            "from_model=%s to_model=%s last_entry_id=%s",
            turn.run.id,
            turn.conversation.id,
            reason,
            previous_model or "-",
            next_model,
            new_last_entry_id,
        )
        return True, new_last_entry_id

    def _ensure_configured(self) -> None:
        """Fail before the SSE response starts when the slot cannot run.

        A missing assignment and an inactive/keyless endpoint are configuration
        errors with their own stable codes. A ``NullTextGenerator`` must never
        reach a completion call, because the null client would raise a generic
        not-configured error instead of naming the broken slot.
        """
        if self._model_status == "missing":
            raise ModelNotAssignedError()
        if self._model_status == "inactive":
            raise ProviderInactiveError()
        if not self.chat_generator.configured:
            raise AgentNotConfiguredError()


def _provider_messages(
    context: ProviderContext,
    agent_status: str,
) -> list[dict[str, Any]]:
    """Return the exact provider message list for one agent step.

    The order is absolute: the frozen system prompt first, then the replayed
    context messages without reordering, then exactly one trailing agent status
    message. The status block is provider-only input and is never persisted.
    """
    messages: list[dict[str, Any]] = []
    if context.system_message.get("content"):
        messages.append(context.system_message)
    messages.extend(context.messages)
    messages.append({"role": "system", "content": agent_status})
    return messages


def _estimated_provider_request_tokens(
    context: ProviderContext,
    agent_status: str,
    *,
    chars_per_token: float,
) -> int:
    """Estimate tokens for the exact ordered request including the status block.

    This assumes the ``_provider_messages`` order: the frozen system message,
    every replayed context message in entry order, then ``agent_status`` as the
    final system message. Image data URLs are stripped because the status block
    is composed after chat-image enrichment and its budget must not count raw
    base64 payload bytes.
    """
    return estimate_provider_context_tokens(
        replace(
            context,
            messages=[
                *context.messages,
                {"role": "system", "content": agent_status},
            ],
        ),
        strip_image_data=True,
        chars_per_token=chars_per_token,
    )


def _context_chars(messages: Sequence[Mapping[str, Any]]) -> int:
    """Count provider text without serializing base64 image payloads for a log."""
    total = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, Mapping):
                    continue
                text = part.get("text")
                if isinstance(text, str):
                    total += len(text)
                elif part.get("type") == "image_url":
                    total += 32
    return total


@dataclass
class _SelfCompactionState:
    """Where a compaction turn stands, shared with the loop that runs it."""

    last_entry_id: int
    boundary_id: int | None = None
    cancelled: bool = False
    run_key: str | None = None
    # After a failed step: the characters the compaction's outbound context
    # (and the turn's carried results) must fit, so the compaction is never
    # sent on the very context the provider rejected.
    fit_chars: int | None = None


@dataclass
class AgentCompactionStart:
    """A started manual compaction: a run to stream, or a code-only boundary.

    ``boundary_id`` is set once the run has written its boundary.
    """

    turn: AgentTurnState | None

    entry: AgentEntrySchema | None
    boundary_id: int | None = None
    # The newest message has no answer yet (its run failed or was stopped):
    # the compaction carries it past the boundary, as a waiting message.
    pending_user_turn: bool = False
    # ``None`` keeps the full compaction limit (the streamed run).
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class _StoredFailure:
    """A cut-off tool call stored honestly, and how the step is retried."""

    last_entry_id: int
    details: dict[str, Any]
    notice: str
    failed_event: AgentStreamEvent


@dataclass(frozen=True)
class _Recovery:
    """A step that did not fit, waiting for the one recovery compaction."""

    # The compaction reason: ``provider_context_overflow`` or ``output_limit``.
    reason: str
    error: Exception
    # The provider's redacted error, stored on the error entry and shown.
    details: dict[str, Any]
    # The ``<provider_error>`` text the librarian reads in the request and
    # in the retried step's status.
    provider_notice: str
    # The retried step's ``<retry_notice>`` plus the provider notice.
    notice: str
    # The step's cut-off thinking (and any cut-off text), if there was some.
    reasoning: str | None
    # Usage of the failed attempts, stored on the error entry.
    usage: dict[str, int]

    def retry_event(self) -> AgentStreamEvent:
        """The ``step_retry`` event: the partial output is discarded."""
        return AgentStreamEvent(
            "step_retry",
            {
                "kind": "compaction",
                "reason": self.details["category"],
                "retry": 1,
                "max_retries": 1,
                "delay_s": 0,
                "discarded": True,
                "provider": self.details,
            },
        )


@dataclass
class _CompactionAttempt:
    """The result of one attempt of a compaction turn."""

    handoff: str | None = None
    handoff_entry_id: int | None = None
    failure: str = FALLBACK_EMPTY


# ``compaction_progress`` phases: a step that may still use tools (or write the
# note at once), a step offered no tools that must write the note, and the
# boundary being written after the note (or after the code-built fallback).
COMPACTION_PHASE_WORKING = "working"
COMPACTION_PHASE_NOTE = "writing_note"
COMPACTION_PHASE_SAVING = "saving"


def _compaction_progress_event(
    run_key: str,
    *,
    phase: str,
    attempt: int,
    step: int | None,
    tools_offered: bool,
    deadline: float,
    retry_reason: str | None = None,
    fallback: bool = False,
    fallback_reason: str | None = None,
) -> AgentStreamEvent:
    """Where a compaction turn stands, for the live chat only (never stored)."""
    return AgentStreamEvent(
        "compaction_progress",
        {
            "compaction_run_id": run_key,
            "phase": phase,
            "attempt": attempt,
            "max_attempts": SELF_COMPACTION_MAX_ATTEMPTS,
            "step": step,
            "max_tool_steps": SELF_COMPACTION_MAX_TOOL_STEPS,
            "tools_offered": tools_offered,
            "remaining_s": max(0, round(deadline - time.monotonic())),
            "retry_reason": retry_reason,
            "fallback": fallback,
            "fallback_reason": fallback_reason,
        },
    )


# A compaction turn that ends for one of these reasons is not asked again.
_FINAL_COMPACTION_FAILURES = frozenset(
    {FALLBACK_STOPPED, FALLBACK_QUOTA, FALLBACK_TIMEOUT, FALLBACK_TOO_LONG}
)
_COMPACTION_APPROVAL_DETAIL = (
    "This call needs the person's approval, which cannot be asked during a "
    "compaction. Nothing was run. Mention it in the handoff note instead."
)


def _compaction_approval_outcome(tool_name: str) -> ToolOutcome:
    """The tool error for an approval-gated call during a compaction turn."""
    code = "compaction_approval_unavailable"
    return ToolOutcome(
        content=(
            f"<error{attributes({'code': code})}>{xml_text(_COMPACTION_APPROVAL_DETAIL)}</error>"
        ),
        data={
            "tool": tool_name,
            "status": "error",
            "error_code": code,
            "detail": _COMPACTION_APPROVAL_DETAIL,
        },
        status="error",
        error_code=code,
    )


def _compacted_entry_ids(transcript: Sequence[TranscriptEntry]) -> list[int]:
    """Return the active entries a compaction folds, without its own turn."""
    return [
        entry.id
        for entry in compactable_context_entries(transcript)
        if not is_compaction_turn_entry(entry)
    ]


def _pending_page_context(transcript: Sequence[TranscriptEntry]) -> EntryDraft | None:
    """Copy the newest page context of the segment a compaction folds.

    A page context is sent once per page and then stays in the context; the
    person's pending turn still relies on it, so it follows the boundary. A
    segment without one carries nothing.
    """
    page = next(
        (
            entry
            for entry in reversed(compactable_context_entries(transcript))
            if entry.kind == KIND_PAGE_CONTEXT
        ),
        None,
    )
    if page is None:
        return None
    data = page.data if isinstance(page.data, dict) else {}
    return EntryDraft(
        kind=KIND_PAGE_CONTEXT,
        messages=[dict(message) for message in page.messages],
        data={**data, CARRIED_FROM_KEY: page.id},
    )


def _settled_entry_id(last_entry_id: int, compaction: "_SelfCompactionState | None") -> int:
    """Return the newest entry of a run, counting a compaction turn in progress."""
    if compaction is None:
        return last_entry_id
    return max(last_entry_id, compaction.last_entry_id)


def _is_unanswered(transcript: Sequence[TranscriptEntry], user_entry_id: int) -> bool:
    """Return whether a message has no usable answer after it yet.

    Only a reply outside a compaction turn that did not end in an error
    counts as an answer.
    """
    for entry in transcript:
        if entry.id <= user_entry_id or entry.kind != KIND_ASSISTANT:
            continue
        if is_compaction_turn_entry(entry):
            continue
        data = entry.data if isinstance(entry.data, dict) else {}
        finish = str(data.get("finish_reason") or "").lower()
        if finish not in ERROR_FINISH_REASONS:
            return False
    return True


def _pending_user_entry(
    transcript: Sequence[TranscriptEntry],
    user_entry_id: int,
) -> TranscriptEntry | None:
    """Return the run's waiting message in the active context, or its carried copy.

    A second compaction in the same run finds the copy the first one carried
    past its boundary; a message already folded by an earlier boundary has no
    entry here and is not carried again.
    """
    for entry in reversed(compactable_context_entries(transcript)):
        if entry.kind != KIND_USER:
            continue
        data = entry.data if isinstance(entry.data, dict) else {}
        if entry.id == user_entry_id or data.get(CARRIED_FROM_KEY) == user_entry_id:
            return entry
    return None


def _entries_after_boundary(transcript: Sequence[TranscriptEntry]) -> list[TranscriptEntry]:
    """Return what a manual compaction could fold: every entry after the boundary.

    Any entry counts (the person's messages, replies, tool results, carried
    copies), not only the person's messages, so a reply written right after
    an automatic compaction is something to summarize.
    """
    return [
        entry
        for entry in compactable_context_entries(transcript)
        if entry.kind not in {KIND_COMPACTION, KIND_FULL_SUMMARY, KIND_RESET}
        and not is_compaction_turn_entry(entry)
    ]


def _folded_turns(transcript: Sequence[TranscriptEntry]) -> int:
    """Return how many of the person's messages a compaction folds."""
    return sum(1 for entry in compactable_context_entries(transcript) if entry.kind == KIND_USER)


def _with_carried_attachments(
    draft: EntryDraft,
    transcript: Sequence[TranscriptEntry],
) -> EntryDraft:
    """Carry the latest request's chat images onto the new boundary.

    The boundary copies the latest request verbatim; its pasted images ride
    along as ``data.attachments`` (ids and display metadata only) so the
    provider still sees them after the compaction. Older boundaries have no
    such key and replay unchanged.
    """
    latest = next(
        (entry for entry in reversed(transcript) if entry.kind == KIND_USER),
        None,
    )
    data = latest.data if latest is not None and isinstance(latest.data, dict) else {}
    attachments = data.get("attachments")
    if not isinstance(attachments, list) or not attachments:
        return draft
    carried = [dict(item) for item in attachments if isinstance(item, dict)]
    if not carried:
        return draft

    def add(item: EntryDraft) -> EntryDraft:
        if item.kind != KIND_COMPACTION or not isinstance(item.data, dict):
            return item
        return replace(item, data={**item.data, "attachments": carried})

    finalize = draft.finalize
    if finalize is None:
        return add(draft)

    def carried_finalize(ids: Sequence[int]) -> list[EntryDraft]:
        return [add(item) for item in finalize(ids)]

    return replace(draft, finalize=carried_finalize)


def _previous_compaction(entries: Sequence[TranscriptEntry]) -> TranscriptEntry | None:
    """Return the newest compaction among the entries being compacted."""
    compactions = [entry for entry in entries if entry.kind == KIND_COMPACTION]
    return max(compactions, key=lambda entry: entry.id) if compactions else None


COMPANION_MEMORY_TOOL = "recall_my_memories"
MCP_CALL_TOOL = "mcp_call"
MCP_TOOL = "mcp"
# Tools whose approval card previews a remote MCP call: the single mcp tool
# and mcp_call, its alias for old history and models that still emit it.
MCP_CALL_TOOLS = frozenset({MCP_TOOL, MCP_CALL_TOOL})
# The approval card shows the whole call; a larger argument object is cut here.
MCP_PREVIEW_ARGUMENT_CHARS = 16_000


def _has_companion_persona(context: ProviderContext) -> bool:
    """Return whether the frozen system message carries a companion persona section."""
    content = context.system_message.get("content") if context.system_message else None
    if isinstance(content, str):
        return COMPANION_PERSONA_HEADING in content
    if isinstance(content, list):
        return any(
            isinstance(part, dict) and COMPANION_PERSONA_HEADING in str(part.get("text", ""))
            for part in content
        )
    return False


def _companion_turn(turn: AgentTurnState) -> CompanionTurnContext:
    """Return the run's companion state, seeded with the message's offers."""
    data = turn.user_entry.data if isinstance(turn.user_entry.data, dict) else {}
    seeded = data.get("companion_context_ids")
    offered: set[str] = set()
    if isinstance(seeded, list):
        offered = {item for item in seeded if isinstance(item, str)}
    return CompanionTurnContext(
        conversation_id=turn.conversation.id,
        run_id=turn.run.id,
        offered=offered,
    )


def _page_context_draft(
    context: AgentPageContextSchema | None,
    *,
    max_chars: int,
) -> tuple[EntryDraft | None, str | None]:
    """Build the UI payload and provider message for one page snapshot.

    Page context is append-only data. It is sent as a user-role message so the
    model sees it next to the question, but the visible user entry always keeps
    exactly the user's own text. ``max_chars`` comes from the runtime snapshot.
    """
    if context is None:
        return None, None
    key = context.key.strip()
    path = context.path.strip()
    title: str | None = (" ".join(context.title.split()) if context.title else "") or None
    text = _normalize_page_text(context.text)
    if not key or not path or not text:
        return None, None

    truncated = len(text) > max_chars
    values: dict[str, object] = {"key": key, "path": path}
    if title:
        values["title"] = title
    # Say outright what the snapshot is and whether it was cut, so the model
    # never has to infer either from the text (new entries only; stored rows
    # replay unchanged).
    values["source"] = "page_the_user_is_viewing_in_the_app"
    values["truncated"] = truncated
    body = clipped_text(text, max_chars, reason="user_viewed_app_page_text_max_chars")
    provider_content = f"<page_context{attributes(values)}><text>{body}</text></page_context>"
    data = {
        "page_key": key,
        "path": path,
        "title": title,
        "text_chars": min(len(text), max_chars),
        "truncated": truncated,
    }
    return (
        EntryDraft(
            kind=KIND_PAGE_CONTEXT,
            messages=[{"role": "user", "content": provider_content}],
            data=data,
        ),
        key,
    )


def _normalize_page_text(value: str) -> str:
    """Normalize line endings and whitespace without losing paragraph breaks."""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    lines = [_PAGE_CONTEXT_LINE_WS.sub(" ", line).strip() for line in normalized.split("\n")]
    normalized = "\n".join(lines).strip()
    return _PAGE_CONTEXT_BLANK_LINES.sub("\n\n", normalized)


def _conversation_schema(model: AgentConversationModel) -> AgentConversationSchema:
    return AgentConversationSchema.model_validate(model)


def _entry_schema(model: AgentEntryModel) -> AgentEntrySchema:
    return AgentEntrySchema.model_validate(model)


def _run_schema(model: AgentRunModel) -> AgentRunSchema:
    return AgentRunSchema.model_validate(model)


def _entry_page(
    conversation_id: int,
    rows: list[AgentEntryModel],
    total: int,
    *,
    has_more: bool = False,
    has_previous: bool = False,
) -> AgentEntryPageSchema:
    entries = [_entry_schema(row) for row in rows]
    return AgentEntryPageSchema(
        conversation_id=conversation_id,
        total_results=total,
        entries=entries,
        next_after_id=entries[-1].id if has_more and entries else None,
        has_more=has_more,
        previous_before_id=entries[0].id if has_previous and entries else None,
        has_previous=has_previous,
    )


def _assistant_message(result: ChatResult) -> dict[str, Any]:
    # Speaker attribution is provider-only metadata; a copy the model wrote
    # never becomes part of the stored reply.
    message: dict[str, Any] = {
        "role": "assistant",
        "content": strip_speaker_attribution(result.text),
    }
    if result.tool_calls:
        message["tool_calls"] = [
            {
                "id": call.call_id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": _arguments_json(call),
                },
                # Provider state such as a Gemini thought signature is stored
                # with the call so the next request can send it back.
                **({"extra_content": call.extra_content} if call.extra_content else {}),
            }
            for call in result.tool_calls
        ]
    if result.extra_content:
        message["extra_content"] = result.extra_content
    return message


def _arguments_json(call: ChatToolCall) -> str:
    """Serialize one persisted assistant call with display-only arguments.

    A render_plot figure is stored once, in the tool result's
    ``data.plot.figure``. The assistant message keeps only the title and
    caption, and the provider projection restores the figure for the run that
    rendered it. Other tools persist their full arguments.
    """
    if call.parse_error is not None and call.raw_arguments:
        return call.raw_arguments
    return json.dumps(
        display_arguments(call.name, call.arguments),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _with_tool_status(
    data: dict[str, Any],
    record: dict[str, Any] | None,
) -> dict[str, Any]:
    """Attach the UI-only withheld-tool record to assistant ``data`` when present."""
    if record is not None:
        data["tool_status"] = record
    return data


def _assistant_data(
    result: ChatResult,
    turn: AgentTurnState,
    step: int,
    finish_reason: str,
    cache_prefix_hash: str,
    *,
    answering: AnsweringEndpoint,
    reasoning_ms: int = 0,
) -> dict[str, Any]:
    # A backup chain names the endpoint that answered and the model it was
    # asked for; a single client is always the endpoint the call went to.
    served_by = AnsweringEndpoint(
        endpoint=result.endpoint or answering.endpoint,
        model=result.endpoint_model or answering.model,
    )
    data: dict[str, Any] = {
        "finish_reason": finish_reason,
        "usage": dict(result.usage),
        "model": result.model or answering.model,
        SERVED_BY_KEY: served_by.to_data(),
        # The provider of the endpoint that answered, so the step's label
        # matches its model even after the conversation changed endpoints.
        "provider": served_by.provider or turn.conversation.provider,
        "step": step,
        "cache_prefix_hash": cache_prefix_hash,
        "citations": list(dict.fromkeys(CITATION_PATTERN.findall(result.text))),
    }
    reasoning = result.reasoning
    if reasoning:
        clipped = clip(reasoning, MAX_ASSISTANT_REASONING_CHARS)
        data["reasoning"] = clipped
        data["reasoning_chars"] = len(reasoning)
        data["reasoning_truncated"] = clipped != reasoning
        if reasoning_ms > 0:
            data["reasoning_ms"] = reasoning_ms
    reasoning_tokens = result.usage.get("reasoning_tokens", 0)
    if isinstance(reasoning_tokens, int) and not isinstance(reasoning_tokens, bool):
        if reasoning_tokens > 0:
            data["reasoning_tokens"] = reasoning_tokens
    return data


def _normalize_finish(result: ChatResult) -> str | None:
    finish = (result.finish_reason or "").lower()
    if result.tool_calls:
        if finish in {"length", "content_filter"} or finish in ERROR_FINISH_REASONS:
            return None
        return "tool_calls"
    # A refusal is classified before the unusable branch so the escalation
    # ladder can react to it. An empty refusal has no text to show and is left
    # to the caller's unusable handling when no escalation is available.
    if finish == "refusal":
        return "refusal"
    if not result.text.strip():
        return None
    if finish in {"", "stop", "length"}:
        return finish or "stop"
    return None


# Plain-language headline per failure category. The ones a retry cannot fix
# name who can fix them; the count of attempts is added only when there were
# retries.
_FAILURE_HEADLINES: dict[str, str] = {
    CATEGORY_INSUFFICIENT_BALANCE: (
        "The provider account behind {endpoint} has run out of credit. Ask the "
        "root account to top it up, or to assign a backup endpoint."
    ),
    CATEGORY_AUTH_FAILED: (
        "The provider rejected the API key of {endpoint}. Ask the root account "
        "to fix the endpoint's key."
    ),
    CATEGORY_PERMISSION_DENIED: (
        "The API key of {endpoint} is not allowed to use this model or feature. "
        "Ask the root account to check the key's permissions."
    ),
    CATEGORY_MODEL_NOT_FOUND: (
        "The provider does not know the model of {endpoint}. Ask the root "
        "account to correct the endpoint's model name."
    ),
    CATEGORY_INVALID_REQUEST: (
        "The provider of {endpoint} rejected the request as invalid. Retrying "
        "will not help; the details show what it objected to."
    ),
    CATEGORY_RATE_LIMITED: (
        "The provider of {endpoint} is rate-limiting requests. Wait a minute, then try again."
    ),
    CATEGORY_OVERLOADED: ("The provider of {endpoint} is overloaded. Try again in a moment."),
    CATEGORY_SERVER_ERROR: (
        "The provider of {endpoint} had a server error. Try again in a moment."
    ),
    CATEGORY_TIMEOUT: "The model {endpoint} did not answer in time. Try again in a moment.",
    CATEGORY_EMPTY_RESPONSE: (
        "The model {endpoint} finished without writing an answer or calling a "
        "tool. Try again in a moment."
    ),
    CATEGORY_NETWORK_ERROR: (
        "The connection to {endpoint} failed. Check the network, then try again."
    ),
}


# The data key of an assistant entry that continues a cut-off answer.
CONTINUED_FROM_KEY = "continued_from_entry_id"


def _recovered_detail(code: str) -> str:
    """The detail of a failed step the run recovered from by compacting."""
    if code == CODE_CONTEXT_TOO_LONG:
        return (
            "The provider rejected the conversation as longer than its context "
            "window. The conversation was compacted and the step tried again."
        )
    return (
        "The model used its whole output budget before it wrote an answer. Its "
        "unfinished thinking was compacted into the handoff note and the step "
        "tried again."
    )


def _step_failed_event(
    entry_id: int,
    code: str,
    detail: str,
    provider: Mapping[str, Any] | None,
    recovery: str,
) -> AgentStreamEvent:
    """The stored error entry of a recovered step, so live view equals reload."""
    return AgentStreamEvent(
        "step_failed",
        {
            "entry_id": entry_id,
            "code": code,
            "detail": detail,
            "provider": dict(provider) if provider else None,
            "recovery": recovery,
        },
    )


def _error_event(
    code: str,
    detail: str,
    provider: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Return the ``error`` event payload, with the provider's redacted details."""
    payload: dict[str, Any] = {"code": code, "detail": detail}
    if provider:
        payload["provider"] = dict(provider)
    return payload


def _cut_off_tool_call(result: ChatResult) -> ChatToolCall | None:
    """The tool call a completion cut off at the output limit, if any."""
    if (result.finish_reason or "").lower() != "length":
        return None
    return next((call for call in result.tool_calls if call.parse_error), None)


def _hit_output_limit(result: ChatResult) -> bool:
    """Whether a completion hit the output cap before an answer or a whole call.

    The budget went to reasoning (no text, no call) or ran out inside a tool
    call's arguments (every call is cut off and unparsable).
    """
    return (
        (result.finish_reason or "").lower() == "length"
        and not result.text.strip()
        and all(call.parse_error for call in result.tool_calls)
    )


def _endpoint_name(label: str, model: str) -> str:
    """Name the endpoint and model for a failure detail, never a key or URL."""
    model_name = model or "unknown model"
    return f'"{label}" ({model_name})' if label else model_name


def _tool_definition_name(tool: Mapping[str, Any]) -> str | None:
    """Return the function name of one OpenAI-style tool definition."""
    function = tool.get("function")
    if isinstance(function, Mapping):
        name = function.get("name")
        return name if isinstance(name, str) else None
    name = tool.get("name")
    return name if isinstance(name, str) else None


def _web_provider_name(value: str) -> str:
    """Keep only an available web provider name in the status block."""
    return value if value in {"tavily", "exa", "deepseek"} else "none"


def _plot_title_key(arguments: Mapping[str, Any]) -> str | None:
    """Return the case-folded title used by the duplicate-plot guard."""
    title = arguments.get("title")
    if not isinstance(title, str):
        return None
    normalized = title.strip().casefold()
    return normalized or None


def _is_rendered_plot(outcome: ToolOutcome) -> bool:
    """Return whether a plot outcome actually carries a renderable figure."""
    return outcome.error_code is None and isinstance(outcome.data.get("plot"), dict)


def _duplicate_plot_outcome(title: object) -> ToolOutcome:
    """Build the provider-visible duplicate notice without plot data."""
    safe_title = title if isinstance(title, str) else ""
    content = (
        f"<plot_already_rendered{attributes({'title': safe_title})}>"
        "A chart with this title is already visible in the chat. Do not call "
        "render_plot again; reply in text. If the user wants a different chart, "
        "wait for their next request."
        "</plot_already_rendered>"
    )
    return ToolOutcome(
        content=content,
        data={
            "tool": "render_plot",
            "status": "ok",
            "title": safe_title,
            "duplicate": True,
        },
    )


def _bounded_outcome(outcome: ToolOutcome, max_chars: int) -> ToolOutcome:
    """Clip a meta tool result to the call's share of the tool-result budget."""
    if len(outcome.content) <= max_chars:
        return outcome
    return replace(
        outcome,
        content=clip_markup(outcome.content, max_chars, reason="tool_result_text_max_chars"),
        data={**outcome.data, "truncated": True},
    )


def _planned_outcomes(
    calls: list[ChatToolCall],
    planned: list[tuple[ChatToolCall, ToolOutcome] | None],
) -> list[tuple[ChatToolCall, ToolOutcome]]:
    """Return every call with a concrete outcome, preserving source order."""
    outcomes: list[tuple[ChatToolCall, ToolOutcome]] = []
    for index, _call in enumerate(calls):
        planned_outcome = planned[index]
        assert planned_outcome is not None
        outcomes.append(planned_outcome)
    return outcomes


def _mcp_approval_preview(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The MCP approval card shows the server, the tool, and every argument."""
    raw = arguments.get("arguments")
    call_arguments = raw if isinstance(raw, dict) else {}
    rendered = json.dumps(call_arguments, ensure_ascii=False, indent=2, sort_keys=True)
    server = arguments.get("server")
    tool = arguments.get("tool")
    return {
        "tool": tool_name,
        "mode": "mcp_call",
        "server": server if isinstance(server, str) else "",
        "mcp_tool": tool if isinstance(tool, str) else "",
        "arguments_json": rendered[:MCP_PREVIEW_ARGUMENT_CHARS],
        "arguments_truncated": len(rendered) > MCP_PREVIEW_ARGUMENT_CHARS,
        "risk": (
            "Approving sends these arguments to the remote MCP server and runs the "
            "tool there. Rejecting sends nothing."
        ),
    }


def _approval_preview(
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Build a bounded, human-readable preview for the approval card."""
    if tool_name in MCP_CALL_TOOLS:
        return _mcp_approval_preview(tool_name, arguments)
    if tool_name in GOOGLE_APPROVAL_TOOL_NAMES:
        return google_static_preview(tool_name, arguments)
    raw_content = arguments.get("content")
    content = raw_content if isinstance(raw_content, str) else ""
    raw_supersedes = arguments.get("supersedes")
    supersedes = (
        [value for value in raw_supersedes if isinstance(value, int)]
        if isinstance(raw_supersedes, list)
        else []
    )
    raw_occurred_at = arguments.get("occurred_at")
    raw_reason = arguments.get("reason")
    reason = raw_reason if isinstance(raw_reason, str) else None
    mode = "deprecate" if not content.strip() and supersedes else "save"
    return {
        "tool": tool_name,
        "mode": mode,
        "content": content,
        "content_chars": len(content),
        "supersedes": supersedes,
        "reason": reason,
        "occurred_at": (raw_occurred_at if isinstance(raw_occurred_at, str) else None),
        "risk": (
            "Approving marks the listed memories deprecated and removes them "
            "from default retrieval. Their rows and text remain readable. "
            "Rejecting changes nothing."
            if mode == "deprecate"
            else "Approving appends a durable memory to the archive. Rejecting "
            "writes nothing and tells the agent the write was declined."
        ),
    }


def _approval_schema(model: AgentApprovalModel) -> AgentApprovalSchema:
    return AgentApprovalSchema.model_validate(model)


def _approval_required_event(approval: AgentApprovalSchema) -> AgentStreamEvent:
    return AgentStreamEvent(
        "approval_required",
        {
            "approval_id": approval.id,
            "conversation_id": approval.conversation_id,
            "run_id": approval.run_id,
            "tool_call_id": approval.tool_call_id,
            "tool_name": approval.tool_name,
            "status": approval.status,
            "preview": approval.preview,
            "requested_at": approval.requested_at.isoformat(),
        },
    )


def _rejection_outcome(tool_name: str, approval_id: int) -> ToolOutcome:
    if tool_name in MCP_CALL_TOOLS:
        return _mcp_rejection_outcome(tool_name, approval_id)
    if tool_name in FILE_CHANGE_TOOLS:
        return _file_change_rejection_outcome(tool_name, approval_id)
    if tool_name in GOOGLE_APPROVAL_TOOL_NAMES:
        return _google_rejection_outcome(tool_name, approval_id)
    if tool_name == SCHEDULE_TOOL_NAME:
        return _schedule_rejection_outcome(tool_name, approval_id)
    detail = "The user rejected the proposed memory action. No memory was saved or deprecated."
    return ToolOutcome(
        content=f"<error{attributes({'code': 'memory_rejected'})}>{xml_text(detail)}</error>",
        data={
            "tool": tool_name,
            "status": "error",
            "error_code": "memory_rejected",
            "detail": detail,
            "approval_id": approval_id,
        },
        status="error",
        error_code="memory_rejected",
    )


def _approved_fingerprint(tool_name: str, preview: object) -> str | None:
    """The fingerprint an approved library change's card carried, if any."""
    if tool_name not in FILE_CHANGE_TOOLS or not isinstance(preview, dict):
        return None
    value = preview.get("fingerprint")
    return value if isinstance(value, str) and value else None


def _approved_before_file_ids(tool_name: str, preview: object) -> bool:
    """Whether an approved library change's card predates archive-tools-v38.

    Every card stored from v38 carries ``tools_version``; one without it was
    approved under the by-path rules and runs as approved.
    """
    if tool_name not in FILE_CHANGE_TOOLS:
        return False
    return not (isinstance(preview, dict) and preview.get("tools_version"))


def _file_change_rejection_outcome(tool_name: str, approval_id: int) -> ToolOutcome:
    """The person declined a library change: nothing changed, and the run goes on."""
    return ToolOutcome(
        content=(
            f"<error{attributes({'code': FILE_DECLINED_CODE})}>"
            f"{xml_text(FILE_DECLINED_DETAIL)}</error>"
        ),
        data={
            "tool": tool_name,
            "status": "error",
            "error_code": FILE_DECLINED_CODE,
            "detail": FILE_DECLINED_DETAIL,
            "approval_id": approval_id,
        },
        status="error",
        error_code=FILE_DECLINED_CODE,
    )


def _google_rejection_outcome(tool_name: str, approval_id: int) -> ToolOutcome:
    """The person declined a Google action: nothing was sent or changed."""
    detail = (
        "The person declined this Google action. Nothing was sent or changed; do not "
        "try it again unless they ask."
    )
    code = "google_action_rejected"
    return ToolOutcome(
        content=f"<error{attributes({'code': code})}>{xml_text(detail)}</error>",
        data={
            "tool": tool_name,
            "status": "error",
            "error_code": code,
            "detail": detail,
            "approval_id": approval_id,
        },
        status="error",
        error_code=code,
    )


def _schedule_rejection_outcome(tool_name: str, approval_id: int) -> ToolOutcome:
    """The person declined a schedule request: nothing was created or changed."""
    detail = (
        "The person declined this schedule request, so nothing was created or changed. "
        "You may make the same call again without request_mail_calendar_writes: its "
        "runs then ask before sending or trashing mail or changing the calendar."
    )
    code = "schedule_request_rejected"
    return ToolOutcome(
        content=f"<error{attributes({'code': code})}>{xml_text(detail)}</error>",
        data={
            "tool": tool_name,
            "status": "error",
            "error_code": code,
            "detail": detail,
            "approval_id": approval_id,
        },
        status="error",
        error_code=code,
    )


def _mcp_rejection_outcome(tool_name: str, approval_id: int) -> ToolOutcome:
    detail = "The user declined this MCP tool call. Nothing was sent to the server."
    code = "mcp_call_rejected"
    return ToolOutcome(
        content=f"<error{attributes({'code': code})}>{xml_text(detail)}</error>",
        data={
            "tool": tool_name,
            "status": "error",
            "error_code": code,
            "detail": detail,
            "approval_id": approval_id,
        },
        status="error",
        error_code=code,
    )


def _tool_result_draft(call: ChatToolCall, outcome: ToolOutcome) -> EntryDraft:
    return EntryDraft(
        kind=KIND_TOOL_RESULT,
        messages=[
            {
                "role": "tool",
                "tool_call_id": call.call_id,
                "name": call.name,
                "content": render_tool_result(
                    call.call_id,
                    call.name,
                    outcome.content,
                ),
            }
        ],
        data={
            **outcome.data,
            "tool": call.name,
            "status": outcome.status,
            "error_code": outcome.error_code,
            "duration_ms": outcome.data.get("duration_ms"),
            "arguments": display_arguments(call.name, call.arguments),
            "resource": outcome.resource,
        },
    )


def _nested_draft(parent: ChatToolCall, nested: NestedCall) -> EntryDraft:
    """The stored step of one call a program made.

    It has no provider message: the provider sees only ``run_code`` and its
    result. Its data is a direct call's, plus its own id and its parent's, so
    the chat shows the usual card under the ``run_code`` card.
    """
    draft = _tool_result_draft(nested.call, nested.outcome)
    data = draft.data if isinstance(draft.data, dict) else {}
    return EntryDraft(
        kind=KIND_TOOL_RESULT,
        messages=[],
        data={**data, "call_id": nested.call.call_id, "parent_call_id": parent.call_id},
    )


@dataclass(frozen=True)
class _StepResult:
    """One tool result a step stores, in source order."""

    call: ChatToolCall
    outcome: ToolOutcome
    draft: EntryDraft
    index: int
    parent_call_id: str | None = None


def _step_results(
    planned: Sequence[tuple[ChatToolCall, ToolOutcome] | None],
    code_runs: Mapping[int, CodeRun],
) -> list[_StepResult]:
    """Each call's nested steps (for a program), then its result when it has one."""
    results: list[_StepResult] = []
    for index, planned_outcome in enumerate(planned):
        code_run = code_runs.get(index)
        if code_run is not None:
            results.extend(
                _StepResult(
                    call=nested.call,
                    outcome=nested.outcome,
                    draft=_nested_draft(code_run.call, nested),
                    index=index,
                    parent_call_id=code_run.call.call_id,
                )
                for nested in code_run.nested
            )
        if planned_outcome is not None:
            call, outcome = planned_outcome
            results.append(
                _StepResult(
                    call=call,
                    outcome=outcome,
                    draft=_tool_result_draft(call, outcome),
                    index=index,
                )
            )
    return results


def _step_result_events(
    results: Sequence[_StepResult],
    entries: Sequence[AgentEntryModel],
    *,
    parallel: bool,
    batch_size: int,
) -> list[AgentStreamEvent]:
    """``tool_end`` per stored result; a nested step also gets its ``tool_start``."""
    events: list[AgentStreamEvent] = []
    for result, entry in zip(results, entries, strict=True):
        if result.parent_call_id is not None:
            events.append(_tool_start_event(result.call, entry.id, result.parent_call_id))
        events.append(
            _tool_end_event(
                result.call,
                result.outcome,
                entry.id,
                parallel=parallel,
                batch_size=batch_size,
                parallel_index=result.index,
                parent_call_id=result.parent_call_id,
            )
        )
    return events


def _resume_index(resume_state: Mapping[str, Any]) -> int:
    value = resume_state.get("parallel_index")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _code_approval_draft(
    code_run: CodeRun,
    common_state: Mapping[str, Any],
    index: int,
) -> ApprovalDraft:
    """The approval a paused program asks: its first waiting call's card.

    The row keeps the run_code call id (one pending approval per program),
    the nested tool's name, validated arguments, and preview, so the card and
    the approved execution are a direct call's; ``resume_state`` carries the
    program's state and ``sandbox_snapshot`` its interpreter dump.
    """
    state = code_run.state
    assert state is not None and code_run.snapshot is not None
    waiting = state.waiting
    return ApprovalDraft(
        tool_call_id=code_run.call.call_id,
        tool_name=waiting.name,
        arguments=waiting.arguments,
        preview=waiting.preview,
        resume_state={**common_state, "parallel_index": index, STATE_KEY: state.to_data()},
        sandbox_snapshot=code_run.snapshot,
    )


def _tool_start_event(
    call: ChatToolCall,
    entry_id: int | None,
    parent_call_id: str | None,
) -> AgentStreamEvent:
    return AgentStreamEvent(
        "tool_start",
        {
            "entry_id": entry_id,
            "tool_call_id": call.call_id,
            "name": call.name,
            "arguments": display_arguments(call.name, call.arguments),
            "parallel": False,
            "batch_size": 1,
            "parallel_index": 0,
            "parent_tool_call_id": parent_call_id,
        },
    )


def _tool_end_event(
    call: ChatToolCall,
    outcome: ToolOutcome,
    entry_id: int,
    *,
    parallel: bool = False,
    batch_size: int = 1,
    parallel_index: int = 0,
    parent_call_id: str | None = None,
) -> AgentStreamEvent:
    data: dict[str, Any] = {
        "entry_id": entry_id,
        "tool_call_id": call.call_id,
        "name": call.name,
        "status": outcome.status,
        "error_code": outcome.error_code,
        "duration_ms": outcome.data.get("duration_ms"),
        "data": outcome.data,
        "parallel": parallel,
        "batch_size": batch_size,
        "parallel_index": parallel_index,
    }
    if parent_call_id is not None:
        data["parent_tool_call_id"] = parent_call_id
    if outcome.resource is not None:
        data["resource"] = outcome.resource
    return AgentStreamEvent("tool_end", data)


def _merge_usage(total: dict[str, int], usage: dict[str, int]) -> None:
    for key, value in usage.items():
        if isinstance(value, int):
            total[key] = total.get(key, 0) + value


def _usage_from_entries(entries: list[AgentEntrySchema]) -> dict[str, int]:
    total: dict[str, int] = {}
    for entry in entries:
        if entry.kind != KIND_ASSISTANT or not isinstance(entry.data, dict):
            continue
        usage = entry.data.get("usage")
        if isinstance(usage, dict):
            _merge_usage(
                total,
                {str(key): int(value) for key, value in usage.items() if isinstance(value, int)},
            )
    return total


def _in_compaction_turn(entry: AgentEntrySchema) -> bool:
    """Return whether an entry belongs to a compaction turn."""
    if entry.kind == KIND_COMPACTION_REQUEST:
        return True
    return (
        entry.kind != KIND_COMPACTION
        and isinstance(entry.data, dict)
        and bool(entry.data.get(COMPACTION_RUN_KEY))
    )


def _entry_answer(entry: AgentEntrySchema) -> str | None:
    for message in reversed(entry.model or []):
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content
    return None


def answer_entries(assistant_entries: Sequence[AgentEntrySchema]) -> list[AgentEntrySchema]:
    """The entries that make up the final answer, oldest first.

    Usually the last entry with text. An answer cut off at the output limit
    and its continuation are two entries: the continuation names the cut-off
    entry in ``continued_from_entry_id``, and both belong to the answer.
    """
    by_id = {entry.id: entry for entry in assistant_entries}
    last = next(
        (entry for entry in reversed(assistant_entries) if _entry_answer(entry) is not None),
        None,
    )
    if last is None:
        return []
    chain = [last]
    while True:
        data = chain[0].data if isinstance(chain[0].data, dict) else {}
        previous = by_id.get(data.get(CONTINUED_FROM_KEY))  # type: ignore[arg-type]
        if previous is None or previous in chain or _entry_answer(previous) is None:
            break
        chain.insert(0, previous)
    return chain


def _answer_text(assistant_entries: list[AgentEntrySchema]) -> str | None:
    parts = [_entry_answer(entry) or "" for entry in answer_entries(assistant_entries)]
    return "".join(parts) if parts else None
