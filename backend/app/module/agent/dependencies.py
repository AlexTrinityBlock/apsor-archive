"""Composition root for the persistent agent slice.

Every request-scoped service is bound to the authenticated account here. The run
loop and tool calls open their own short-lived owner-scoped sessions, so an SSE
response never holds a request-scoped database session for the lifetime of the
stream and never inherits another account's RLS context.

Global runtime configuration and the system prompt are deployment-level data.
They are read through system-scoped sessions and written only by the root-guarded
settings routers; they never carry a ``user_id``.
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.dependency.auth import (
    require_authenticated,
    require_root,
    require_stateless_authenticated,
)
from app.infrastructure.ai.deepseek_client import NullTextGenerator
from app.infrastructure.ai.fallbacks import FallbackTextGenerator
from app.infrastructure.ai.model_catalog import MODEL_CATALOG, TIER_ORDER, spec_for
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.ai.user_models import (
    ChatAssignment,
    SlotValues,
    UserGenerator,
    build_user_text_generator,
    chain_entry_name,
    conversation_assignment,
    endpoint_label,
    load_assignment,
    resolve_endpoint,
    slot_values,
    usable_endpoint,
)
from app.infrastructure.config.settings import REPOSITORY_ROOT, Settings
from app.infrastructure.database.session import Database, get_db_session
from app.infrastructure.sandbox.monty_sandbox import MontyCodeSandbox, build_code_sandbox
from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.domain.chat_file_domain import MAX_CHAT_FILES_PER_MESSAGE
from app.module.agent.domain.companion_persona_domain import CompanionPersona
from app.module.agent.domain.librarian_access_domain import LibrarianAccess
from app.module.agent.domain.mail_image_domain import (
    MAX_SOURCE_BYTES as MAIL_IMAGE_MAX_SOURCE_BYTES,
)
from app.module.agent.domain.mail_image_domain import MailImageError
from app.module.agent.domain.run_code_domain import CodeLimits
from app.module.agent.domain.self_compaction_domain import SELF_COMPACTION_TIMEOUT_SECONDS
from app.module.agent.domain.user_profile_domain import UserProfile, UserProfileCard
from app.module.agent.exception.domain_error import AgentEndpointNotSelectableError
from app.module.agent.protocol.chat_file_protocol import ChatFileInfo
from app.module.agent.protocol.chat_generator_protocol import ChatGeneratorProtocol
from app.module.agent.protocol.chat_upload_backfill_protocol import (
    BackfillStorageProtocol,
    ChatUploadImporterProtocol,
)
from app.module.agent.protocol.companion_protocol import (
    CompanionContextContributorProtocol,
    CompanionIdentity,
    CompanionOwnMemoriesProtocol,
    CompanionPersonaLoaderProtocol,
    ContextContribution,
    ContextSignal,
    RelationshipFacts,
    SpeakerOverride,
)
from app.module.agent.protocol.endpoint_choice_protocol import EndpointChoice
from app.module.agent.protocol.mail_image_protocol import MailImageSource
from app.module.agent.protocol.mcp_protocol import McpAgentToolsProtocol
from app.module.agent.protocol.run_event_bus_protocol import (
    NullRunEventBus,
    RunEventBusProtocol,
)
from app.module.agent.protocol.system_prompt_cache_protocol import (
    SystemPromptCacheProtocol,
)
from app.module.agent.protocol.tool_image_protocol import (
    RenderCacheProtocol,
    StoredThumbnail,
    ToolImageReaderProtocol,
)
from app.module.agent.protocol.tool_service_protocol import (
    AgentToolServices,
    ToolServiceScopeProtocol,
)
from app.module.agent.protocol.wakeup_protocol import (
    BackgroundWorkProbeProtocol,
    UnfinishedWork,
)
from app.module.agent.repository.agent_config_repository import AgentConfigRepository
from app.module.agent.repository.agent_repository import AgentRepository
from app.module.agent.repository.agent_schedule_repository import (
    AgentScheduleQueueRepository,
    AgentScheduleRepository,
)
from app.module.agent.repository.agent_wakeup_repository import (
    AgentRunQueueRepository,
    AgentWakeupQueueRepository,
    AgentWakeupRepository,
)
from app.module.agent.repository.chat_upload_backfill_repository import (
    ChatUploadBackfillRepository,
    open_backfill_refs,
)
from app.module.agent.repository.companion_context_repository import (
    CompanionContextRepository,
)
from app.module.agent.repository.conversation_route_repository import (
    approval_conversation_id,
    load_conversation_route,
)
from app.module.agent.repository.librarian_access_repository import (
    LibrarianAccessRepository,
)
from app.module.agent.repository.saved_question_repository import (
    SavedQuestionRepository,
    ShortSessionSavedQuestionRepository,
)
from app.module.agent.repository.system_prompt_repository import SystemPromptRepository
from app.module.agent.repository.web_source_repository import WebSourceRepository
from app.module.agent.schema.agent_schema import AgentConversationCreateSchema
from app.module.agent.service.agent_service import AgentService
from app.module.agent.service.agent_settings_service import AgentSettingsService
from app.module.agent.service.chat_file_service import ChatFileService
from app.module.agent.service.chat_upload_backfill import ChatUploadBackfill
from app.module.agent.service.headless_run_executor import HeadlessRunExecutor
from app.module.agent.service.history_message_service import AgentHistoryMessageService
from app.module.agent.service.librarian_access_service import LibrarianAccessService
from app.module.agent.service.mail_image_service import MailImageService
from app.module.agent.service.run_attach_service import AgentRunAttachService
from app.module.agent.service.saved_question_service import SavedQuestionService
from app.module.agent.service.schedule_dispatcher import ScheduleDispatcher
from app.module.agent.service.schedule_service import AgentScheduleService
from app.module.agent.service.system_prompt_service import SystemPromptService
from app.module.agent.service.tool_image_service import (
    ToolImageRenderError,
    ToolImageService,
)
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.service.tool_search_service import ToolSearchService
from app.module.agent.service.wakeup_dispatcher import WakeupDispatcher
from app.module.auth.avatar_dependencies import read_own_avatar
from app.module.auth.dependencies import build_auth_service
from app.module.auth.exception.domain_error import AvatarStorageError
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.quota_service import AccountQuotaService
from app.module.companion.dependencies import (
    build_companion_context_contributor,
    build_companion_story_service,
    build_content_provider,
    build_lore_recall,
    build_policy_provider,
    build_story_config_provider,
    read_companion_portrait,
    record_companion_run,
)
from app.module.companion.domain.story_domain import (
    normalize_locale,
    render_persona_section,
)
from app.module.companion.service.companion_context_contributor import (
    CompanionContextContributor,
)
from app.module.companion.service.lore_recall import CompanionLoreRecall
from app.module.connector.dependencies import build_google_agent_service
from app.module.knowledge.dependencies import (
    build_agent_memory_pool_service,
    build_chat_upload_service,
    build_file_move_service,
    build_file_service,
    build_memory_service,
    build_search_service,
    build_shared_file_reader,
    build_summary_service,
    build_text_edit_service,
    build_timeline_service,
    build_trash_service,
    build_url_download_service,
)
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig
from app.module.knowledge.exception.domain_error import (
    FileThumbnailNotFoundError,
    KnowledgeError,
)
from app.module.knowledge.protocol.embedding_quota_protocol import EmbeddingQuotaProtocol
from app.module.knowledge.protocol.text_generator_protocol import TextGeneratorProtocol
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
from app.module.knowledge.service.chat_upload_service import ChatUploadService
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.svg_rasterizer import (
    render_svg_for_reading,
    svg_renderer_version,
)
from app.module.knowledge.service.trash_service import TrashMoveOutcome, TrashService
from app.module.knowledge.service.url_download_service import UrlDownloadService
from app.module.mcp.dependencies import build_mcp_agent_service
from app.module.web_research.dependencies import build_web_research_service
from app.shared.byte_stream import StreamLimitExceeded, iterate_bytes
from app.shared.cpu_runner import state_cpu_runner
from app.shared.spooled_file import SpooledFile, spool_stream
from app.shared.svg_render import SVG_SOURCE_MAX_BYTES, SvgRendering

logger = logging.getLogger(__name__)


async def get_current_user_profile(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> UserProfile:
    """Load the acting account's display name and card list for a new conversation.

    Read in its own short session: the agent routes hold no request session.
    """
    database = cast(Database, request.app.state.db)
    async with database.user_session(user.user_id, user.role) as session:
        profile = await build_auth_service(session, request.app.state).get_profile(user.user_id)
    return UserProfile(
        # Only an explicitly chosen display name enters the prompt. The login
        # username remains a UI fallback and does not leak into every system
        # prompt before the user has filled in the profile.
        display_name=user.display_name,
        cards=tuple(
            UserProfileCard(title=card.title, content=card.content) for card in profile.cards
        ),
    )


async def get_chat_assignment(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> ChatAssignment | None:
    """Load both endpoint assignments in one short system session.

    ``app_user`` is an auth table outside RLS, so the read works without an
    owner-scoped private session. ``None`` means the
    ``app.state.agent_chat_generator`` test seam is active: the override
    replaces assignment resolution entirely, so no assignment row is required
    and the fake is never replaced by escalation. FastAPI caches this
    dependency per request, so the service and the model plan share one read.
    """
    if getattr(request.app.state, "agent_chat_generator", None) is not None:
        return None
    database = cast(Database, request.app.state.db)
    async with database.system_session() as session:
        assignment = await load_assignment(session, user.user_id)
    conversation_id = _path_conversation_id(request)
    approval_id = _path_int(request, "approval_id")
    if conversation_id is None and approval_id is not None:
        async with database.user_session(user.user_id, user.role) as session:
            conversation_id = await approval_conversation_id(
                session, user_id=user.user_id, approval_id=approval_id
            )
    return await _conversation_assignment(
        request.app.state,
        assignment,
        user_id=user.user_id,
        role=user.role,
        conversation_id=conversation_id,
    )


async def _conversation_assignment(
    state: State,
    assignment: ChatAssignment,
    *,
    user_id: int,
    role: str,
    conversation_id: int | None,
) -> ChatAssignment:
    """The assignment whose primary pair serves this conversation.

    The conversation's chosen endpoint (a schedule's, for a conversation a
    schedule owns), then the schedule slot, then the primary. The lookup is
    keyed on the conversation, so an approval resumed or a run retried by a
    request uses the same endpoint the worker used.
    """
    if conversation_id is None:
        return assignment
    async with cast(Database, state.db).user_session(user_id, role) as session:
        route = await load_conversation_route(
            session, user_id=user_id, conversation_id=conversation_id
        )
    return conversation_assignment(cast(AiRuntime, state.ai_runtime), assignment, route)


async def get_user_generator(
    request: Request,
    assignment: ChatAssignment | None = Depends(get_chat_assignment),
) -> UserGenerator:
    """Build the caller's primary-slot generator once per request.

    A test override wins before the assignment is consulted. Otherwise the
    generator is built from the assigned primary endpoint row only; a missing,
    inactive, or keyless endpoint yields ``NullTextGenerator`` and the service
    turns that into ``model_not_assigned`` or ``provider_inactive`` before the
    SSE response starts.
    """
    return _user_generator(request.app.state, assignment)


def _user_generator(state: State, assignment: ChatAssignment | None) -> UserGenerator:
    """The primary-slot generator from process state (the request path and the worker)."""
    runtime = cast(AiRuntime, state.ai_runtime)
    if assignment is None:
        override = getattr(state, "agent_chat_generator", None)
        assert override is not None
        # Test seam only: the conversation metadata keeps using the runtime
        # default so existing mechanics tests do not need assignment rows.
        chat_config = runtime.chat_config
        return UserGenerator(
            generator=cast(TextGeneratorProtocol, override),
            model=chat_config.model or "deepseek-flash",
            provider=chat_config.provider,
            effort=None,
            provider_config_id=None,
        )
    return build_user_text_generator(runtime, assignment, slot="primary")


def get_agent_chat_generator(
    generator: UserGenerator = Depends(get_user_generator),
) -> ChatGeneratorProtocol:
    """Return the resolved primary generator (or the test override)."""
    return cast(ChatGeneratorProtocol, generator.generator)


@dataclass(frozen=True)
class AgentModelPlan:
    """The primary endpoint plus its optional one-step escalation target.

    Every generator is built from the **same** endpoint row with a different
    model string, so escalation never changes keys, base URL, or provider. The
    plan is ``None`` for an unknown or top-tier model, which pins the account.
    """

    runtime: AiRuntime
    endpoint: ProviderConfig
    effort: str | None
    primary_model: str
    escalation_model: str
    # The account's explicit backup for the primary slot, if any. An escalated
    # client keeps it behind the new model so a failing escalation still
    # switches to the backup (which keeps its own configured model).
    backup: TextGeneratorProtocol | None = None
    # The backup row, so the escalated chain names it exactly as the
    # account's own chain does (``primary_backup:row=N:provider``).
    backup_row_id: int | None = None
    backup_provider: str | None = None
    user_id: int | None = None

    def next_model(self, current_model: str) -> str | None:
        """Return the one allowed target, or ``None`` once already escalated."""
        if current_model != self.primary_model:
            return None
        return self.escalation_model

    def generator_for(self, model: str) -> ChatGeneratorProtocol:
        """Build the escalated client on the same endpoint row (plus backup)."""
        config = self.endpoint.model_copy(update={"model": model, "reasoning_effort": self.effort})
        escalated = self.runtime.builder.build_text_generator(config)
        if self.backup is None:
            return cast(ChatGeneratorProtocol, escalated)
        return cast(
            ChatGeneratorProtocol,
            FallbackTextGenerator(
                [
                    (endpoint_label("primary", "primary", config), escalated),
                    (
                        chain_entry_name(
                            "primary", "backup", self.backup_row_id, self.backup_provider
                        ),
                        self.backup,
                    ),
                ],
                reporter=getattr(self.runtime, "reporter", None),
                log_context={"user_id": self.user_id, "slot": "primary"},
            ),
        )


def _next_escalation_model(primary_model: str, provider: str) -> str | None:
    """Return the nearest higher catalog tier served by the same row provider.

    Unknown models and top-tier models have no target. A tier with no catalog
    row for the endpoint's provider is skipped rather than crossing provider
    families, because the row holds exactly one key and base URL.
    """
    spec = spec_for(primary_model)
    if spec is None or spec.tier is None:
        return None
    for tier in TIER_ORDER[TIER_ORDER.index(spec.tier) + 1 :]:
        match = next(
            (
                candidate.model
                for candidate in MODEL_CATALOG.values()
                if candidate.tier == tier and candidate.provider == provider
            ),
            None,
        )
        if match is not None:
            return match
    return None


def get_agent_model_plan(
    request: Request,
    assignment: ChatAssignment | None = Depends(get_chat_assignment),
    generator: UserGenerator = Depends(get_user_generator),
) -> AgentModelPlan | None:
    """Build the escalation plan for a catalog-known, usable primary slot.

    The plan is absent for the test seam, an unassigned or broken slot, an
    unknown model, and a primary already at the top tier. In every one of those
    cases the model is pinned and no escalation is attempted.
    """
    return _model_plan(cast(AiRuntime, request.app.state.ai_runtime), assignment, generator)


def _model_plan(
    runtime: AiRuntime,
    assignment: ChatAssignment | None,
    generator: UserGenerator,
) -> AgentModelPlan | None:
    """The escalation plan from process state (the request path and the worker)."""
    if (
        assignment is None
        or generator.provider == "none"
        or generator.provider_config_id is None
        or not generator.model
    ):
        return None
    resolved = resolve_endpoint(runtime.chat_chain, generator.provider_config_id)
    if (
        resolved is None
        or not resolved.enabled
        or resolved.provider == "none"
        or not resolved.api_key
    ):
        return None
    escalation_model = _next_escalation_model(generator.model, resolved.provider)
    if escalation_model is None:
        return None
    return AgentModelPlan(
        runtime=runtime,
        endpoint=resolved,
        effort=generator.effort,
        primary_model=generator.model,
        escalation_model=escalation_model,
        backup=generator.backup_generator,
        backup_row_id=generator.backup_provider_config_id,
        backup_provider=generator.backup_provider,
        user_id=assignment.user_id,
    )


def with_account_limits(
    base: AgentRuntimeConfig,
    assignment: ChatAssignment,
) -> tuple[AgentRuntimeConfig, str | None]:
    """Apply the account's stored compaction threshold over the global snapshot.

    ``dataclasses.replace`` re-runs ``__post_init__``, so a value the snapshot
    rejects is not used. The caller logs the degradation and keeps the global
    snapshot; the assignment read surface reports ``invalid_threshold``.
    """
    threshold = assignment.compaction_threshold_tokens or base.compaction_threshold_tokens
    if threshold == base.compaction_threshold_tokens:
        return base, None
    try:
        return replace(base, compaction_threshold_tokens=threshold), None
    except ValueError:
        logger.warning(
            "invalid account agent limits user_id=%s; using the global snapshot",
            assignment.user_id,
        )
        return base, "invalid_threshold"


class _ToolServiceScope:
    """Open one owner-scoped database session and its services for one tool call.

    The account is captured when the scope is built, so a tool can never fall
    back to another user's RLS context. Every knowledge service is constructed
    with that ``user_id``; RLS remains the defense-in-depth boundary.
    """

    def __init__(
        self,
        state: State,
        *,
        user_id: int,
        role: str,
        conversation_id: int | None,
    ) -> None:
        self.state = state
        self.database = cast(Database, state.db)
        self.user_id = user_id
        self.role = role
        self.conversation_id = conversation_id

    def __call__(self) -> AbstractAsyncContextManager[AgentToolServices]:
        return self._scope()

    def _conversation_id(self) -> int | None:
        return self.conversation_id

    async def _companion_context(
        self,
        session: AsyncSession,
    ) -> CompanionContextContributorProtocol | None:
        """Bind the context contributor to the companion frozen in this conversation."""
        conversation_id = self._conversation_id()
        if conversation_id is None:
            return None
        return await _conversation_contributor(
            self.state,
            session,
            user_id=self.user_id,
            conversation_id=conversation_id,
            quota=AccountQuotaService(self.database, self.user_id),
        )

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[AgentToolServices]:
        async with self.database.user_session(self.user_id, self.role) as session:
            state = self.state
            companion_context = await self._companion_context(session)
            conversation_id = self._conversation_id()
            companion_memories = (
                await _conversation_own_memories(
                    state,
                    session,
                    user_id=self.user_id,
                    conversation_id=conversation_id,
                    quota=AccountQuotaService(self.database, self.user_id),
                )
                if conversation_id is not None
                else None
            )
            file_service = await build_file_service(
                state,
                session,
                user_id=self.user_id,
            )
            services = AgentToolServices(
                file_search_top_k=file_service.search_limits.file_search_top_k,
                memory_search_top_k=file_service.search_limits.memory_search_top_k,
                summary_search_top_k=file_service.search_limits.summary_search_top_k,
                search_service=build_search_service(
                    state,
                    session,
                    user_id=self.user_id,
                    role=self.role,
                    include_shared=True,
                ),
                file_service=file_service,
                memory_service=await build_memory_service(
                    state,
                    session,
                    user_id=self.user_id,
                ),
                summary_service=await build_summary_service(
                    state,
                    session,
                    user_id=self.user_id,
                ),
                # Her life stories join the pool only while she speaks.
                agent_memory_pool=await build_agent_memory_pool_service(
                    state,
                    session,
                    user_id=self.user_id,
                    life_story_companion=(
                        companion_memories.identity.ref if companion_memories is not None else None
                    ),
                ),
                timeline_service=build_timeline_service(
                    state,
                    session,
                    user_id=self.user_id,
                ),
                history_service=AgentHistoryMessageService(
                    database=self.database,
                    user_id=self.user_id,
                    role=self.role,
                    current_conversation_id=conversation_id,
                ),
                # Cross-module dependencies are only allowed in this assembly
                # root: the agent tool layer only sees
                # WebResearchServiceProtocol, and the web_research slice builds
                # the concrete implementation from app.state.ai_runtime (it opens
                # no database session).
                web_research_service=build_web_research_service(
                    state,
                    user_id=self.user_id,
                ),
                companion_context=companion_context,
                companion_memories=companion_memories,
                web_sources=(
                    WebSourceRepository(session, self.user_id, conversation_id)
                    if conversation_id is not None
                    else None
                ),
                image_reader=_FileImageReader(file_service),
                text_edit=build_text_edit_service(
                    state,
                    self.database,
                    user_id=self.user_id,
                    role=self.role,
                ),
                trash=_AgentTrash(
                    build_trash_service(state, session, user_id=self.user_id),
                    conversation_id=conversation_id,
                ),
                mover=build_file_move_service(file_service, session, user_id=self.user_id),
                shared_files=build_shared_file_reader(
                    session, user_id=self.user_id, file_service=file_service
                ),
                url_downloads=_AgentUrlDownloads(
                    build_url_download_service(
                        state,
                        self.database,
                        user_id=self.user_id,
                        role=self.role,
                        upload_limit=file_service.max_upload_bytes,
                    ),
                    conversation_id=conversation_id,
                    wakes_agent=cast(Settings, state.settings).agent_wakeup_enabled,
                ),
                schedules=build_schedule_service(session, self.user_id),
                server_timezone=cast(Settings, state.settings).timezone,
            )
            yield services


class _AgentUrlDownloads:
    """URL downloads bound to one tool call's conversation and run.

    With wake-ups on, a download names the calling run and asks to wake the
    agent; the knowledge slice's trigger records the wake-up when it ends.
    """

    def __init__(
        self,
        downloads: UrlDownloadService,
        *,
        conversation_id: int | None,
        wakes_agent: bool = False,
    ) -> None:
        self.downloads = downloads
        self.conversation_id = conversation_id
        self._wakes_agent = wakes_agent

    @property
    def wakes_agent(self) -> bool:
        return self._wakes_agent

    def plan(self, url: str, *, folder: str | None, file_name: str | None) -> UrlDownloadPlanSchema:
        return self.downloads.plan(url, folder=folder, file_name=file_name)

    async def enqueue(
        self,
        url: str,
        *,
        folder: str | None,
        file_name: str | None,
        conversation_id: int | None = None,
        origin_run_id: int | None = None,
    ) -> UrlDownloadSchema:
        conversation = conversation_id if conversation_id is not None else self.conversation_id
        return await self.downloads.enqueue(
            url,
            folder=folder,
            file_name=file_name,
            conversation_id=conversation,
            origin_run_id=origin_run_id,
            wake_agent=self._wakes_agent and conversation is not None and origin_run_id is not None,
        )


class _AgentTrash:
    """The paper basket bound to one tool call: moves are the agent's, in this conversation."""

    def __init__(self, trash: TrashService, *, conversation_id: int | None) -> None:
        self.trash = trash
        self.conversation_id = conversation_id

    async def delete_path(self, path: str) -> TrashMoveResultSchema:
        outcome = await self.trash.move_path_to_trash(
            path,
            deleted_by="agent",
            conversation_id=self.conversation_id,
        )
        return _move_result(outcome)

    async def delete_file(self, file_id: int) -> TrashMoveResultSchema:
        outcome = await self.trash.move_file_to_trash(
            file_id,
            deleted_by="agent",
            conversation_id=self.conversation_id,
        )
        return _move_result(outcome)

    async def file_id_at(self, path: str) -> int | None:
        return await self.trash.file_id_at(path)

    async def preview_delete(
        self,
        *,
        path: str | None,
        file_id: int | None,
    ) -> TrashMoveResultSchema:
        if file_id is not None:
            return await self.trash.dry_run(lambda: self.delete_file(file_id))
        assert path is not None
        return await self.trash.dry_run(lambda: self.delete_path(path))

    async def preview_restore(self, ref: str) -> TrashRestoreResultSchema:
        return await self.trash.dry_run(lambda: self.trash.restore_ref(ref))

    async def browse(self, path: str) -> TrashBrowseSchema:
        return await self.trash.browse(path)

    async def search(self, query: str, path: str) -> TrashSearchSchema:
        return await self.trash.search(query, path)

    async def restore(self, ref: str) -> TrashRestoreResultSchema:
        return await self.trash.restore_ref(ref)


