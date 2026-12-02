"""Choose the librarian's own memories to offer, and pace its story.

Her memories are the account's agent memory pool: the account's own agent
memories (``memory.subject = 'agent'``) and the central story memories of its
story language (``memory.subject = 'story'``). All librarians of the account
and the plain assistant share that one pool; ranking happens in SQL in the
knowledge slice (:class:`AgentMemoryRecallProtocol`). There are three ways a
memory reaches the model involuntarily, and none needs a keyword:

- **Topical recall** beside a document, an attachment, or a tool result: the
  vector lane only, above the configured ``topical_min_similarity``. Without a
  semantic embedder nothing surfaces.
- **Self queries** ("tell me about yourself", a librarian's name, "your past"):
  the best matches of the pool for the person's own words (lexical + vector).
- **Story moments** at the start of a run, every few completed runs: the
  memory of the pool closest to what the person just said, so the story keeps
  coming back in small pieces whatever the conversation is about.

Nothing is counted per memory: there is no told progress any more. A story
moment advances only the bond's ``last_story_run``. Thresholds, cadence,
phrases, and guidance come from the story config provider.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.module.companion.domain.recall_domain import is_self_query, story_moment_due
from app.module.companion.domain.story_domain import (
    TEMPLATE_LORE_GUIDANCE,
    TEMPLATE_STORY_MOMENT_GUIDANCE,
    CompanionRuntimeConfig,
    CompanionStoryConfig,
    Relationship,
    StoryItem,
    StoryLocale,
    relationship,
)
from app.module.companion.exception.domain_error import CompanionRefNotFoundError
from app.module.companion.protocol.companion_story_protocol import (
    AgentMemoryRecallProtocol,
    CompanionStoryConfigProviderProtocol,
    PoolMemory,
)
from app.module.companion.service.companion_story_service import (
    CompanionStoryService,
    StoryTarget,
)
from app.shared.time import utcnow

_CONTEXT_CHARS = 1200

RecallMoment = Literal["story", "topical", "self"]


def _lore_guidance(config: CompanionStoryConfig) -> str:
    """Return the configured topical/self guidance (template first)."""
    if isinstance(config, CompanionRuntimeConfig):
        return config.template(TEMPLATE_LORE_GUIDANCE, config.lore_guidance)
    return config.lore_guidance


def _story_moment_guidance(config: CompanionStoryConfig) -> str:
    """Return the configured story-moment guidance (template first)."""
    if isinstance(config, CompanionRuntimeConfig):
        return config.template(TEMPLATE_STORY_MOMENT_GUIDANCE, config.story_moment_guidance)
    return config.story_moment_guidance


@dataclass(frozen=True)
class RecalledLore:
    """One of her memories offered to the model."""

    id: str
    text: str
    weight: str | None
    score: float
    # The configured guidance the model reads with this memory.
    guidance: str = ""
    moment: RecallMoment = "topical"
    # ``story`` (a central story memory), ``agent`` (one of the account's own
    # agent memories), or ``generated`` (a life story written for this account).
    origin: str = "agent"
    title: str | None = None
    era: str | None = None
    years: str | None = None
    written_at: datetime | None = None


def _from_pool(
    memory: PoolMemory,
    *,
    guidance: str,
    moment: RecallMoment,
) -> RecalledLore:
    return RecalledLore(
        id=str(memory.memory_id),
        text=memory.text,
        weight=None,
        score=memory.score,
        guidance=guidance,
        moment=moment,
        origin="story" if memory.is_story else "agent",
        title=memory.title,
    )


def _from_life_story(item: StoryItem, guidance: str) -> RecalledLore:
    return RecalledLore(
        id=item.key,
        text=item.text,
        weight=item.weight,
        score=0.0,
        guidance=guidance,
        moment="self",
        origin="generated",
        written_at=item.written_at,
    )


def _memory_ids(values: frozenset[str]) -> frozenset[int]:
    return frozenset(int(value) for value in values if value.isdigit())


class CompanionLoreRecall:
    """Offer memories of the agent pool beside inputs and as paced story moments."""

    def __init__(
        self,
        *,
        stories: CompanionStoryService,
        companion_ref: str,
        locale: StoryLocale,
        pool: AgentMemoryRecallProtocol,
        config: CompanionStoryConfigProviderProtocol,
    ) -> None:
        self.stories = stories
        self.companion_ref = companion_ref
        self.locale = locale
        self.pool = pool
        self.config = config

    async def _target(self) -> StoryTarget | None:
        try:
            return await self.stories.resolve(self.companion_ref)
        except CompanionRefNotFoundError:  # a deleted custom companion
            return None

    async def recall(
        self,
        query: str,
        context: tuple[str, ...] | list[str] = (),
        *,
        limit: int | None = None,
        exclude: frozenset[str] = frozenset(),
        allow_self_query: bool = True,
        allow_topical: bool = True,
    ) -> list[RecalledLore]:
        """Return the memories worth offering for one input.

        A self query is recognized only in ``query`` (the person's own words)
        and only when ``allow_self_query``; otherwise recall is topical, and
        ``allow_topical=False`` turns topical recall off.
        """
        config = await self.config.load(self.stories.user_id)
        size = config.max_recalled_fragments if limit is None else limit
        if size <= 0:
            return []
        target = await self._target()
        if target is None:
            return []
        excluded = _memory_ids(exclude)
        self_query = allow_self_query and bool(query.strip())
        guidance = _lore_guidance(config)
        if self_query and is_self_query(query, await self._names(target), config):
            found = await self.pool.search(query, limit=size, exclude=excluded)
            return [_from_pool(item, guidance=guidance, moment="self") for item in found]
        if not allow_topical:
            return []
        scoring_text = " ".join(part for part in [query, *context] if part)
        scoring_text = scoring_text[: _CONTEXT_CHARS + len(query)]
        found = await self.pool.similar(
            scoring_text,
            limit=size,
            min_similarity=config.topical_min_similarity,
            exclude=excluded,
        )
        return [_from_pool(item, guidance=guidance, moment="topical") for item in found]

    async def story_moment(
        self,
        text: str = "",
        *,
        exclude: frozenset[str] = frozenset(),
    ) -> RecalledLore | None:
        """Return one memory when a story moment is due, else ``None``.

        The memory closest to ``text`` (the person's words) is offered; a due
        moment advances the bond at once, so the next one waits for a few more
        completed runs even if the model keeps this one for later.
        """
        target = await self._target()
        if target is None:
            return None
        config = await self.config.load(self.stories.user_id)
        bond = await self.stories.bond(target.ref)
        if not story_moment_due(bond, config) or not text.strip():
            return None
        found = await self.pool.search(text, limit=1, exclude=_memory_ids(exclude))
        if not found:
            return None
        await self.stories.mark_story_moment(target.ref, bond.completed_runs)
        return _from_pool(found[0], guidance=_story_moment_guidance(config), moment="story")

    async def guidance(self) -> str:
        """Return the configured guidance the model reads with her own memories."""
        return _lore_guidance(await self.config.load(self.stories.user_id))

    async def said_since(self) -> datetime | None:
        """Return root's cutoff for offering past replies back as "said" memories."""
        return (await self.config.load(self.stories.user_id)).said_memory_since

    async def relationship(self) -> Relationship | None:
        """Return how long this account and the companion have known each other."""
        target = await self._target()
        if target is None:
            return None
        return relationship(await self.stories.bond(target.ref), utcnow())

    async def life_stories_own(self) -> list[RecalledLore]:
        """Return the published life stories written for this account, oldest first."""
        target = await self._target()
        if target is None:
            return []
        guidance = await self.guidance()
        items = sorted(
            await self.stories.life_stories(target),
            key=lambda item: (item.written_at or utcnow(), item.key),
        )
        return [_from_life_story(item, guidance) for item in items]

    async def _names(self, target: StoryTarget) -> list[str]:
        """Return the librarian's own name and every preset librarian's name."""
        names = {target.name, *await self.stories.preset_names(self.locale)}
        return sorted(name for name in names if name)


__all__ = ["CompanionLoreRecall", "RecallMoment", "RecalledLore"]
