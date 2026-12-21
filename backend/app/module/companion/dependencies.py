"""Composition root for the chat companion slice.

Besides the HTTP dependencies, this module exposes plain builders that the
agent slice's composition root uses on its own owner-scoped sessions: the
story service (active persona and bond counting) and the recall of her own
memories over the account's agent memory pool.
"""

import logging
from collections.abc import Sequence
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.dependency.auth import require_authenticated, require_root
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.ai.user_models import build_user_text_generator, load_assignment
from app.infrastructure.database.session import (
    ADMIN_SCOPE_COMPANION,
    Database,
    apply_admin_scope,
    get_db_session,
)
from app.module.auth.schema.auth_schema import UserSchema
from app.module.auth.service.quota_service import AccountQuotaService
from app.module.companion.domain.life_story_domain import (
    FAIL_PROVIDER_REJECTED,
    FAIL_PROVIDER_UNAVAILABLE,
    SKIP_MODEL_NOT_ASSIGNED,
    SKIP_QUOTA,
    LifeStoryGenerationError,
    clip_text,
)
from app.module.companion.domain.story_domain import StoryLocale, chronological
from app.module.companion.protocol.companion_admin_protocol import CompanionSeederProtocol
from app.module.companion.protocol.companion_protocol import CompanionStorageProtocol
from app.module.companion.protocol.companion_story_protocol import (
    CompanionContentProviderProtocol,
    CompanionPolicyProviderProtocol,
    CompanionStoryConfigProviderProtocol,
    PoolMemory,
)
from app.module.companion.protocol.life_story_protocol import (
    LifeStoryGeneration,
    LifeStoryMaterial,
    LifeStoryMaterialRequest,
    LifeStoryTextGeneratorProtocol,
)
from app.module.companion.repository.companion_admin_repository import CompanionAdminRepository
from app.module.companion.repository.companion_life_story_repository import (
    LifeStoryJobQueue,
    LifeStoryRepository,
)
from app.module.companion.repository.companion_providers import (
    DbCompanionConfigProvider,
    DbCompanionContentProvider,
    DbCompanionPolicyProvider,
)
from app.module.companion.repository.companion_repository import CompanionRepository
from app.module.companion.repository.companion_story_repository import (
    CompanionStoryRepository,
)
from app.module.companion.schema.companion_admin_schema import StoryMemoryAdminSchema
from app.module.companion.service.companion_admin_service import (
    CompanionAdminService,
    CompanionCatalogService,
)
from app.module.companion.service.companion_context_contributor import (
    CompanionContextContributor,
)
from app.module.companion.service.companion_seeder import CompanionSeeder, SeedResult
from app.module.companion.service.companion_service import CompanionService
from app.module.companion.service.companion_story_service import CompanionStoryService
from app.module.companion.service.life_story_scheduler import LifeStoryScheduler
from app.module.companion.service.life_story_worker import LifeStoryWorker
from app.module.companion.service.lore_recall import CompanionLoreRecall
from app.module.companion.service.preset_lore_catalog import load_presets
from app.module.companion.service.story_config import (
    StaticCompanionContentProvider,
    StaticCompanionPolicyProvider,
    StaticStoryConfigProvider,
)
from app.module.knowledge.dependencies import (
    build_life_story_memory_service,
    build_search_service,
    build_story_memory_service,
)
from app.module.knowledge.exception.domain_error import (
    AiNotConfiguredError,
    AiProviderError,
    ChatUsageLimitExceededError,
)
from app.module.knowledge.protocol.text_generator_protocol import TextGeneratorProtocol
from app.module.knowledge.repository.memory_repository import MemoryRepository
from app.module.knowledge.schema.memory_schema import MemorySchema
from app.module.knowledge.service.agent_memory_pool_service import (
    AgentMemoryPoolService,
    ScoredMemory,
)
from app.module.knowledge.service.metered_text_generator import MeteredTextGenerator
from app.module.knowledge.service.story_memory_service import (
    StoryMemoryService,
    story_memory_title,
)
from app.shared.companion_action import COMPANION_ACTIONS
from app.shared.time import utcnow

