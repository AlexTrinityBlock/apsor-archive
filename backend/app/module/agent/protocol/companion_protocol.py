"""Consumer-owned contracts for the companion persona, context, and bond.

The companion context contributor is the single path by which a companion's
own memories enter a run. Every input site (the user's message, its page
context, its attachment names, and every tool result) builds one
:class:`ContextSignal`; the contributor decides whether to offer anything
(story moment, topical recall, or a self query) and returns
:class:`ContextContribution` items the agent renders in one
``<librarian_memories>`` block.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from app.module.agent.domain.companion_persona_domain import CompanionPersona

ContextSite = Literal["user_message", "page_context", "attachment", "tool_result"]
ContributionMoment = Literal["story", "topical", "self"]


@dataclass(frozen=True)
class SpeakerOverride:
    """Who speaks for a message whose switch is not stored yet.

    On a librarian switch turn the handoff record is saved together with the
    user entry, so the conversation still names the previous speaker while the
    message's memories are gathered. The override makes those memories come
    from the new speaker; ``ref`` ``None`` is the plain archive assistant,
    which has no memories to offer.
    """

    ref: str | None
    name: str | None = None
    locale: str | None = None


@dataclass(frozen=True)
class ContextSignal:
    """One input the companion may answer with its own memories.

    ``text`` is bounded (callers clip it to about 1600 characters) and never
    carries attachment bytes. ``query`` is the person's own question when the
    site has one (the user's message, or a search query); only it is checked
    for questions about the librarian itself, never document text.
    ``offered_this_run`` lists fragment ids already offered in this run so the
    contributor never repeats one and counts them toward the per-run cap.
    """

    site: ContextSite
    conversation_id: int
    text: str
    run_id: int | None = None
    tool_name: str | None = None
    resource: tuple[str, int] | None = None
    offered_this_run: frozenset[str] = field(default_factory=frozenset)
    query: str | None = None
    # The new speaker on a switch turn (see :class:`SpeakerOverride`); ``None``
    # means the conversation's current speaker.
    speaker: SpeakerOverride | None = None


@dataclass(frozen=True)
class RelationshipFacts:
    """Raw facts about the person and the current librarian.

    The agent renders them per request in the trailing ``<agent_status>``
    block, counting days in the person's own timezone, so a number is never
    frozen into an appended block where it would go stale.
    """

    companion_name: str
    first_met_at: datetime | None
    conversations: int


@dataclass(frozen=True)
class ContextContribution:
    """One memory the companion offers, with the guidance the model reads.

    ``weight`` (everyday, past, heart) is how much the memory means to her; it
    is never a lock. ``owner`` names the librarian whose memory it is.
    """

    id: str
    weight: str
    text: str
    moment: ContributionMoment
    guidance: str
    owner: str | None = None


@dataclass(frozen=True)
class OwnMemory:
    """One of the librarian's own memories for her own look-ups.

    Every memory is hers; there are no categories. ``era`` and ``years``
    (Archive years) date lore when known; ``written_at`` dates a life story
    written for this person (``None`` for every other memory).
    """

    id: str
    weight: str
    text: str
    era: str | None = None
    years: str | None = None
    written_at: datetime | None = None


@dataclass(frozen=True)
class OwnTimelinePage:
    """A page of her memories in reading order, and where the next page starts."""

    memories: list[OwnMemory]
    total: int
    next_archive_year_start: int | None = None


@dataclass(frozen=True)
class OwnMemoryNeighbourhood:
    """One of her memories with its neighbours in reading order."""

    target: OwnMemory
    before: list[OwnMemory]
    after: list[OwnMemory]


@dataclass(frozen=True)
class CompanionIdentity:
    """Who the librarian of this conversation is."""

    ref: str
    name: str


class CompanionOwnMemoriesProtocol(Protocol):
    """The frozen companion's own memories, looked up by the companion herself."""

    identity: CompanionIdentity

    async def search_own(
        self,
        query: str,
        *,
        limit: int,
        chronological: bool = False,
    ) -> list[OwnMemory]:
        """Return her best matches; ``chronological`` lists them in timeline order."""
        ...

    async def life_stories(self) -> list[OwnMemory]:
        """Return the life stories written for this person, oldest first."""
        ...

    async def timeline_own(
        self,
        *,
        limit: int,
        archive_year_start: int | None = None,
    ) -> OwnTimelinePage:
        """Return her lore from an Archive year on (archive-tools-v24 timeline)."""
        ...

    async def timeline_page(self, *, page: int, size: int) -> OwnTimelinePage:
        """Return one page of every memory that is hers, in reading order."""
        ...

    async def read_own(self, memory_id: str, *, neighbours: int) -> OwnMemoryNeighbourhood | None:
        """Return one memory and ``neighbours`` on each side, or ``None`` if unknown."""
        ...

    async def guidance(self) -> str: ...

    async def said_since(self) -> datetime | None:
        """Return the cutoff before which past replies are not offered as "said"."""
        ...


class CompanionContextContributorProtocol(Protocol):
    """Decide which of the companion's own memories to offer for one signal."""

    async def contribute(self, signal: ContextSignal) -> list[ContextContribution]: ...


class CompanionPersonaLoaderProtocol(Protocol):
    """Resolve the account's active companion persona for a new conversation."""

    async def __call__(self, locale: str | None) -> CompanionPersona | None: ...


class CompanionHandoffProtocol(Protocol):
    """Who speaks in a conversation now, and who the account has chosen.

    ``current`` returns ``{ref, name, locale}`` of the conversation's current
    companion (latest handoff, else the one frozen at creation) or ``None`` for
    the plain archive assistant. ``active`` resolves the account's chosen
    companion persona for ``locale`` or ``None`` when the companion is disabled.
    """

    async def current(self, conversation_id: int) -> dict[str, str] | None: ...

    async def active(self, locale: str | None) -> CompanionPersona | None: ...

    async def relationship(self, conversation_id: int) -> RelationshipFacts | None:
        """Return the current librarian's relationship facts, or ``None``."""
        ...

    async def guidance_version(self, conversation_id: int) -> str | None:
        """Return the prompt version the conversation's guidance was last given at.

        The latest ``guidance_version`` stamped on a user entry (a handoff or a
        refresh), else the ``prompt_version`` frozen in the system entry.
        """
        ...


class CompanionRunObserverProtocol(Protocol):
    """Count a completed run toward the conversation companion's bond."""

    async def run_completed(self, conversation_id: int) -> None: ...


__all__ = [
    "CompanionContextContributorProtocol",
    "CompanionHandoffProtocol",
    "CompanionIdentity",
    "CompanionOwnMemoriesProtocol",
    "CompanionPersonaLoaderProtocol",
    "CompanionRunObserverProtocol",
    "ContextContribution",
    "ContextSignal",
    "ContextSite",
    "ContributionMoment",
    "OwnMemory",
    "OwnMemoryNeighbourhood",
    "OwnTimelinePage",
    "RelationshipFacts",
    "SpeakerOverride",
]