def _move_result(outcome: TrashMoveOutcome) -> TrashMoveResultSchema:
    return TrashMoveResultSchema(
        entries=outcome.entries,
        deleted_files=len(outcome.deleted_file_ids),
        deleted_folders=outcome.deleted_folders,
        fingerprint=outcome.fingerprint,
    )


class _LibrarianAccessReader:
    """Read the account's Librarian access switches in a short owner session."""

    def __init__(self, database: Database, *, user_id: int, role: str) -> None:
        self.database = database
        self.user_id = user_id
        self.role = role

    async def current(self) -> LibrarianAccess:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await LibrarianAccessRepository(session, self.user_id).get()


def get_librarian_access_service(
    user: UserSchema = Depends(require_authenticated),
    session: AsyncSession = Depends(get_db_session),
) -> LibrarianAccessService:
    """The signed-in account's own Librarian access switches (owner-only RLS)."""
    return LibrarianAccessService(LibrarianAccessRepository(session, user.user_id))


class _FileImageReader:
    """Read archive image bytes through one owner's file service.

    The file service resolves every id through the owner-scoped file
    repository inside the caller's RLS session, so another account's file and
    a shared-with-me file raise the ordinary not-found error. Originals
    stream through the storage API into a spooled temporary file (removed
    on exit) and the stream stops at ``max_bytes``.
    """

    def __init__(self, file_service: FileService) -> None:
        self.file_service = file_service

    @asynccontextmanager
    async def spool_original(
        self,
        file_id: int,
        *,
        max_bytes: int,
    ) -> AsyncIterator[SpooledFile]:
        original = await self.file_service.get_original_or_pending(file_id)
        stream = await self.file_service.open_original(original)
        try:
            if stream.total_size > max_bytes:
                raise ToolImageRenderError("source_too_large")
            suffix = PurePosixPath(original.file_name).suffix.lower()
            try:
                async with spool_stream(stream, suffix=suffix, limit=max_bytes) as spooled:
                    yield spooled
            except StreamLimitExceeded as exc:
                raise ToolImageRenderError("source_too_large") from exc
        finally:
            await stream.aclose()

    async def read_thumbnail(self, file_id: int) -> StoredThumbnail | None:
        try:
            thumbnail = await self.file_service.read_thumbnail(file_id)
        except FileThumbnailNotFoundError:
            return None
        return StoredThumbnail(data=thumbnail.data, sha256=thumbnail.sha256)

    async def original_hash(self, file_id: int) -> str:
        original = await self.file_service.get_original(file_id)
        return original.content_hash