logger = logging.getLogger(__name__)


def get_companion_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    user: UserSchema = Depends(require_authenticated),  # noqa: B008
) -> CompanionService:
    """Build the owner-bound companion service on the request transaction."""
    return CompanionService(
        repository=CompanionRepository(session),
        storage=cast(CompanionStorageProtocol, request.app.state.storage),
        user_id=user.user_id,
        stories=CompanionStoryRepository(session, user.user_id),
    )


def get_companion_story_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    user: UserSchema = Depends(require_authenticated),  # noqa: B008
) -> CompanionStoryService:
    """Build the story editor service on the request transaction."""
    return build_companion_story_service(session, user_id=user.user_id, state=request.app.state)


# --- A: foundation ---------------------------------------------------------
#
# The live world (presets, lore, canon, world docs), the story configuration,
# and root's per-account policy are database-backed and root-editable. The
# seed files are applied by :func:`seed_companion` at process start. Each
# builder returns the provider installed on ``app.state`` (tests may install
# their own), else installs the database-backed one on first use, else (no
# database at all) serves the seed files.


def _state_database(state: State | None) -> Database | None:
    return cast(Database | None, getattr(state, "db", None)) if state is not None else None


async def read_companion_portrait(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    companion_id: int,
) -> tuple[bytes, str, int, str] | None:
    """One of the account's own companions' portrait: ``(bytes, name, frame id, version)``.

    The portrait is the first idle frame, as the companion picker shows it,
    else the first frame of the first action that has one; ``None`` when the
    companion is gone or has no frame. Owner-scoped like every companion read.
    """
    service = CompanionService(
        repository=CompanionRepository(session),
        storage=cast(CompanionStorageProtocol, state.storage),
        user_id=user_id,
        stories=CompanionStoryRepository(session, user_id),
    )
    companion = next(
        (item for item in await service.list_companions() if item.id == companion_id), None
    )
    if companion is None or not companion.frames:
        return None
    order = {action: index for index, action in enumerate(COMPANION_ACTIONS)}
    frame = min(
        companion.frames,
        key=lambda item: (item.action != "idle", order.get(item.action, 99), item.position),
    )
    image = await service.frame_image(companion_id, frame.id)
    try:
        data = b"".join([chunk async for chunk in image.stream])
    finally:
        await image.stream.aclose()
    return data, companion.name, frame.id, frame.version


def build_story_config_provider(state: State | None) -> CompanionStoryConfigProviderProtocol:
    """Return the live story config provider (``app.state.companion_story_config``)."""
    provider = getattr(state, "companion_story_config", None) if state is not None else None
    if provider is not None:
        return cast(CompanionStoryConfigProviderProtocol, provider)
    database = _state_database(state)
    if database is None:
        return StaticStoryConfigProvider()
    installed = DbCompanionConfigProvider(database, fallback=StaticStoryConfigProvider())
    assert state is not None
    state.companion_story_config = installed
    return installed


def build_content_provider(state: State | None) -> CompanionContentProviderProtocol:
    """Return the preset/lore/canon/world-doc provider (``app.state.companion_content``)."""
    provider = getattr(state, "companion_content", None) if state is not None else None
    if provider is not None:
        return cast(CompanionContentProviderProtocol, provider)
    database = _state_database(state)
    if database is None:
        return StaticCompanionContentProvider()
    installed = DbCompanionContentProvider(database, fallback=StaticCompanionContentProvider())
    assert state is not None
    state.companion_content = installed
    return installed


def build_policy_provider(state: State | None) -> CompanionPolicyProviderProtocol:
    """Return root's per-account companion policy provider (``app.state.companion_policy``)."""
    provider = getattr(state, "companion_policy", None) if state is not None else None
    if provider is not None:
        return cast(CompanionPolicyProviderProtocol, provider)
    database = _state_database(state)
    if database is None:
        return StaticCompanionPolicyProvider()
    installed = DbCompanionPolicyProvider(database)
    assert state is not None
    state.companion_policy = installed
    return installed


