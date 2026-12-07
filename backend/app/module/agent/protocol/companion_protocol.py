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

    ``id`` is the memory's id in the account's agent memory pool. ``title``
    names it ("Vellum — ..."); ``story`` says it is one of the central story
    memories (read-only) rather than one the agent wrote itself, and
    ``life_story`` that it is a life story she wrote for this person
    (read-only too). ``owner`` names
    the librarian who is speaking; the pool is shared by every librarian.
    ``weight`` is kept only for life stories and older callers (``None`` now).
    """

    id: str
    weight: str | None
    text: str
    moment: ContributionMoment
    guidance: str
    owner: str | None = None
    title: str | None = None
    story: bool = False
    life_story: bool = False


@dataclass(frozen=True)
class OwnMemory:
    """One of her memories as ``recall_my_memories`` lists it (a pool memory).

    ``written_at`` dates it when known.
    """

    id: str
    weight: str | None
    text: str
    era: str | None = None
    years: str | None = None
    written_at: datetime | None = None


@dataclass(frozen=True)
class CompanionIdentity:
    """Who the librarian of this conversation is."""

    ref: str
    name: str


class CompanionOwnMemoriesProtocol(Protocol):
    """What only the current librarian has: identity and guidance.

    The life stories she wrote for this person are memories of the account's
    agent memory pool while she speaks (``kind`` ``life_story``).
    """

    identity: CompanionIdentity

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
    "RelationshipFacts",
    "SpeakerOverride",
]