# The archive's default avatar (the plain assistant's portrait) and each preset
# librarian's own portrait, as the SPA serves them. The built bundle is tried
# first (the container image), then the source tree (development and tests).
DEFAULT_AVATAR_ASSET = "icon-512.png"
PRESET_PORTRAIT_ASSET = "companions/{preset}/portrait.avif"
_PRESET_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_CUSTOM_ID = re.compile(r"^[1-9][0-9]{0,17}$")


class _MailImageSource:
    """Read the pictures an HTML mail embeds, each in a short owner session.

    A library image is resolved through the owner's file service: only the
    account's own published or reserved, non-deleted files count, so another
    account's file and a shared-with-me file are simply not found (shared
    files are never embedded). The avatar is the portrait of whoever speaks in
    the conversation now: a preset librarian's own portrait, a custom
    companion's first idle frame, or the archive's default avatar for the
    plain assistant. The user avatar is the run owner's own profile picture
    (archive-tools-v49), never another account's.
    """

    def __init__(self, state: State, *, user_id: int, role: str) -> None:
        self.state = state
        self.database = cast(Database, state.db)
        self.user_id = user_id
        self.role = role

    def _asset_dirs(self) -> list[Path]:
        settings = getattr(self.state, "settings", None)
        dirs = [REPOSITORY_ROOT / "frontend" / "public"]
        if isinstance(settings, Settings):
            dirs.insert(0, settings.static_dir)
        override = getattr(self.state, "mail_avatar_asset_dir", None)
        if isinstance(override, Path):
            dirs.insert(0, override)
        return dirs

    async def _asset(self, relative: str) -> bytes | None:
        for directory in self._asset_dirs():
            path = directory / relative
            if await asyncio.to_thread(path.is_file):
                return await asyncio.to_thread(path.read_bytes)
        return None

    async def library_image(self, file_id: int) -> MailImageSource:
        missing = MailImageError(
            f"File {file_id} is not in the person's File Library (or it is in the paper "
            "basket). Only the person's own image files can be embedded; find the file "
            "id with a library search or listing."
        )
        try:
            async with self.database.user_session(self.user_id, self.role) as session:
                file_service = await build_file_service(self.state, session, user_id=self.user_id)
                briefs = await file_service.file_briefs([file_id])
                if not briefs:
                    raise missing
                brief = briefs[0]
                mime_type = (brief.mime_type or "").lower()
                svg = mime_type == "image/svg+xml" or brief.file_name.lower().endswith(".svg")
                if not (mime_type.startswith("image/") or svg):
                    raise MailImageError(
                        f"File {file_id} ({brief.file_name}) is {mime_type or 'not an image'}; "
                        "only image files can be embedded in a message."
                    )
                limit = SVG_SOURCE_MAX_BYTES if svg else MAIL_IMAGE_MAX_SOURCE_BYTES
                reader = _FileImageReader(file_service)
                async with reader.spool_original(file_id, max_bytes=limit) as spooled:
                    data = await asyncio.to_thread(spooled.path.read_bytes)
        except ToolImageRenderError:
            raise MailImageError(f"File {file_id} is too large to embed in a message.") from None
        except KnowledgeError:
            raise missing from None
        return MailImageSource(
            data=data,
            file_name=brief.file_name,
            svg=svg,
            card={"kind": "file", "file_id": file_id, "file_name": brief.file_name},
        )

    async def avatar(self, conversation_id: int | None) -> MailImageSource:
        current: dict[str, str] | None = None
        portrait: tuple[bytes, str, int, str] | None = None
        if conversation_id is not None:
            async with self.database.user_session(self.user_id, self.role) as session:
                current = await CompanionContextRepository(session, self.user_id).current(
                    conversation_id
                )
                kind, _, reference = (current or {}).get("ref", "").partition(":")
                if kind == "custom" and _CUSTOM_ID.fullmatch(reference):
                    portrait = await read_companion_portrait(
                        self.state, session, user_id=self.user_id, companion_id=int(reference)
                    )
        ref = (current or {}).get("ref", "")
        name = (current or {}).get("name", "") or ref
        kind, _, reference = ref.partition(":")
        if kind == "preset" and _PRESET_ID.fullmatch(reference):
            data = await self._asset(PRESET_PORTRAIT_ASSET.format(preset=reference))
            if data is not None:
                return MailImageSource(
                    data=data,
                    file_name=name or reference,
                    card={
                        "kind": "avatar",
                        "source": "preset",
                        "preset_id": reference,
                        "name": name,
                    },
                )
        if portrait is not None:
            data, companion_name, frame_id, version = portrait
            return MailImageSource(
                data=data,
                file_name=companion_name,
                card={
                    "kind": "avatar",
                    "source": "custom",
                    "companion_id": int(reference),
                    "frame_id": frame_id,
                    "version": version,
                    "name": companion_name,
                },
            )
        data = await self._asset(DEFAULT_AVATAR_ASSET)
        if data is None:
            raise MailImageError("The archive's avatar picture is not available here.")
        return MailImageSource(
            data=data,
            file_name="avatar",
            card={"kind": "avatar", "source": "default", "name": ""},
        )

    async def user_avatar(self) -> MailImageSource:
        try:
            async with self.database.user_session(self.user_id, self.role) as session:
                avatar = await read_own_avatar(
                    self.state, session, user_id=self.user_id, role=self.role
                )
        except AvatarStorageError:
            raise MailImageError(
                "The person's profile picture could not be read right now; try again "
                "later or leave the image out."
            ) from None
        if avatar is None:
            raise MailImageError("The person's account could not be read.")
        if avatar.data is None:
            # No profile picture: the person's name stands in for it as text.
            return MailImageSource(
                data=b"",
                file_name="avatar",
                card={"kind": "user_avatar", "user_id": self.user_id},
                fallback_name=avatar.name,
            )
        return MailImageSource(
            data=avatar.data,
            file_name="avatar",
            card={"kind": "user_avatar", "user_id": self.user_id, "version": avatar.version},
        )