def install_companion_providers(state: State) -> None:
    """Install the database-backed providers on a process ``state``."""
    build_story_config_provider(state)
    build_content_provider(state)
    build_policy_provider(state)


class _StateSeeder:
    """Root's "apply seed" action: re-apply the shipped bundle on this process."""

    def __init__(self, state: State) -> None:
        self.state = state

    async def apply(self, *, force_keys: Sequence[str] = ()) -> None:
        # Rows root edited are always kept (and flagged when the shipped text
        # changed); per-row force overwrites are not supported yet.
        del force_keys
        await seed_companion(self.state, force=True)


async def seed_companion(state: State, *, force: bool = False) -> SeedResult:
    """Apply the shipped seed bundle, then install the live providers."""
    database = _state_database(state)
    if database is None:
        return SeedResult()
    result = await CompanionSeeder().run(database, force=force)
    await seed_story_memories(state)
    if getattr(state, "companion_seeder", None) is None:
        state.companion_seeder = _StateSeeder(state)
    install_companion_providers(state)
    content = getattr(state, "companion_content", None)
    if isinstance(content, DbCompanionContentProvider):
        content.invalidate()
    config = getattr(state, "companion_story_config", None)
    if isinstance(config, DbCompanionConfigProvider):
        config.invalidate()
    return result


def shipped_story_memories() -> dict[str, list[tuple[str, str]]]:
    """Return the shipped lore files as ``{locale: [(title, text), ...]}``.

    Every locale gets every fragment (a missing translation falls back to the
    English text), in reading order (dated passages by Archive year first).
    """
    stories: dict[str, list[tuple[str, str]]] = {}
    for locale in ("en", "zh-TW", "zh-CN"):
        named: dict[str, str] = {}
        fragments = []
        for preset in load_presets(locale).values():
            for fragment in preset.fragments:
                named[fragment.key] = preset.name
                fragments.append(fragment)
        # Reading order: dated passages by Archive year, then the undated ones.
        stories[locale] = [
            (story_memory_title(named[fragment.key], fragment.text), fragment.text)
            for fragment in chronological(fragments)
        ]
    return stories


async def seed_story_memories(state: State) -> int:
    """Import the shipped lore as global story memories on a fresh install.

    A no-op once any story memory exists: the memory table is then the only
    source of story text, edited by root. Failures are logged, never raised.
    """
    database = _state_database(state)
    if database is None or getattr(state, "ai_runtime", None) is None:
        return 0
    settings = getattr(state, "settings", None)
    if settings is not None and not getattr(settings, "story_memory_seed_enabled", True):
        return 0
    try:
        async with database.system_session() as session:
            count = await build_story_memory_service(state, session).seed_if_empty(
                shipped_story_memories()
            )
    except Exception:
        logger.exception("story memory seed failed; the archive keeps running without it")
        return 0
    if count:
        logger.info("story memories seeded rows=%s", count)
    return count


def build_companion_story_service(
    session: AsyncSession,
    *,
    user_id: int,
    state: State | None = None,
) -> CompanionStoryService:
    """Build the owner-bound story service on any owner-scoped session."""
    return CompanionStoryService(
        repository=CompanionStoryRepository(session, user_id),
        companions=CompanionRepository(session),
        user_id=user_id,
        content=build_content_provider(state),
        config=build_story_config_provider(state),
        policy=build_policy_provider(state),
    )


def build_lore_recall(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    companion_ref: str,
    locale: StoryLocale,
    pool: AgentMemoryPoolService,
) -> CompanionLoreRecall:
    """Build the recall of her own memories for one call on the owner session."""
    return CompanionLoreRecall(
        stories=build_companion_story_service(session, user_id=user_id, state=state),
        companion_ref=companion_ref,
        locale=locale,
        pool=AgentMemoryRecall(pool),
        config=build_story_config_provider(state),
    )


def _pool_memory(item: ScoredMemory) -> PoolMemory:
    return PoolMemory(
        memory_id=item.memory.memory_id,
        title=item.memory.title,
        text=item.memory.content,
        is_story=item.memory.is_story,
        is_life_story=item.memory.is_life_story,
        score=item.score,
    )


