"""Ports of daily schedules: the owner's repository and the worker's claims.

The schedule dispatcher claims due schedules across owners in a maintenance
session (ids and a fence token only); every other read and write runs in the
owner's own ``user_session``. The schedule's conversation is created through
``ScheduleConversationFactory``, which opens its own short sessions.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.module.agent.model.agent_model import AgentRunModel
from app.module.agent.model.agent_schedule_model import AgentScheduleModel


@dataclass(frozen=True)
class ClaimedSchedule:
    """A due schedule the dispatcher now holds (ids and its fence token only)."""

    schedule_id: int
    user_id: int
    role: str
    active_account: bool
    token: str


@dataclass(frozen=True)
class ScheduleRunState:
    """What became of a run a schedule started."""

    status: str
    error_code: str | None


@dataclass(frozen=True)
class ScheduleRunFacts:
    """What the agent's schedule tool needs from the run making the call.

    ``origin`` is the run row's own (``user``, ``wakeup``, or ``schedule``);
    ``client_timezone`` is the browser zone stored on the run's message, if any.
    """

    origin: str
    client_timezone: str | None


class AgentScheduleQueueProtocol(Protocol):
    """Cross-owner schedule claims; maintenance session, ids only."""

    async def claim(self, now: datetime, lease_until: datetime) -> ClaimedSchedule | None: ...


class ScheduleConversationFactory(Protocol):
    """Create a schedule's conversation (its own sessions); returns its id."""

    async def __call__(self, user_id: int, role: str, *, title: str, locale: str) -> int: ...


class AgentScheduleRepositoryProtocol(Protocol):
    """One owner's schedules, for the API and the dispatcher's owner transaction."""

    async def list_owned(self) -> list[AgentScheduleModel]: ...

    async def count(self) -> int: ...

    async def lock_account(self) -> None: ...

    async def get(self, schedule_id: int, *, lock: bool = False) -> AgentScheduleModel | None: ...

    async def add(self, schedule: AgentScheduleModel) -> AgentScheduleModel: ...

    async def delete(self, schedule: AgentScheduleModel) -> None: ...

    async def set_conversation_endpoint(
        self, conversation_id: int, endpoint_id: int | None
    ) -> None: ...

    async def rename_conversation(
        self, conversation_id: int, title: str, *, now: datetime
    ) -> None: ...

    async def expire_schedule_runs(self, schedule_id: int, *, now: datetime) -> list[int]: ...

    async def run_states(self, run_ids: Sequence[int]) -> dict[int, ScheduleRunState]: ...

    async def run_facts(self, run_id: int) -> ScheduleRunFacts | None: ...

    async def held(
        self, schedule_id: int, token: str, *, lock: bool
    ) -> AgentScheduleModel | None: ...

    async def conversation_available(self, conversation_id: int) -> bool: ...

    async def active_run(self, conversation_id: int) -> AgentRunModel | None: ...

    async def expire_waiting_run(
        self, run: AgentRunModel, *, now: datetime, reason: str
    ) -> list[int]: ...

    async def release(
        self,
        schedule: AgentScheduleModel,
        *,
        retry_after: datetime | None = None,
    ) -> None: ...

    async def record_firing(
        self,
        schedule: AgentScheduleModel,
        *,
        now: datetime,
        next_run_at: datetime | None,
        conversation_id: int | None,
        history: list[dict[str, Any]] | None,
    ) -> None: ...


__all__ = [
    "AgentScheduleQueueProtocol",
    "AgentScheduleRepositoryProtocol",
    "ClaimedSchedule",
    "ScheduleConversationFactory",
    "ScheduleRunFacts",
    "ScheduleRunState",
]