class _ChatFileCatalog:
    """Resolve chat file ids through the owner's file service in a short session."""

    def __init__(self, state: State, *, user_id: int, role: str) -> None:
        self.state = state
        self.database = cast(Database, state.db)
        self.user_id = user_id
        self.role = role

    async def describe(self, file_ids: Sequence[int]) -> dict[int, ChatFileInfo]:
        if not file_ids:
            return {}
        async with self.database.user_session(self.user_id, self.role) as session:
            file_service = await build_file_service(self.state, session, user_id=self.user_id)
            briefs = await file_service.file_briefs(file_ids)
        return {
            brief.id: ChatFileInfo(
                file_id=brief.id,
                file_name=brief.file_name,
                mime_type=brief.mime_type,
                size_bytes=brief.size_bytes,
            )
            for brief in briefs
        }


class _ChatUploadImporter:
    """Save bytes through the knowledge slice's chat-upload path."""

    def __init__(self, service: ChatUploadService) -> None:
        self.service = service

    async def upload_bytes(self, *, file_name: str, data: bytes, mime_type: str) -> int:
        uploaded = await self.service.upload(
            file_name=file_name,
            chunks=iterate_bytes(data),
            content_type=mime_type,
        )
        return uploaded.file_id


def build_chat_upload_backfill(state: State) -> ChatUploadBackfill:
    """Compose the one-time move of retired chat images (worker entrypoint)."""

    async def importer(session: AsyncSession, user_id: int) -> ChatUploadImporterProtocol:
        service = await build_chat_upload_service(state, session, user_id=user_id)
        return _ChatUploadImporter(service)

    return ChatUploadBackfill(
        database=cast(Database, state.db),
        storage=cast(BackfillStorageProtocol, state.storage),
        importer_factory=importer,
        ledger_factory=ChatUploadBackfillRepository,
        discover=lambda after_id, limit: open_backfill_refs(
            cast(Database, state.db),
            after_id=after_id,
            limit=limit,
        ),
    )