class AgentMemoryRecall:
    """Adapt the knowledge slice's agent memory pool to the companion port."""

    def __init__(self, pool: AgentMemoryPoolService) -> None:
        self.pool = pool

    async def search(
        self,
        query: str,
        *,
        limit: int,
        exclude: frozenset[int] = frozenset(),
    ) -> list[PoolMemory]:
        return [
            _pool_memory(item)
            for item in await self.pool.search(query, limit=limit, exclude=exclude)
        ]

    async def similar(
        self,
        text: str,
        *,
        limit: int,
        min_similarity: float,
        exclude: frozenset[int] = frozenset(),
    ) -> list[PoolMemory]:
        return [
            _pool_memory(item)
            for item in await self.pool.similar(
                text,
                limit=limit,
                min_similarity=min_similarity,
                exclude=exclude,
            )
        ]


# --- B: context ---


def build_companion_context_contributor(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    companion_ref: str,
    locale: StoryLocale,
    pool: AgentMemoryPoolService,
) -> CompanionContextContributor:
    """Build the one context contributor for a conversation's frozen companion."""
    return CompanionContextContributor(
        recall=build_lore_recall(
            state,
            session,
            user_id=user_id,
            companion_ref=companion_ref,
            locale=locale,
            pool=pool,
        ),
        config=build_story_config_provider(state),
        user_id=user_id,
    )


# --- C: life stories ---------------------------------------------------------


class _LifeStoryGenerator:
    """Adapt the account's metered auxiliary generator to the life-story port.

    Provider and allowance errors become :class:`LifeStoryGenerationError`
    codes here, so the companion slice's services never import knowledge
    exceptions. The endpoint's completion cap bounds the call; the story is
    also clipped to ``max_chars`` after it returns.
    """

    def __init__(self, generator: TextGeneratorProtocol, provider_config_id: int | None) -> None:
        self.generator = generator
        self.provider_config_id = provider_config_id

    async def generate(
        self,
        *,
        system: str,
        messages: Sequence[dict[str, str]],
        max_output_tokens: int,
    ) -> LifeStoryGeneration:
        del max_output_tokens  # bounded by the endpoint's completion cap
        prompt = "\n\n".join(message.get("content", "") for message in messages)
        try:
            completion = await self.generator.complete_text(system, prompt)
        except ChatUsageLimitExceededError as exc:
            raise LifeStoryGenerationError(SKIP_QUOTA, skip=True) from exc
        except AiNotConfiguredError as exc:
            raise LifeStoryGenerationError(SKIP_MODEL_NOT_ASSIGNED, skip=True) from exc
        except AiProviderError as exc:
            if exc.retryable:
                raise LifeStoryGenerationError(
                    FAIL_PROVIDER_UNAVAILABLE,
                    retryable=True,
                ) from exc
            raise LifeStoryGenerationError(FAIL_PROVIDER_REJECTED) from exc
        usage = completion.usage or {}
        return LifeStoryGeneration(
            text=completion.text,
            model=completion.model or self.generator.model_name,
            provider_config_id=self.provider_config_id,
            prompt_tokens=usage.get("prompt_tokens") or usage.get("input_tokens"),
            completion_tokens=usage.get("completion_tokens") or usage.get("output_tokens"),
        )


