"""The signed-in account's daily schedules: create, list, edit, delete, run now.

Every call runs in the request's owner-scoped transaction; the worker's
schedule dispatcher does the firing. The service only decides fields and the
next occurrence: ``next_run_at`` is recomputed whenever the timing changes or
the schedule is switched on, and cleared while it is paused. "Run now" sets
``run_now_requested_at`` and never moves ``next_run_at``.
"""

from datetime import datetime
from typing import Any

from app.module.agent.domain.schedule_domain import (
    MAX_SCHEDULES_PER_ACCOUNT,
    RECURRENCE_WEEKLY,
    Recurrence,
    next_occurrence,
)
from app.module.agent.exception.domain_error import (
    AgentScheduleInvalidError,
    AgentScheduleLimitError,
    AgentScheduleNotFoundError,
)
from app.module.agent.model.agent_schedule_model import AgentScheduleModel
from app.module.agent.protocol.schedule_protocol import (
    AgentScheduleRepositoryProtocol,
    ScheduleRunState,
)
from app.module.agent.schema.schedule_schema import (
    AgentScheduleCreateSchema,
    AgentScheduleDetailSchema,
    AgentScheduleRunSchema,
    AgentScheduleSchema,
    AgentScheduleUpdateSchema,
    recurrence_problem,
)
from app.shared.time import utcnow


def days_to_mask(days: list[int] | None) -> int | None:
    """ISO day numbers (1 is Monday) as the stored bitmask (bit 0 is Monday)."""
    if days is None:
        return None
    mask = 0
    for day in days:
        mask |= 1 << (day - 1)
    return mask


def mask_to_days(mask: int | None) -> list[int] | None:
    if mask is None:
        return None
    return [day for day in range(1, 8) if mask & (1 << (day - 1))]


def _next_run(schedule: AgentScheduleModel, now: datetime) -> datetime | None:
    if not schedule.enabled:
        return None
    return next_occurrence(
        Recurrence(
            kind=schedule.recurrence,
            time_zone=schedule.time_zone,
            time_of_day=schedule.time_of_day,
            weekdays=schedule.weekdays,
            interval_minutes=schedule.interval_minutes,
            anchor=schedule.anchor_at,
        ),
        now,
    )