class _SvgRenderer:
    """The knowledge slice's sandboxed resvg child at the agent's size tier."""

    @property
    def version(self) -> str:
        return svg_renderer_version()

    def render(self, data: bytes | None) -> SvgRendering:
        return render_svg_for_reading(data)


class _ToolImageReaderScope:
    """Open one owner-scoped session for replaying read_file image renditions."""

    def __init__(self, state: State, *, user_id: int, role: str) -> None:
        self.state = state
        self.database = cast(Database, state.db)
        self.user_id = user_id
        self.role = role

    def __call__(self) -> AbstractAsyncContextManager[ToolImageReaderProtocol]:
        return self._scope()

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[ToolImageReaderProtocol]:
        async with self.database.user_session(self.user_id, self.role) as session:
            file_service = await build_file_service(
                self.state,
                session,
                user_id=self.user_id,
            )
            yield _FileImageReader(file_service)


def _vision_override(
    state: State,
    runtime: AiRuntime,
    user_generator: UserGenerator,
    *,
    test_seam: bool,
) -> bool | None:
    """Return the endpoint row's explicit image-input setting, if any.

    ``None`` means automatic: the model catalog, then the provider kind,
    decides per model. The test seam may set ``app.state.agent_vision_override``.
    """
    if test_seam:
        override = getattr(state, "agent_vision_override", None)
        return override if isinstance(override, bool) else None
    if user_generator.provider_config_id is None:
        return None
    resolved = resolve_endpoint(runtime.chat_chain, user_generator.provider_config_id)
    return resolved.supports_vision if resolved is not None else None


async def _conversation_contributor(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    quota: EmbeddingQuotaProtocol | None = None,
    speaker: SpeakerOverride | None = None,
) -> CompanionContextContributorProtocol | None:
    """Return the contributor for the conversation's current companion.

    ``speaker`` names the new librarian on a switch turn, whose handoff is not
    stored yet; the plain archive assistant (``ref`` ``None``) offers nothing.
    """
    if speaker is not None:
        if speaker.ref is None:
            return None
        ref, name, locale = speaker.ref, speaker.name or speaker.ref, speaker.locale
    else:
        identity = await CompanionContextRepository(
            session,
            user_id,
        ).conversation_identity(conversation_id)
        if identity is None:
            return None
        ref, name, locale = identity
    return _ContextContributorAdapter(
        build_companion_context_contributor(
            state,
            session,
            user_id=user_id,
            companion_ref=ref,
            locale=normalize_locale(locale),
            pool=await build_agent_memory_pool_service(
                state, session, user_id=user_id, life_story_companion=ref, quota=quota
            ),
        ),
        owner=name or ref,
    )


class _OwnMemoriesAdapter:
    """Map the companion slice's recall onto the agent's own-memories port.

    Only what is the librarian's alone comes through here (her identity, her
    guidance, and root's cutoff for past replies). Her memories themselves,
    the life stories she wrote for this person included, are the account's
    agent memory pool, which the tools read directly.
    """

    def __init__(self, recall: CompanionLoreRecall, identity: CompanionIdentity) -> None:
        self.recall = recall
        self.identity = identity

    async def guidance(self) -> str:
        return await self.recall.guidance()

    async def said_since(self) -> datetime | None:
        return await self.recall.said_since()


async def _conversation_own_memories(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    quota: AccountQuotaService | None = None,
) -> CompanionOwnMemoriesProtocol | None:
    """Return the current companion's own memories for her own look-ups."""
    identity = await CompanionContextRepository(
        session,
        user_id,
    ).conversation_identity(conversation_id)
    if identity is None:
        return None
    ref, name, locale = identity
    recall = build_lore_recall(
        state,
        session,
        user_id=user_id,
        companion_ref=ref,
        locale=normalize_locale(locale),
        pool=await build_agent_memory_pool_service(
            state, session, user_id=user_id, life_story_companion=ref
        ),
    )
    return _OwnMemoriesAdapter(recall, CompanionIdentity(ref=ref, name=name or ref))


class _ContextContributorAdapter:
    """Map the agent's context signal onto the companion slice's contributor."""

    def __init__(self, contributor: CompanionContextContributor, *, owner: str) -> None:
        self.contributor = contributor
        self.owner = owner

    async def contribute(self, signal: ContextSignal) -> list[ContextContribution]:
        recalled = await self.contributor.contribute(
            site=signal.site,
            text=signal.text,
            query=signal.query,
            offered=signal.offered_this_run,
        )
        return [
            ContextContribution(
                id=item.id,
                weight=item.weight,
                text=item.text,
                moment=item.moment,
                guidance=item.guidance,
                owner=self.owner,
                title=item.title,
                story=item.origin == "story",
                life_story=item.origin == "life_story",
            )
            for item in recalled
        ]


class _MessageContextContributor:
    """Offer companion memories for a new message in a short owner session."""

    def __init__(self, database: Database, state: State, *, user_id: int, role: str) -> None:
        self.database = database
        self.state = state
        self.user_id = user_id
        self.role = role

    async def contribute(self, signal: ContextSignal) -> list[ContextContribution]:
        # Read the embedding allowance before the owner session and record the
        # recall's embedding after it, so the session never waits on a second
        # connection (every message starts here; a burst would drain the pool).
        quota = await AccountQuotaService(self.database, self.user_id).deferred_embedding()
        try:
            async with self.database.user_session(self.user_id, self.role) as session:
                contributor = await _conversation_contributor(
                    self.state,
                    session,
                    user_id=self.user_id,
                    conversation_id=signal.conversation_id,
                    quota=quota,
                    speaker=signal.speaker,
                )
                if contributor is None:
                    return []
                return await contributor.contribute(signal)
        finally:
            await quota.flush()


class _CompanionPersonaLoader:
    """Resolve the active companion persona in a short owner session."""

    def __init__(self, database: Database, state: State, *, user_id: int, role: str) -> None:
        self.database = database
        self.state = state
        self.user_id = user_id
        self.role = role

    async def __call__(self, locale: str | None) -> CompanionPersona | None:
        story_locale = normalize_locale(locale)
        # The content, config, and policy providers cache what they read in
        # their own short sessions. Warm them first so the story service's
        # calls below are served from memory and no second connection is
        # taken while this session holds one.
        await build_content_provider(self.state).enabled_preset_ids()
        await build_content_provider(self.state).global_default_preset_id()
        await build_story_config_provider(self.state).load(self.user_id)
        await build_policy_provider(self.state).load(self.user_id)
        async with self.database.user_session(self.user_id, self.role) as session:
            active = await build_companion_story_service(
                session,
                user_id=self.user_id,
                state=self.state,
            ).active_companion(story_locale)
        if active is None:
            return None
        return CompanionPersona(
            ref=active.ref,
            name=active.name,
            locale=active.locale,
            content=render_persona_section(
                active.persona,
                await build_story_config_provider(self.state).load(self.user_id),
            ),
        )


