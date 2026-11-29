"""Choose the librarian's own memories to offer, and pace its story.

There are three ways a fragment reaches the model, and none needs a keyword:

- **Topical recall** beside a search: cosine similarity between the fragment
  and the query plus the top archive excerpts, using the account's embedder.
  Only a semantic embedder counts; without one, topical recall offers nothing.
  Untold fragments are preferred and each earlier telling lowers a fragment.
- **Self queries** ("tell me about yourself", a librarian's name, "your past"):
  the next untold fragments of the arc, the most relevant of a small window
  first (semantic when available, otherwise light word overlap).
- **Story moments** at the start of a run, every few completed runs: the next
  untold fragment of the arc, whatever the user talks about, so a person whose
  life circles a few topics still hears the whole story in time.

She can also look her memories up herself: the ``scope="self"`` mode of the
archive tools (:meth:`CompanionLoreRecall.search_own`, :meth:`timeline_page`,
:meth:`read_own`) and, in conversations frozen before it, the
``recall_my_memories`` tool, any weight at all. Her own look-ups see every
memory that is hers in one pool: all of her lore (her life, her wing, and the
world she has read about) and every life story written for this person, in
any locale. There are no categories to choose between.

Nothing is locked: every memory carries a weight (everyday, past, heart) that
the librarian sees and judges for herself, together with plain facts about how
long she and the person have known each other. Every offer is counted in the
progress table with its source. Thresholds, cadence, phrases, and guidance come
from the story config provider, never from module constants.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.module.companion.domain.recall_domain import (
    RecalledFragment,
    cosine,
    fuse_own_relevance,
    is_self_query,
    is_semantic_embedder,
    lexical_overlap,
    lexical_scores,
    next_untold,
    rank_self_query,
    rank_topical,
    story_moment_due,
)
from app.module.companion.domain.story_domain import (
    TEMPLATE_LORE_GUIDANCE,
    TEMPLATE_STORY_MOMENT_GUIDANCE,
    CompanionRuntimeConfig,
    CompanionStoryConfig,
    LoreFragment,
    Relationship,
    StoryItem,
    StoryLocale,
    lore_year_start,
    relationship,
)
from app.module.companion.domain.story_domain import (
    chronological as chronological_order,
)
from app.module.companion.exception.domain_error import CompanionRefNotFoundError
from app.module.companion.protocol.companion_story_protocol import (
    CompanionStoryConfigProviderProtocol,
    LoreEmbedderProtocol,
    LoreEmbeddingQuotaProtocol,
)
from app.module.companion.service.companion_story_service import (
    CompanionStoryService,
    StoryTarget,
)
from app.module.companion.service.lore_vectors import LoreVectorStore
from app.shared.time import utcnow

logger = logging.getLogger(__name__)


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


_CONTEXT_CHARS = 1200


RecallMoment = Literal["story", "topical", "self"]


@dataclass(frozen=True)
class RecalledLore:
    """One fragment offered to the model."""

    id: str
    text: str
    weight: str
    score: float
    # The configured guidance the model reads with this memory.
    guidance: str = ""
    # How the fragment surfaced: a paced story moment, a topical match, or an
    # answer to a question about the librarian itself.
    moment: RecallMoment = "topical"
    # ``generated`` for a life story written for this account; era and
    # Archive years when known.
    origin: str = "preset"
    era: str | None = None
    years: str | None = None
    written_at: datetime | None = None


def _lore(item: StoryItem, *, score: float, guidance: str, moment: RecallMoment) -> RecalledLore:
    return RecalledLore(
        id=item.key,
        text=item.text,
        weight=item.weight,
        score=score,
        guidance=guidance,
        moment=moment,
        origin=item.origin,
        era=item.era,
        years=item.years,
        written_at=item.written_at,
    )


@dataclass(frozen=True)
class OwnTimeline:
    """A chronological page of her lore: items and where the next page starts."""

    items: list[RecalledLore]
    total: int
    next_year_start: int | None = None


@dataclass(frozen=True)
class OwnMemoryRead:
    """One of her memories with its neighbours in reading order."""

    target: RecalledLore
    before: list[RecalledLore]
    after: list[RecalledLore]


def _offered(
    chosen: Sequence[RecalledFragment],
    guidance: str,
    moment: RecallMoment,
) -> list[RecalledLore]:
    return [
        _lore(item.fragment, score=item.score, guidance=guidance, moment=moment)
        for item in chosen
    ]


class CompanionLoreRecall:
    """Offer one companion's lore beside searches and as paced story moments."""

    def __init__(
        self,
        *,
        stories: CompanionStoryService,
        companion_ref: str,
        locale: StoryLocale,
        embedder: LoreEmbedderProtocol | None = None,
        quota: LoreEmbeddingQuotaProtocol | None = None,
        vectors: LoreVectorStore | None = None,
        config: CompanionStoryConfigProviderProtocol,
    ) -> None:
        self.stories = stories
        self.companion_ref = companion_ref
        self.locale = locale
        self.embedder = embedder
        self.quota = quota
        self.vectors = vectors or LoreVectorStore()
        self.config = config

    async def recall(
        self,
        query: str,
        context: Sequence[str] = (),
        *,
        limit: int | None = None,
        exclude: frozenset[str] = frozenset(),
        allow_self_query: bool = True,
        allow_topical: bool = True,
    ) -> list[RecalledLore]:
        """Return the fragments worth offering for one input.

        ``exclude`` lists fragment ids already offered in this run. A self
        query is recognized only in ``query`` (the person's own words) and
        only when ``allow_self_query``; otherwise ranking is topical, and
        ``allow_topical=False`` turns topical recall off (a user message offers
        only self-query answers or story moments, never topical asides).
        """
        config = await self.config.load(self.stories.user_id)
        size = config.max_recalled_fragments if limit is None else limit
        if size <= 0:
            return []
        self_query = allow_self_query and bool(query.strip())
        if not allow_topical and not self_query:
            return []
        try:
            target = await self.stories.resolve(self.companion_ref)
        except CompanionRefNotFoundError:  # a deleted custom companion has no lore
            return []
        fragments = await self.stories.fragments(target, self.locale, include_generated=True)
        if not fragments:
            return []
        candidates = [fragment for fragment in fragments if fragment.key not in exclude]
        if not candidates:
            return []
        told = await self.stories.told(target.ref)
        scoring_text = " ".join(part for part in [query, *context] if part)
        scoring_text = scoring_text[: _CONTEXT_CHARS + len(query)]
        moment: RecallMoment
        if self_query and is_self_query(query, await self._names(target), config):
            # A question about herself is answered from her own memories.
            semantic = await self._semantic(scoring_text, candidates)
            relevance = (
                semantic
                if semantic is not None
                else {fragment.key: lexical_overlap(query, fragment) for fragment in candidates}
            )
            chosen = rank_self_query(candidates, told, relevance, limit=size, config=config)
            source = "self_query"
            moment = "self"
        elif not allow_topical:
            return []
        else:
            semantic = await self._semantic(scoring_text, candidates)
            chosen = rank_topical(candidates, semantic, told, limit=size, config=config)
            source = "topical"
            moment = "topical"
        await self.stories.record_told(
            target.ref,
            [item.fragment.key for item in chosen],
            source,
        )
        return _offered(chosen, _lore_guidance(config), moment)

    async def story_moment(self, *, exclude: frozenset[str] = frozenset()) -> RecalledLore | None:
        """Return the next untold fragment when a story moment is due, else ``None``.

        A due moment is counted at once, so the next one waits for a few more
        completed runs even if the model chose to keep this one for later.
        """
        try:
            target = await self.stories.resolve(self.companion_ref)
        except CompanionRefNotFoundError:
            return None
        config = await self.config.load(self.stories.user_id)
        bond = await self.stories.bond(target.ref)
        if not story_moment_due(bond, config):
            return None
        fragments = [
            fragment
            for fragment in await self.stories.fragments(
                target, self.locale, include_generated=True
            )
            if fragment.key not in exclude
        ]
        told = await self.stories.told(target.ref)
        upcoming = next_untold(fragments, told, limit=1)
        if not upcoming:
            return None
        fragment = upcoming[0]
        await self.stories.record_told(target.ref, [fragment.key], "story_moment")
        await self.stories.mark_story_moment(target.ref, bond.completed_runs)
        return _lore(fragment, score=0.0, guidance=_story_moment_guidance(config), moment="story")

    async def guidance(self) -> str:
        """Return the configured guidance the model reads with her own memories."""
        return _lore_guidance(await self.config.load(self.stories.user_id))

    async def said_since(self) -> datetime | None:
        """Return root's cutoff for offering past replies back as "said" memories."""
        return (await self.config.load(self.stories.user_id)).said_memory_since

    async def relationship(self) -> Relationship | None:
        """Return how long this account and the companion have known each other."""
        try:
            target = await self.stories.resolve(self.companion_ref)
        except CompanionRefNotFoundError:
            return None
        return relationship(await self.stories.bond(target.ref), utcnow())

    async def search_own(
        self,
        query: str,
        *,
        limit: int,
        chronological: bool = False,
    ) -> list[RecalledLore]:
        """Look up the librarian's own memories (any weight) for her own tool.

        Every memory that is hers is a candidate: all of her lore and every
        published life story written for this account, in any locale. Ranking
        fuses a lexical lane (shared words, rarer words weigh more) and a
        vector lane (meaning, when a semantic embedder is available) by
        reciprocal rank, so an exact name and a paraphrase both find their
        passage. When nothing matches, or the query is empty, the arc order
        (untold first) decides. Returned fragments count as told with source
        ``recall``.
        """
        if limit <= 0:
            return []
        loaded = await self._own_items()
        if loaded is None:
            return []
        target, fragments = loaded
        if not fragments:
            return []
        told = await self.stories.told(target.ref)
        cleaned = " ".join(query.split())
        relevance: dict[str, float] = {}
        if cleaned:
            relevance = fuse_own_relevance(
                lexical_scores(cleaned, fragments),
                await self._semantic(cleaned, fragments),
            )
        if relevance:
            ranked = sorted(
                (item for item in fragments if item.key in relevance),
                key=lambda item: (-relevance[item.key], item.key),
            )[:limit]
        else:
            ranked = next_untold(fragments, told, limit=limit)
        scores = {item.key: round(relevance.get(item.key, 0.0), 6) for item in ranked}
        await self.stories.record_told(target.ref, [item.key for item in ranked], "recall")
        if chronological:
            # A linear read: the best matches, listed in timeline order.
            ranked = chronological_order(ranked)
        guidance = _lore_guidance(await self.config.load(self.stories.user_id))
        return [
            _lore(item, score=scores[item.key], guidance=guidance, moment="self")
            for item in ranked
        ]

    async def _own_items(self) -> tuple[StoryTarget, list[StoryItem]] | None:
        try:
            target = await self.stories.resolve(self.companion_ref)
        except CompanionRefNotFoundError:
            return None
        items = await self.stories.fragments(
            target,
            self.locale,
            include_generated=True,
            generated_any_locale=True,
        )
        return target, chronological_order(items)

    async def timeline_page(self, *, page: int, size: int) -> OwnTimeline:
        """Return one page of everything that is hers, in reading order.

        Dated lore by its first Archive year, then undated lore in arc order,
        then the life stories written for this account (any locale) by when
        they were written. ``page`` counts from 1; ``next_year_start`` is
        unused and ``total`` counts every memory. Returned items count as told
        with source ``recall``.
        """
        loaded = await self._own_items()
        if loaded is None or size <= 0:
            return OwnTimeline(items=[], total=0)
        target, items = loaded
        start = (max(1, page) - 1) * size
        chosen = items[start : start + size]
        await self.stories.record_told(target.ref, [item.key for item in chosen], "recall")
        guidance = _lore_guidance(await self.config.load(self.stories.user_id))
        return OwnTimeline(
            items=[_lore(item, score=0.0, guidance=guidance, moment="self") for item in chosen],
            total=len(items),
        )

    async def timeline_own(self, *, limit: int, year_start: int | None = None) -> OwnTimeline:
        """Return her lore in reading order, from Archive year ``year_start`` on.

        The read_timeline behaviour of conversations frozen on archive-tools-v24:
        dated lore ordered by its first Archive year, then undated lore in arc
        order; life stories are listed by :meth:`life_stories_own`. With
        ``year_start``, only dated lore that starts at or after that year is
        listed. Returned items count as told with source ``recall``.
        """
        loaded = await self._own_items()
        if loaded is None or limit <= 0:
            return OwnTimeline(items=[], total=0)
        target, items = loaded
        items = [item for item in items if item.origin != "generated"]
        if year_start is not None:
            items = [
                item
                for item in items
                if (start := lore_year_start(item.years)) is not None and start >= year_start
            ]
        page = items[:limit]
        next_start: int | None = None
        if len(items) > limit:
            following = lore_year_start(items[limit].years)
            if following is not None:
                next_start = following
        await self.stories.record_told(target.ref, [item.key for item in page], "recall")
        guidance = _lore_guidance(await self.config.load(self.stories.user_id))
        return OwnTimeline(
            items=[_lore(item, score=0.0, guidance=guidance, moment="self") for item in page],
            total=len(items),
            next_year_start=next_start,
        )

    async def life_stories_own(self) -> list[RecalledLore]:
        """Return the published life stories written for this account, oldest first."""
        loaded = await self._own_items()
        if loaded is None:
            return []
        _target, items = loaded
        guidance = _lore_guidance(await self.config.load(self.stories.user_id))
        return [
            _lore(item, score=0.0, guidance=guidance, moment="self")
            for item in items
            if item.origin == "generated"
        ]

    async def read_own(self, key: str, *, neighbours: int) -> OwnMemoryRead | None:
        """Return one of her memories with ``neighbours`` on each side in reading order."""
        loaded = await self._own_items()
        if loaded is None:
            return None
        target, items = loaded
        index = next((position for position, item in enumerate(items) if item.key == key), None)
        if index is None:
            return None
        span = max(0, neighbours)
        before = items[max(0, index - span) : index]
        after = items[index + 1 : index + 1 + span]
        await self.stories.record_told(target.ref, [items[index].key], "recall")
        guidance = _lore_guidance(await self.config.load(self.stories.user_id))

        def own(item: StoryItem) -> RecalledLore:
            return _lore(item, score=0.0, guidance=guidance, moment="self")

        return OwnMemoryRead(
            target=own(items[index]),
            before=[own(item) for item in before],
            after=[own(item) for item in after],
        )

    async def _names(self, target: StoryTarget) -> list[str]:
        """Return the librarian's own name and every preset librarian's name."""
        names = {target.name, *await self.stories.preset_names(self.locale)}
        return sorted(name for name in names if name)

    async def _semantic(
        self,
        text: str,
        fragments: Sequence[LoreFragment],
    ) -> dict[str, float] | None:
        """Return cosine similarities, or ``None`` without a semantic embedder."""
        embedder = self.embedder
        if embedder is None or not is_semantic_embedder(embedder.model_name, embedder.dimension):
            return None
        model = embedder.model_name
        known: dict[str, list[float]] = {}
        missing: list[LoreFragment] = []
        for fragment in fragments:
            vector = await self.vectors.get(model, fragment.text)
            if vector is None:
                missing.append(fragment)
            else:
                known[fragment.key] = vector
        batch = [text, *(fragment.text for fragment in missing)]
        characters = sum(len(item) for item in batch)
        try:
            if self.quota is not None and not await self.quota.embedding_allowed(characters):
                return None
            vectors = await embedder.embed(batch)
            if self.quota is not None:
                await self.quota.record_embedding(characters)
        except Exception:
            logger.warning("lore recall embedding failed; offering no topical lore")
            return None
        if len(vectors) != len(batch):
            return None
        query_vector = vectors[0]
        for fragment, vector in zip(missing, vectors[1:], strict=True):
            known[fragment.key] = vector
            await self.vectors.put(model, fragment.text, vector)
        return {key: cosine(query_vector, vector) for key, vector in known.items()}


__all__ = [
    "CompanionLoreRecall",
    "OwnMemoryRead",
    "OwnTimeline",
    "RecallMoment",
    "RecalledLore",
]
