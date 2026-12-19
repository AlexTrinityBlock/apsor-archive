"""Ports of the headless-run executor and the wake-up dispatcher.

Both run in the dedicated worker. Their cross-owner claims run in a
maintenance session and return ids only; everything else runs in the owner's
own ``user_session``. Background work is reached only through
``BackgroundWorkProbeProtocol``, so the dispatcher never knows how the work is
done, and the work never knows about the agent.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.module.agent.domain.agent_domain import EntryDraft
from app.module.agent.model.agent_model import (
    AgentConversationModel,
    AgentEntryModel,
    AgentRunModel,
)
from app.module.agent.model.agent_wakeup_model import AgentWakeupModel


@dataclass(frozen=True)
class ClaimedRun:
    """A headless run the executor now holds (ids and its fence token only)."""

    run_id: int
    user_id: int
    role: str
    conversation_id: int
    token: str


@dataclass(frozen=True)
class ClaimedWakeup:
    """One origin run's open wake-ups, leased together under one token."""

    user_id: int
    role: str
    active_account: bool
    conversation_id: int
    origin_run_id: int
    token: str


@dataclass(frozen=True)
class UnfinishedWork:
    """A background job of the origin run that has not ended yet."""

    download_id: int
    url: str | None
    path: str | None


class BackgroundWorkProbeProtocol(Protocol):
    """What one account's background work started by a run is still doing."""

    async def unfinished(self, origin_run_id: int) -> Sequence[UnfinishedWork]:
        """Jobs started by ``origin_run_id`` that asked to wake the agent and are not done."""
        ...


class AgentWakeupRepositoryProtocol(Protocol):
    """One owner's wake-ups and the transcript writes that deliver them.

    Every call runs in the one owner transaction the dispatcher opened, so
    the notification entry, the run, and the rows' outcome commit together.
    """

    async def owned_group(self, origin_run_id: int, token: str) -> list[AgentWakeupModel]: ...

    async def lock_conversation(self, conversation_id: int) -> AgentConversationModel | None: ...

    async def has_active_run(self, conversation_id: int) -> bool: ...

    async def run_user_entry_id(self, run_id: int) -> int | None: ...

    async def last_real_user_entry(self, conversation_id: int) -> AgentEntryModel | None: ...

    async def automatic_count_since(self, conversation_id: int, after_entry_id: int) -> int: ...

    async def append_entry(
        self,
        conversation: AgentConversationModel,
        draft: EntryDraft,
        *,
        now: datetime,
        background: bool,
    ) -> AgentEntryModel: ...

    async def create_wakeup_run(
        self,
        conversation_id: int,
        entry_id: int,
        *,
        now: datetime,
    ) -> AgentRunModel: ...

    async def settle(
        self,
        rows: Sequence[AgentWakeupModel],
        *,
        status: str,
        now: datetime,
        reason: str | None = None,
        delivered_run_id: int | None = None,
    ) -> None: ...

    async def postpone(
        self,
        rows: Sequence[AgentWakeupModel],
        *,
        status: str,
        deliver_after: datetime,
    ) -> None: ...


class AgentRunQueueProtocol(Protocol):
    """Cross-owner headless run claims; maintenance session, ids only."""

    async def claim(self, now: datetime, lease_until: datetime) -> ClaimedRun | None: ...

    async def recover_stale(self, now: datetime) -> list[int]: ...


class AgentWakeupQueueProtocol(Protocol):
    """Cross-owner wake-up claims; maintenance session, ids only."""

    async def claim(self, now: datetime, lease_until: datetime) -> ClaimedWakeup | None: ...


__all__ = [
    "AgentRunQueueProtocol",
    "AgentWakeupQueueProtocol",
    "AgentWakeupRepositoryProtocol",
    "BackgroundWorkProbeProtocol",
    "ClaimedRun",
    "ClaimedWakeup",
    "UnfinishedWork",
]