class _CompanionHandoff:
    """Resolve a conversation's current companion and the account's choice."""

    def __init__(self, database: Database, state: State, *, user_id: int, role: str) -> None:
        self.database = database
        self.state = state
        self.user_id = user_id
        self.role = role
        self.loader = _CompanionPersonaLoader(database, state, user_id=user_id, role=role)

    async def current(self, conversation_id: int) -> dict[str, str] | None:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await CompanionContextRepository(session, self.user_id).current(conversation_id)

    async def active(self, locale: str | None) -> CompanionPersona | None:
        return await self.loader(locale)

    async def guidance_version(self, conversation_id: int) -> str | None:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await CompanionContextRepository(session, self.user_id).guidance_version(
                conversation_id
            )

    async def relationship(self, conversation_id: int) -> RelationshipFacts | None:
        """Return the current librarian's bond with this account, read fresh."""
        async with self.database.user_session(self.user_id, self.role) as session:
            identity = await CompanionContextRepository(
                session,
                self.user_id,
            ).conversation_identity(conversation_id)
            if identity is None:
                return None
            ref, name, _locale = identity
            bond = await build_companion_story_service(
                session,
                user_id=self.user_id,
                state=self.state,
            ).bond(ref)
        return RelationshipFacts(
            companion_name=name or ref,
            first_met_at=bond.first_met_at,
            conversations=bond.conversations,
        )


class _CompanionRunObserver:
    """Count completed runs toward the conversation companion's bond."""

    def __init__(self, database: Database, state: State, *, user_id: int, role: str) -> None:
        self.database = database
        self.state = state
        self.user_id = user_id
        self.role = role

    async def run_completed(self, conversation_id: int) -> None:
        async with self.database.user_session(self.user_id, self.role) as session:
            frozen = await CompanionContextRepository(
                session,
                self.user_id,
            ).conversation_companion(conversation_id)
            if frozen is None:
                return
            companion_ref, locale = frozen
            await record_companion_run(
                self.state,
                session,
                user_id=self.user_id,
                companion_ref=companion_ref,
                locale=locale,
                conversation_id=conversation_id,
            )


def get_companion_persona_loader(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
) -> CompanionPersonaLoaderProtocol:
    """Return the loader that freezes the active companion into a new conversation."""
    database = cast(Database, request.app.state.db)
    return _CompanionPersonaLoader(
        database,
        request.app.state,
        user_id=user.user_id,
        role=user.role,
    )


async def load_agent_runtime_config(database: Database) -> AgentRuntimeConfig:
    """Load one immutable global config snapshot in a short-lived session.

    The configuration table is global, so the read uses the system scope rather
    than an owner scope. Both HTTP dependencies and the background cleanup loop
    use this loader.
    """
    async with database.system_session() as session:
        service = AgentSettingsService(AgentConfigRepository(session))
        return await service.get_runtime_config()


async def get_agent_runtime_config(request: Request) -> AgentRuntimeConfig:
    """Load one immutable global config snapshot before a request proceeds.

    This dependency deliberately does not use the request-scoped session: the
    snapshot is read and committed before an SSE response starts, so no database
    connection is held for the lifetime of the stream.
    """
    database = cast(Database, request.app.state.db)
    return await load_agent_runtime_config(database)


def get_system_prompt_service(request: Request) -> SystemPromptService:
    """The global section service for a request (see ``build_system_prompt_service``)."""
    return build_system_prompt_service(request.app.state)


def build_system_prompt_service(state: State) -> SystemPromptService:
    """Build the global section service on the app cache and system sessions.

    The cache is injected through the agent slice's own
    ``SystemPromptCacheProtocol`` so the service never imports another slice's
    protocol. The version scope is managed by the service; this only wires
    ``app.state.cache`` in. Reads are global; writes are only reachable from the
    root-guarded system-prompt router.
    """
    database = cast(Database, state.db)
    cache = cast(SystemPromptCacheProtocol, state.cache)
    return SystemPromptService(
        repository=SystemPromptRepository(database),
        cache=cache,
    )


def get_system_prompt_admin_service(
    _root: UserSchema = Depends(require_root),
    service: SystemPromptService = Depends(get_system_prompt_service),
) -> SystemPromptService:
    """Expose the global prompt service to the root-only admin surface."""
    return service


def get_app_settings(request: Request) -> Settings:
    """Expose the resolved application settings to agent HTTP adapters."""
    return cast(Settings, request.app.state.settings)


def get_history_message_service(
    request: Request,
    user: UserSchema = Depends(require_authenticated),
) -> AgentHistoryMessageService:
    """Build an owner-bound read-only service for one cited message.

    The service opens its own short owner-scoped session, so the HTTP route does
    not need the request-scoped database transaction.
    """
    return AgentHistoryMessageService(
        database=cast(Database, request.app.state.db),
        user_id=user.user_id,
        role=user.role,
    )


def get_agent_service(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
    config: AgentRuntimeConfig = Depends(get_agent_runtime_config),
    assignment: ChatAssignment | None = Depends(get_chat_assignment),
    user_generator: UserGenerator = Depends(get_user_generator),
    model_plan: AgentModelPlan | None = Depends(get_agent_model_plan),
) -> AgentService:
    """Build an owner-bound agent service for one authenticated request.

    The repository captures ``user_id``/``role``; every short transaction in the
    JSON request and the later SSE stream therefore runs with the same account's
    RLS context. A service instance is never reused for another account.

    Provider and model come from the account's assigned primary endpoint, never
    from ``runtime.chat_config``. The test seam keeps the historical
    runtime-default metadata so conversation mechanics tests do not need
    assignment rows.
    """
    return build_agent_service(
        request.app.state,
        user_id=user.user_id,
        role=user.role,
        conversation_id=_path_conversation_id(request),
        config=config,
        assignment=assignment,
        user_generator=user_generator,
        model_plan=model_plan,
    )


class _EndpointChoice:
    """Resolve a conversation's chosen endpoint against the account's list.

    Selectable means granted to the account or assigned to one of its slots;
    the endpoint must also be usable (active, keyed, with a model) now.
    """

    def __init__(self, runtime: AiRuntime, assignment: ChatAssignment) -> None:
        self._runtime = runtime
        self._assignment = assignment

    def choose(self, endpoint_id: int) -> EndpointChoice:
        endpoint = None
        if endpoint_id in self._assignment.selectable_endpoint_ids():
            endpoint = usable_endpoint(self._runtime, SlotValues(row_id=endpoint_id))
        if endpoint is None or endpoint.row_id is None:
            raise AgentEndpointNotSelectableError(endpoint_id)
        return EndpointChoice(
            endpoint_id=endpoint.row_id,
            provider=endpoint.provider,
            model=endpoint.model or "",
            label=endpoint.label,
        )


def _path_conversation_id(request: Request) -> int | None:
    return _path_int(request, "conversation_id")