def _runs(history: object, states: dict[int, ScheduleRunState]) -> list[AgentScheduleRunSchema]:
    """The stored firings joined with their runs' current status, newest first."""
    runs: list[AgentScheduleRunSchema] = []
    for item in history if isinstance(history, list) else []:
        if not isinstance(item, dict):
            continue
        run_id = item.get("run_id")
        error_code = item.get("error_code")
        if isinstance(run_id, int):
            state = states.get(run_id)
            if state is None:
                continue  # the run is gone with its conversation
            status, error_code = state.status, state.error_code
        else:
            status = "failed"
        try:
            runs.append(
                AgentScheduleRunSchema.model_validate(
                    {
                        "at": item["at"],
                        "scheduled_for": item["scheduled_for"],
                        "status": status,
                        "error_code": error_code if isinstance(error_code, str) else None,
                        "entry_id": item["entry_id"],
                        "conversation_id": item.get("conversation_id"),
                        "run_id": run_id if isinstance(run_id, int) else None,
                        "manual": bool(item.get("manual")),
                        "merged_count": int(item.get("merged_count") or 0),
                    }
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return runs


def _run_ids(history: object) -> list[int]:
    if not isinstance(history, list):
        return []
    return [
        item["run_id"]
        for item in history
        if isinstance(item, dict) and isinstance(item.get("run_id"), int)
    ]


class AgentScheduleService:
    """One account's schedules (owner-only RLS on the request transaction)."""

    def __init__(self, repository: AgentScheduleRepositoryProtocol) -> None:
        self.repository = repository

    async def list(self) -> list[AgentScheduleSchema]:
        schedules = await self.repository.list_owned()
        latest = [run_id for schedule in schedules for run_id in _run_ids(schedule.history)[:1]]
        states = await self.repository.run_states(latest)
        return [self._schema(schedule, states) for schedule in schedules]

    async def get(self, schedule_id: int) -> AgentScheduleDetailSchema:
        return await self._detail(await self._owned(schedule_id))

    async def create(self, payload: AgentScheduleCreateSchema) -> AgentScheduleDetailSchema:
        await self.repository.lock_account()
        if await self.repository.count() >= MAX_SCHEDULES_PER_ACCOUNT:
            raise AgentScheduleLimitError(MAX_SCHEDULES_PER_ACCOUNT)
        now = utcnow()
        schedule = AgentScheduleModel(
            name=payload.name,
            instruction=payload.instruction,
            recurrence=payload.recurrence,
            time_of_day=payload.time_of_day,
            weekdays=days_to_mask(payload.weekdays),
            interval_minutes=payload.interval_minutes,
            time_zone=payload.time_zone,
            locale=payload.locale,
            enabled=payload.enabled,
            allow_mail_calendar_writes=payload.allow_mail_calendar_writes,
            anchor_at=now,
            history=[],
            created_at=now,
            updated_at=now,
        )
        schedule.next_run_at = _next_run(schedule, now)
        return await self._detail(await self.repository.add(schedule))

    async def update(
        self, schedule_id: int, payload: AgentScheduleUpdateSchema
    ) -> AgentScheduleDetailSchema:
        schedule = await self._owned(schedule_id, lock=True)
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
        for name in ("name", "instruction", "recurrence", "time_zone", "locale"):
            if changes.get(name) is None:
                changes.pop(name, None)
        for name in ("enabled", "allow_mail_calendar_writes"):
            if name in changes and changes[name] is None:
                changes.pop(name)
        recurrence = changes.get("recurrence", schedule.recurrence)
        if "recurrence" in changes and recurrence != schedule.recurrence:
            # A new preset starts from the fields this request gives.
            time_of_day = changes.get("time_of_day")
            weekdays = changes.get("weekdays")
            interval = changes.get("interval_minutes")
        else:
            time_of_day = changes.get("time_of_day", schedule.time_of_day)
            weekdays = changes.get("weekdays", mask_to_days(schedule.weekdays))
            interval = changes.get("interval_minutes", schedule.interval_minutes)
        problem = recurrence_problem(recurrence, time_of_day, weekdays, interval)
        if problem is not None:
            raise AgentScheduleInvalidError(problem)

        now = utcnow()
        renamed = "name" in changes and changes["name"] != schedule.name
        mask = days_to_mask(weekdays) if recurrence == RECURRENCE_WEEKLY else None
        time_zone = changes.get("time_zone", schedule.time_zone)
        before = (
            schedule.recurrence,
            schedule.time_of_day,
            schedule.weekdays,
            schedule.interval_minutes,
            schedule.time_zone,
        )
        timing = before != (recurrence, time_of_day, mask, interval, time_zone)
        switched_on = changes.get("enabled") is True and not schedule.enabled
        schedule.name = changes.get("name", schedule.name)
        schedule.instruction = changes.get("instruction", schedule.instruction)
        schedule.recurrence = recurrence
        schedule.time_of_day = time_of_day
        schedule.weekdays = mask
        schedule.interval_minutes = interval
        schedule.time_zone = time_zone
        schedule.locale = changes.get("locale", schedule.locale)
        schedule.enabled = changes.get("enabled", schedule.enabled)
        schedule.allow_mail_calendar_writes = changes.get(
            "allow_mail_calendar_writes", schedule.allow_mail_calendar_writes
        )
        if timing or switched_on:
            # An interval counts from this edit; a calendar preset ignores it.
            schedule.anchor_at = now
        if timing or switched_on or not schedule.enabled:
            schedule.next_run_at = _next_run(schedule, now)
            schedule.retry_after = None
        schedule.updated_at = now
        if renamed and schedule.conversation_id is not None:
            await self.repository.rename_conversation(
                schedule.conversation_id, schedule.name, now=now
            )
        return await self._detail(schedule)

    async def delete(self, schedule_id: int) -> None:
        """Delete the schedule; its conversation stays, and a waiting run's approvals expire."""
        schedule = await self._owned(schedule_id, lock=True)
        await self.repository.expire_schedule_runs(schedule.id, now=utcnow())
        await self.repository.delete(schedule)

    async def run_now(self, schedule_id: int) -> AgentScheduleDetailSchema:
        """Ask the worker to fire once now; the regular timetable does not move."""
        schedule = await self._owned(schedule_id, lock=True)
        if schedule.run_now_requested_at is None:
            schedule.run_now_requested_at = utcnow()
        return await self._detail(schedule)

    # ----- helpers ------------------------------------------------------

    async def _owned(self, schedule_id: int, *, lock: bool = False) -> AgentScheduleModel:
        schedule = await self.repository.get(schedule_id, lock=lock)
        if schedule is None:
            raise AgentScheduleNotFoundError(schedule_id)
        return schedule

    async def _detail(self, schedule: AgentScheduleModel) -> AgentScheduleDetailSchema:
        states = await self.repository.run_states(_run_ids(schedule.history))
        base = self._schema(schedule, states)
        return AgentScheduleDetailSchema(
            **base.model_dump(), recent_runs=_runs(schedule.history, states)
        )

    @staticmethod
    def _schema(
        schedule: AgentScheduleModel, states: dict[int, ScheduleRunState]
    ) -> AgentScheduleSchema:
        recent = _runs(schedule.history, states)
        return AgentScheduleSchema(
            id=schedule.id,
            name=schedule.name,
            instruction=schedule.instruction,
            recurrence=schedule.recurrence,  # type: ignore[arg-type]
            time_of_day=schedule.time_of_day,
            weekdays=mask_to_days(schedule.weekdays),
            interval_minutes=schedule.interval_minutes,
            time_zone=schedule.time_zone,
            locale=schedule.locale,  # type: ignore[arg-type]
            enabled=schedule.enabled,
            allow_mail_calendar_writes=schedule.allow_mail_calendar_writes,
            conversation_id=schedule.conversation_id,
            next_run_at=schedule.next_run_at,
            run_now_requested_at=schedule.run_now_requested_at,
            last_run=recent[0] if recent else None,
            created_at=schedule.created_at,
            updated_at=schedule.updated_at,
        )


__all__ = ["AgentScheduleService", "days_to_mask", "mask_to_days"]