class _LifeStoryMaterialSelector:
    """Pick the owner's own memories (recent plus one themed search) and files.

    Runs on the owner's RLS session only. Deprecated and deleted memories are
    never offered; items used by earlier stories are skipped; every excerpt is
    clipped so the whole selection fits ``max_chars``.
    """

    def __init__(self, state: State, session: AsyncSession, user_id: int) -> None:
        self.state = state
        self.session = session
        self.user_id = user_id

    async def select(self, request: LifeStoryMaterialRequest) -> list[LifeStoryMaterial]:
        limit = max(1, request.limit)
        per_item = max(120, request.max_chars // limit)
        chosen: list[LifeStoryMaterial] = []
        seen_memories: set[int] = set(request.exclude_memory_ids)
        seen_files: set[int] = set(request.exclude_file_ids)
        recent = await MemoryRepository(self.session, self.user_id).list_recent(
            limit=limit * 3,
            offset=0,
        )
        for memory in recent:
            if len(chosen) >= max(1, (limit + 1) // 2):
                break
            if memory.status != "active" or memory.id in seen_memories:
                continue
            seen_memories.add(memory.id)
            chosen.append(
                LifeStoryMaterial(
                    kind="memory",
                    source_id=memory.id,
                    title=clip_text(memory.title, 80),
                    excerpt=clip_text(memory.content, per_item),
                )
            )
        query = " ".join(request.seed_themes).strip()
        if query and len(chosen) < limit:
            try:
                response = await build_search_service(
                    self.state,
                    self.session,
                    user_id=self.user_id,
                ).search(query[:200], result_number=limit, include_history=False)
            except Exception:
                logger.warning("life story material search failed user_id=%s", self.user_id)
            else:
                for hit in response.memory_results:
                    if len(chosen) >= limit:
                        break
                    if hit.status != "active" or hit.memory_id in seen_memories:
                        continue
                    seen_memories.add(hit.memory_id)
                    chosen.append(
                        LifeStoryMaterial(
                            kind="memory",
                            source_id=hit.memory_id,
                            title=clip_text(hit.title, 80),
                            excerpt=clip_text(hit.content, per_item),
                        )
                    )
                for file_hit in response.file_results:
                    if len(chosen) >= limit:
                        break
                    if not file_hit.is_current or file_hit.file_id in seen_files:
                        continue
                    seen_files.add(file_hit.file_id)
                    chosen.append(
                        LifeStoryMaterial(
                            kind="file",
                            source_id=file_hit.file_id,
                            title=clip_text(file_hit.file_name, 80),
                            excerpt=clip_text(file_hit.content, per_item),
                        )
                    )
        return chosen[:limit]


def build_life_story_scheduler(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
) -> LifeStoryScheduler:
    """Build the cadence scheduler on an owner-scoped session."""
    return LifeStoryScheduler(
        repository=LifeStoryRepository(session, user_id),
        config=build_story_config_provider(state),
        user_id=user_id,
    )


async def record_companion_run(
    state: State,
    session: AsyncSession,
    *,
    user_id: int,
    companion_ref: str,
    locale: str,
    conversation_id: int,
) -> None:
    """Count one completed run, then the conversation, and queue a story if due."""
    await build_companion_story_service(session, user_id=user_id, state=state).record_completed_run(
        companion_ref
    )
    await build_life_story_scheduler(state, session, user_id=user_id).record_conversation(
        companion_ref,
        locale,
        conversation_id,
    )


def build_life_story_worker(state: State) -> LifeStoryWorker:
    """Build the dedicated worker's life-story loop."""
    database = cast(Database, state.db)

    async def generator(
        session: AsyncSession,
        user_id: int,
        max_output_tokens: int,
    ) -> LifeStoryTextGeneratorProtocol | None:
        del max_output_tokens
        runtime = cast(AiRuntime, state.ai_runtime)
        built = build_user_text_generator(
            runtime,
            await load_assignment(session, user_id),
            slot="auxiliary",
        )
        if built.provider == "none":
            return None
        quota = AccountQuotaService(database, user_id)
        return _LifeStoryGenerator(
            MeteredTextGenerator(built.generator, quota),
            built.provider_config_id,
        )

    async def chat_allowed(user_id: int) -> bool:
        return await AccountQuotaService(database, user_id).chat_allowed()

    return LifeStoryWorker(
        database=database,
        config=build_story_config_provider(state),
        content=build_content_provider(state),
        story_service=lambda session, user_id: build_companion_story_service(
            session,
            user_id=user_id,
            state=state,
        ),
        materials=lambda session, user_id: _LifeStoryMaterialSelector(state, session, user_id),
        generator=generator,
        chat_allowed=chat_allowed,
        repository=LifeStoryRepository,
        queue=LifeStoryJobQueue,
        memories=lambda session, user_id: build_life_story_memory_service(
            state, session, user_id=user_id
        ),
    )


# --- D: admin ---------------------------------------------------------------


async def get_companion_admin_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    user: UserSchema = Depends(require_root),  # noqa: B008
) -> CompanionAdminService:
    """Build root's companion admin service on an admin-scoped request transaction.

    ``require_root`` rejects normal accounts and impersonated sessions (they carry
    the target's role). The companion admin scope then lets RLS expose companion
    tables across accounts for this transaction only; archive tables stay owner-only.
    """
    await apply_admin_scope(session, ADMIN_SCOPE_COMPANION)
    state = request.app.state
    seeder = getattr(state, "companion_seeder", None)
    return CompanionAdminService(
        CompanionAdminRepository(session),
        actor_user_id=user.user_id,
        seeder=cast(CompanionSeederProtocol | None, seeder),
        clock=utcnow,
        invalidate=lambda user_id: _invalidate_providers(state, user_id),
        stories=StoryMemoryAdmin(build_story_memory_service(state, session)),
    )


def _story_admin_schema(memory: MemorySchema) -> StoryMemoryAdminSchema:
    return StoryMemoryAdminSchema(
        memory_id=memory.memory_id,
        locale=memory.story_locale or "en",  # type: ignore[arg-type]
        title=memory.title,
        content=memory.content,
        status=memory.status,
        memory_time=memory.update_time,
    )


class StoryMemoryAdmin:
    """Adapt the knowledge slice's story memory editor to root's admin port."""

    def __init__(self, service: StoryMemoryService) -> None:
        self.service = service

    async def list(
        self,
        *,
        locale: str,
        title_prefix: str | None = None,
        include_retired: bool = False,
    ) -> list[StoryMemoryAdminSchema]:
        return [
            _story_admin_schema(memory)
            for memory in await self.service.list(
                locale=locale,
                title_prefix=title_prefix,
                include_retired=include_retired,
            )
        ]

    async def count(self, *, locale: str, title_prefix: str | None = None) -> int:
        return await self.service.count(locale=locale, title_prefix=title_prefix)

    async def create(self, *, locale: str, title: str, content: str) -> StoryMemoryAdminSchema:
        return _story_admin_schema(
            await self.service.create(locale=locale, title=title, content=content)
        )

    async def update(
        self, memory_id: int, *, title: str | None, content: str | None
    ) -> StoryMemoryAdminSchema:
        return _story_admin_schema(
            await self.service.update(memory_id, title=title, content=content)
        )

    async def toggle_retired(self, memory_id: int) -> StoryMemoryAdminSchema:
        return _story_admin_schema(await self.service.toggle_retired(memory_id))


_CACHED_PROVIDERS = ("companion_story_config", "companion_content", "companion_policy")


def _invalidate_providers(state: State, user_id: int | None) -> None:
    """Drop cached config, content, and policy after a root write.

    Database-backed providers installed on ``app.state`` expose ``invalidate``;
    the static seed providers do not, so they are skipped.
    """
    for name in _CACHED_PROVIDERS:
        provider = getattr(state, name, None)
        invalidate = getattr(provider, "invalidate", None)
        if not callable(invalidate):
            continue
        # The content cache is global; config and policy caches are per account.
        if isinstance(provider, DbCompanionContentProvider):
            invalidate()
        else:
            invalidate(user_id)


def get_companion_catalog_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    user: UserSchema = Depends(require_authenticated),  # noqa: B008
) -> CompanionCatalogService:
    """Build the account's preset catalog on its own owner-scoped transaction."""
    return CompanionCatalogService(CompanionAdminRepository(session), user_id=user.user_id)


__all__ = [
    "build_companion_context_contributor",
    "build_companion_story_service",
    "build_content_provider",
    "build_life_story_scheduler",
    "build_life_story_worker",
    "build_lore_recall",
    "build_policy_provider",
    "build_story_config_provider",
    "get_companion_admin_service",
    "get_companion_catalog_service",
    "get_companion_service",
    "get_companion_story_service",
    "install_companion_providers",
    "record_companion_run",
    "seed_companion",
    "seed_story_memories",
    "shipped_story_memories",
]