def _path_int(request: Request, name: str) -> int | None:
    raw = request.path_params.get(name)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def build_agent_service(
    state: State,
    *,
    user_id: int,
    role: str,
    conversation_id: int | None,
    config: AgentRuntimeConfig,
    assignment: ChatAssignment | None,
    user_generator: UserGenerator,
    model_plan: AgentModelPlan | None,
) -> AgentService:
    """Compose one account's agent service from process state, with no request.

    ``get_agent_service`` calls it for a request; the worker's headless-run
    executor calls it (through ``build_headless_agent_service``) for a run
    nobody is watching. ``conversation_id`` binds the tool scope (web-source
    numbering, companion context, downloads) to the conversation.
    """
    chat_generator = cast(ChatGeneratorProtocol, user_generator.generator)
    runtime = cast(AiRuntime, state.ai_runtime)
    effective_config = config
    display_label = ""
    # The chain entry name of the primary endpoint row, recorded with each
    # reply so a provider-reported input count is reused only by the same
    # endpoint and model.
    endpoint_name = ""
    if assignment is None:
        chat_config = runtime.chat_config
        provider = chat_config.provider
        if provider not in {"deepseek", "openai-compatible", "anthropic", "openai", "gemini"}:
            provider = "deepseek"
        model = chat_config.model or "deepseek-flash"
        # With no active chat row the runtime reports provider "none"; the
        # test seam keeps describing its DeepSeek stand-in.
        active_provider = provider
        model_status = "assigned"
    else:
        provider = user_generator.provider
        model = user_generator.model
        active_provider = user_generator.provider
        if user_generator.provider_config_id is not None:
            endpoint = resolve_endpoint(runtime.chat_chain, user_generator.provider_config_id)
            # The endpoint's label names it in a failure card; never a key.
            display_label = endpoint.label if endpoint is not None else ""
            if endpoint is not None:
                endpoint_name = endpoint_label("primary", "primary", endpoint)
        effective_config, degraded = with_account_limits(config, assignment)
        if degraded is not None:
            logger.warning(
                "agent account limits degraded user_id=%s reason=%s",
                assignment.user_id,
                degraded,
            )
        if isinstance(user_generator.generator, NullTextGenerator):
            values = slot_values(assignment, "primary")
            model_status = "missing" if values.row_id is None else "inactive"
        else:
            model_status = "assigned"
    database = cast(Database, state.db)
    repository = AgentRepository(
        database,
        user_id=user_id,
        role=role,
    )
    tool_images = ToolImageService(
        user_id=user_id,
        reader_scope=_ToolImageReaderScope(state, user_id=user_id, role=role),
        svg_renderer=_SvgRenderer(),
        render_cache=cast(RenderCacheProtocol, state.cache),
    )
    # The account's own MCP Library; it opens its own short owner-scoped
    # sessions and never holds one across a remote call.
    mcp = build_mcp_agent_service(state, user_id=user_id, role=role)
    tool_registry = AgentToolRegistry(
        _ToolServiceScope(state, user_id=user_id, role=role, conversation_id=conversation_id),
        tool_images=tool_images,
        mcp=mcp,
        # The account's own "ask before" switches, read when a file change is
        # about to run, so a change in Settings applies to the next call.
        librarian_access=_LibrarianAccessReader(database, user_id=user_id, role=role),
        # The account's own linked Google account (Gmail, Calendar, Contacts); it
        # opens its own short owner-scoped sessions like the MCP Library.
        google=build_google_agent_service(state, user_id=user_id, role=role),
        # Inline images of HTML mail: the person's own library images and the
        # speaker's portrait (archive-tools-v48), and the person's own profile
        # picture (v49), read in short owner sessions.
        mail_images=MailImageService(
            _MailImageSource(state, user_id=user_id, role=role),
            svg_renderer=_SvgRenderer(),
        ),
    )
    companion_observer = _CompanionRunObserver(
        database,
        state,
        user_id=user_id,
        role=role,
    )
    settings = cast(Settings, state.settings)
    quota = AccountQuotaService(database, user_id)
    return AgentService(
        repository=repository,
        chat_generator=chat_generator,
        tool_registry=tool_registry,
        default_provider=provider,
        default_model=model,
        endpoint_choice=_EndpointChoice(runtime, assignment) if assignment is not None else None,
        config=effective_config,
        system_prompt_service=build_system_prompt_service(state),
        chat_files=ChatFileService(
            catalog=_ChatFileCatalog(state, user_id=user_id, role=role),
            tool_images=tool_images,
            max_per_message=MAX_CHAT_FILES_PER_MESSAGE,
        ),
        server_timezone=settings.timezone,
        active_provider=active_provider,
        model_plan=model_plan,
        model_status=model_status,
        endpoint_label=display_label,
        endpoint_name=endpoint_name,
        web_search_provider=_available_web_provider(
            runtime.web_search_config,
            runtime.web_search_client,
        ),
        web_fetch_provider=_available_web_provider(
            runtime.web_fetch_config,
            runtime.web_fetch_client,
        ),
        quota=quota,
        companion_runs=companion_observer,
        companion_context=_MessageContextContributor(
            database,
            state,
            user_id=user_id,
            role=role,
        ),
        cpu_runner=state_cpu_runner(state),
        companion_handoff=_CompanionHandoff(
            database,
            state,
            user_id=user_id,
            role=role,
        ),
        tool_images=tool_images,
        vision_override=_vision_override(
            state,
            runtime,
            user_generator,
            test_seam=assignment is None,
        ),
        # Test seam: a short deadline exercises the compaction-turn timeout.
        compaction_timeout_seconds=float(
            getattr(
                state,
                "agent_compaction_timeout_seconds",
                SELF_COMPACTION_TIMEOUT_SECONDS,
            )
        ),
        tool_search=_tool_search_service(state, settings, runtime, mcp, quota),
        code_sandbox=state_code_sandbox(state, settings),
        code_limits=code_limits(settings),
    )


def code_limits(settings: Settings) -> CodeLimits:
    """Each run_code program's limits (``APSOR_AGENT_CODE_*``)."""
    return CodeLimits(
        max_duration_seconds=settings.agent_code_max_duration_seconds,
        max_memory_bytes=settings.agent_code_max_memory_mb * 1024 * 1024,
        max_tool_calls=settings.agent_code_max_tool_calls,
        max_code_chars=settings.agent_code_max_chars,
    )


def state_code_sandbox(state: State, settings: Settings) -> MontyCodeSandbox:
    """The process's sandbox pool; a state the bootstrap did not open gets one.

    The pool starts its workers lazily, so building it costs nothing.
    """
    sandbox = getattr(state, "code_sandbox", None)
    if not isinstance(sandbox, MontyCodeSandbox):
        sandbox = build_code_sandbox(settings)
        state.code_sandbox = sandbox
    return sandbox


def _tool_search_service(
    state: State,
    settings: Settings,
    runtime: AiRuntime,
    mcp: McpAgentToolsProtocol,
    quota: AccountQuotaService,
) -> ToolSearchService:
    """The tool search every run reaches its tools through.

    It ranks with the runtime embedder archive search uses.
    """
    return ToolSearchService(
        embedder=runtime.embedder,
        mcp=mcp,
        max_results=settings.agent_tool_search_max_results,
        quota=quota,
        cpu_runner=state_cpu_runner(state),
    )


async def build_headless_agent_service(
    state: State,
    *,
    user_id: int,
    role: str,
    conversation_id: int,
) -> AgentService:
    """Compose the owner's agent service for a headless run (worker, no request).

    It resolves exactly what a request does, in the same order: the account's
    endpoint assignment (or the ``agent_chat_generator`` test seam), the
    primary generator and its escalation plan, and a fresh runtime snapshot.
    """
    assignment: ChatAssignment | None = None
    if getattr(state, "agent_chat_generator", None) is None:
        async with cast(Database, state.db).system_session() as session:
            assignment = await load_assignment(session, user_id)
        assignment = await _conversation_assignment(
            state,
            assignment,
            user_id=user_id,
            role=role,
            conversation_id=conversation_id,
        )
    generator = _user_generator(state, assignment)
    return build_agent_service(
        state,
        user_id=user_id,
        role=role,
        conversation_id=conversation_id,
        config=await load_agent_runtime_config(cast(Database, state.db)),
        assignment=assignment,
        user_generator=generator,
        model_plan=_model_plan(cast(AiRuntime, state.ai_runtime), assignment, generator),
    )


def _run_event_bus(state: State) -> RunEventBusProtocol:
    bus = getattr(state, "agent_run_bus", None)
    return cast(RunEventBusProtocol, bus) if bus is not None else NullRunEventBus()


def build_run_attach_service(
    state: State,
    agent_service: AgentService,
) -> AgentRunAttachService:
    """The attach stream of one account's runs over the live run bus."""
    return AgentRunAttachService(agent_service=agent_service, bus=_run_event_bus(state))


def get_run_attach_service(
    request: Request,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentRunAttachService:
    return build_run_attach_service(request.app.state, agent_service)


def build_headless_run_executor(state: State) -> HeadlessRunExecutor:
    """Compose the worker's headless-run loop.

    Claims and lease recovery run in the maintenance session (ids only); each
    run then executes with the owner's own agent service.
    """
    settings = cast(Settings, state.settings)
    database = cast(Database, state.db)

    async def service_factory(user_id: int, role: str, conversation_id: int) -> AgentService:
        return await build_headless_agent_service(
            state, user_id=user_id, role=role, conversation_id=conversation_id
        )

    return HeadlessRunExecutor(
        maintenance_scope=database.maintenance_session,
        queue=AgentRunQueueRepository,
        service_factory=service_factory,
        bus=_run_event_bus(state),
        lease=timedelta(seconds=settings.agent_headless_lease_seconds),
        poll_seconds=settings.agent_wakeup_poll_seconds,
        concurrency=settings.agent_headless_concurrency,
    )


class _DownloadWorkProbe:
    """The knowledge slice's downloads, as background work of an agent run."""

    def __init__(self, downloads: UrlDownloadService) -> None:
        self.downloads = downloads

    async def unfinished(self, origin_run_id: int) -> list[UnfinishedWork]:
        return [
            UnfinishedWork(download_id=item.id, url=item.url, path=item.target_path)
            for item in await self.downloads.unfinished_for_run(origin_run_id)
        ]


def build_wakeup_dispatcher(
    state: State,
    *,
    on_run_created: Callable[[], None] | None = None,
) -> WakeupDispatcher:
    """Compose the worker's wake-up dispatcher (``APSOR_AGENT_WAKEUP_*``)."""
    settings = cast(Settings, state.settings)
    database = cast(Database, state.db)

    def probe(user_id: int, role: str) -> BackgroundWorkProbeProtocol:
        return _DownloadWorkProbe(
            build_url_download_service(state, database, user_id=user_id, role=role)
        )

    return WakeupDispatcher(
        maintenance_scope=database.maintenance_session,
        owner_scope=database.user_session,
        queue=AgentWakeupQueueRepository,
        repository=AgentWakeupRepository,
        probe=probe,
        quota=lambda user_id: AccountQuotaService(database, user_id),
        barrier_ttl=timedelta(
            seconds=settings.url_download_total_timeout_seconds
            + settings.agent_wakeup_barrier_margin_seconds
        ),
        retry=timedelta(seconds=settings.agent_wakeup_retry_seconds),
        lease=timedelta(seconds=max(30.0, settings.agent_headless_lease_seconds)),
        server_timezone=settings.timezone,
        enabled=settings.agent_wakeup_enabled,
        poll_seconds=settings.agent_wakeup_poll_seconds,
        on_run_created=on_run_created,
    )


class _ScheduleConversations:
    """Create a schedule's conversation like the chat page does, outside a request.

    The account's profile is read in its own short session and the active
    companion persona through the same loader a new chat uses, so the frozen
    system entry is the one a person's new conversation would get.
    """

    def __init__(self, state: State) -> None:
        self.state = state

    async def __call__(self, user_id: int, role: str, *, title: str, locale: str) -> int:
        database = cast(Database, self.state.db)
        async with database.user_session(user_id, role) as session:
            auth = build_auth_service(session, self.state)
            profile = await auth.get_profile(user_id)
            explicit_name = await auth.user_repository.get_by_id(user_id)
        persona = await _CompanionPersonaLoader(database, self.state, user_id=user_id, role=role)(
            locale
        )
        service = await build_headless_agent_service(
            self.state, user_id=user_id, role=role, conversation_id=0
        )
        conversation = await service.create_conversation(
            AgentConversationCreateSchema(title=title[:200], locale=locale),  # type: ignore[arg-type]
            user_profile=UserProfile(
                # Only an explicitly chosen display name enters the prompt,
                # exactly as for a conversation the person creates.
                display_name=explicit_name.display_name if explicit_name is not None else None,
                cards=tuple(
                    UserProfileCard(title=card.title, content=card.content)
                    for card in profile.cards
                ),
            ),
            companion=persona,
        )
        return conversation.id


def build_schedule_dispatcher(
    state: State,
    *,
    on_run_created: Callable[[], None] | None = None,
) -> ScheduleDispatcher:
    """Compose the worker's schedule dispatcher (``APSOR_AGENT_SCHEDULE_*``)."""
    settings = cast(Settings, state.settings)
    database = cast(Database, state.db)
    return ScheduleDispatcher(
        maintenance_scope=database.maintenance_session,
        owner_scope=database.user_session,
        queue=AgentScheduleQueueRepository,
        repository=AgentScheduleRepository,
        transcript=AgentWakeupRepository,
        quota=lambda user_id: AccountQuotaService(database, user_id),
        conversations=_ScheduleConversations(state),
        retry=timedelta(seconds=settings.agent_schedule_retry_seconds),
        lease=timedelta(seconds=max(30.0, settings.agent_headless_lease_seconds)),
        server_timezone=settings.timezone,
        poll_seconds=settings.agent_schedule_poll_seconds,
        on_run_created=on_run_created,
    )


async def load_schedule_instruction_limit(session: AsyncSession) -> int:
    """The stored schedule instruction limit, read in the caller's session.

    ``agent_config`` is read-all, so any account's session may read it; the
    read never creates the row, and while none exists the default applies.
    """
    service = AgentSettingsService(AgentConfigRepository(session))
    return (await service.peek_runtime_config()).schedule_instruction_max_chars


def build_schedule_service(session: AsyncSession, user_id: int) -> AgentScheduleService:
    """One owner's schedules on ``session``; the instruction limit is read when needed."""
    return AgentScheduleService(
        AgentScheduleRepository(session, user_id),
        instruction_limit=lambda: load_schedule_instruction_limit(session),
    )


def get_schedule_service(
    request: Request,
    user: UserSchema = Depends(require_authenticated),
    session: AsyncSession = Depends(get_db_session),
) -> AgentScheduleService:
    """The signed-in account's own schedules on the request transaction (owner-only RLS)."""
    runtime = cast(AiRuntime, request.app.state.ai_runtime)

    async def endpoint_check(endpoint_id: int) -> None:
        # ``app_user`` has no RLS and the grants are owner-readable, so the
        # request transaction can read the account's assignment.
        _EndpointChoice(runtime, await load_assignment(session, user.user_id)).choose(endpoint_id)

    return AgentScheduleService(
        AgentScheduleRepository(session, user.user_id),
        instruction_limit=lambda: load_schedule_instruction_limit(session),
        endpoint_check=endpoint_check,
    )


def _available_web_provider(
    config: ProviderConfig,
    client: object | None = None,
) -> str:
    """Return a web provider only when it is active and has a usable credential.

    ``client`` is the runtime client, which may be a fallback wrapper whose
    aggregate ``configured`` is true because a backup holds the key even though
    the primary row does not. The client is deliberately typed loosely: the
    agent slice does not import the knowledge web-client protocol here.
    """
    configured = getattr(client, "configured", None) if client is not None else None
    has_credentials = bool(config.api_key) if configured is None else bool(configured)
    if config.enabled and has_credentials and config.provider in {"tavily", "exa", "deepseek"}:
        return config.provider
    return "none"


def get_agent_settings_service(
    _root: UserSchema = Depends(require_root),
    session: AsyncSession = Depends(get_db_session),
) -> AgentSettingsService:
    """Build root-only settings CRUD on the request transaction; never used for SSE."""
    return AgentSettingsService(AgentConfigRepository(session))


def get_saved_question_service(
    user: UserSchema = Depends(require_authenticated),
    session: AsyncSession = Depends(get_db_session),
) -> SavedQuestionService:
    """Build owner-scoped saved-question CRUD on the request transaction.

    CRUD deliberately does not resolve the chat generator, so questions can be
    captured and edited while the AI provider is not configured.
    """
    return SavedQuestionService(repository=SavedQuestionRepository(session, user_id=user.user_id))


def get_saved_question_ask_service(
    request: Request,
    user: UserSchema = Depends(require_stateless_authenticated),
    agent_service: AgentService = Depends(get_agent_service),
) -> SavedQuestionService:
    """Build the ask orchestrator; a missing provider raises the existing 503.

    The agent run takes minutes and opens its own short transactions, so the
    saved-question reads and writes around it each use a short owner session
    and no connection is held while the agent runs. Both the repository and
    the agent service are bound to the acting account.
    """
    return SavedQuestionService(
        repository=ShortSessionSavedQuestionRepository(
            cast(Database, request.app.state.db), user_id=user.user_id, role=user.role
        ),
        agent_service=agent_service,
    )


__all__ = [
    "AgentModelPlan",
    "ToolServiceScopeProtocol",
    "build_agent_service",
    "build_chat_upload_backfill",
    "build_headless_agent_service",
    "build_headless_run_executor",
    "build_run_attach_service",
    "build_schedule_dispatcher",
    "build_schedule_service",
    "build_wakeup_dispatcher",
    "get_agent_chat_generator",
    "get_agent_model_plan",
    "get_agent_runtime_config",
    "get_agent_service",
    "get_agent_settings_service",
    "get_app_settings",
    "get_chat_assignment",
    "get_current_user_profile",
    "get_history_message_service",
    "get_run_attach_service",
    "get_saved_question_ask_service",
    "get_saved_question_service",
    "get_schedule_service",
    "get_system_prompt_admin_service",
    "get_user_generator",
    "load_agent_runtime_config",
    "load_schedule_instruction_limit",
    "with_account_limits",
]
