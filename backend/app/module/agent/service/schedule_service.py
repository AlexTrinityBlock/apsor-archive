"""The signed-in account's daily schedules: create, list, edit, delete, run now.

Every call runs in the request's owner-scoped transaction; the worker's
schedule dispatcher does the firing. The service only decides fields and the
next occurrence: ``next_run_at`` is recomputed whenever the timing changes or
the schedule is switched on, and cleared while it is paused. "Run now" sets
``run_now_requested_at`` and never moves ``next_run_at``. A ``once``
schedule can only be saved switched on while its date and time are still
ahead; the dispatcher switches it off when it fires.

An instruction is checked against the stored limit
(``agent_config.schedule_instruction_max_chars``, read when needed) on create
and on an update that changes it. Lowering the limit never touches an existing
schedule: it keeps firing whole, and its other fields can still be changed.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.module.agent.domain.schedule_domain import (
    MAX_SCHEDULES_PER_ACCOUNT,
    RECURRENCE_ONCE,
    RECURRENCE_WEEKLY,
    Recurrence,
    ScheduleDraft,
    next_occurrence,
    normalize_grants,
)
from app.module.agent.exception.domain_error import (
    AgentEndpointNotSelectableError,
    AgentScheduleInstructionTooLongError,
    AgentScheduleInvalidError,
    AgentScheduleLimitError,
    AgentScheduleNotFoundError,
)
from app.module.agent.model.agent_schedule_model import AgentScheduleModel
from app.module.agent.protocol.schedule_protocol import (
    AgentScheduleRepositoryProtocol,
    ScheduleRunFacts,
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

ONCE_PASSED = (
    "A once schedule's run_date and time_of_day are already past in its time_zone; "
    "choose a later time, or save it switched off."
)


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
            run_date=schedule.run_date,
        ),
        now,
    )


def _new_schedule(payload: AgentScheduleCreateSchema, now: datetime) -> AgentScheduleModel:
    schedule = AgentScheduleModel(
        name=payload.name,
        instruction=payload.instruction,
        recurrence=payload.recurrence,
        time_of_day=payload.time_of_day,
        weekdays=days_to_mask(payload.weekdays),
        interval_minutes=payload.interval_minutes,
        run_date=payload.run_date,
        time_zone=payload.time_zone,
        locale=payload.locale,
        enabled=payload.enabled,
        auto_approve=normalize_grants(payload.auto_approve),
        anchor_at=now,
        history=[],
        created_at=now,
        updated_at=now,
    )
    schedule.next_run_at = _next_run(schedule, now)
    if schedule.enabled and schedule.next_run_at is None:
        raise AgentScheduleInvalidError(ONCE_PASSED)
    return schedule


def _draft(schedule: AgentScheduleModel) -> ScheduleDraft:
    return ScheduleDraft(
        name=schedule.name,
        instruction=schedule.instruction,
        recurrence=schedule.recurrence,
        time_of_day=schedule.time_of_day,
        weekdays=schedule.weekdays,
        interval_minutes=schedule.interval_minutes,
        run_date=schedule.run_date,
        time_zone=schedule.time_zone,
        enabled=schedule.enabled,
        auto_approve=tuple(normalize_grants(schedule.auto_approve)),
        next_run_at=schedule.next_run_at,
    )


@dataclass(frozen=True)
class _UpdatePlan:
    """The fields an update leaves, and whether the timetable restarts."""

    draft: ScheduleDraft
    locale: str
    # The anchor moves to now (the timing changed or the schedule was switched on).
    reanchor: bool
    # ``next_run_at`` is recomputed (also when the schedule is paused).
    reschedule: bool


def _plan_update(
    schedule: AgentScheduleModel, payload: AgentScheduleUpdateSchema, now: datetime
) -> _UpdatePlan:
    """Decide every field of an update without touching the row."""
    changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
    for name in ("name", "instruction", "recurrence", "time_zone", "locale"):
        if changes.get(name) is None:
            changes.pop(name, None)
    for name in ("enabled", "auto_approve"):
        if name in changes and changes[name] is None:
            changes.pop(name)
    recurrence = changes.get("recurrence", schedule.recurrence)
    if "recurrence" in changes and recurrence != schedule.recurrence:
        # A new preset starts from the fields this request gives.
        time_of_day = changes.get("time_of_day")
        weekdays = changes.get("weekdays")
        interval = changes.get("interval_minutes")
        run_date = changes.get("run_date")
    else:
        time_of_day = changes.get("time_of_day", schedule.time_of_day)
        weekdays = changes.get("weekdays", mask_to_days(schedule.weekdays))
        interval = changes.get("interval_minutes", schedule.interval_minutes)
        run_date = changes.get("run_date", schedule.run_date)
    problem = recurrence_problem(recurrence, time_of_day, weekdays, interval, run_date)
    if problem is not None:
        raise AgentScheduleInvalidError(problem)

    mask = days_to_mask(weekdays) if recurrence == RECURRENCE_WEEKLY else None
    time_zone = changes.get("time_zone", schedule.time_zone)
    before = (
        schedule.recurrence,
        schedule.time_of_day,
        schedule.weekdays,
        schedule.interval_minutes,
        schedule.run_date,
        schedule.time_zone,
    )
    timing = before != (recurrence, time_of_day, mask, interval, run_date, time_zone)
    switched_on = changes.get("enabled") is True and not schedule.enabled
    enabled = changes.get("enabled", schedule.enabled)
    reschedule = timing or switched_on or not enabled
    next_run_at = schedule.next_run_at
    if reschedule:
        next_run_at = (
            next_occurrence(
                Recurrence(
                    kind=recurrence,
                    time_zone=time_zone,
                    time_of_day=time_of_day,
                    weekdays=mask,
                    interval_minutes=interval,
                    anchor=now if timing or switched_on else schedule.anchor_at,
                    run_date=run_date,
                ),
                now,
            )
            if enabled
            else None
        )
        if enabled and next_run_at is None and recurrence == RECURRENCE_ONCE:
            raise AgentScheduleInvalidError(ONCE_PASSED)
    return _UpdatePlan(
        draft=ScheduleDraft(
            name=changes.get("name", schedule.name),
            instruction=changes.get("instruction", schedule.instruction),
            recurrence=recurrence,
            time_of_day=time_of_day,
            weekdays=mask,
            interval_minutes=interval,
            run_date=run_date,
            time_zone=time_zone,
            enabled=enabled,
            auto_approve=tuple(
                normalize_grants(changes.get("auto_approve", schedule.auto_approve))
            ),
            next_run_at=next_run_at,
        ),
        locale=changes.get("locale", schedule.locale),
        reanchor=timing or switched_on,
        reschedule=reschedule,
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

    def __init__(
        self,
        repository: AgentScheduleRepositoryProtocol,
        *,
        instruction_limit: Callable[[], Awaitable[int]],
        endpoint_check: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        self.repository = repository
        # Raises unless the account may choose the endpoint and it is usable.
        self._endpoint_check = endpoint_check
        # Reads the stored limit (``agent_config``, read-all) in the same session.
        self._instruction_limit = instruction_limit

    async def instruction_limit(self) -> int:
        """The longest instruction a schedule may be saved with now."""
        return await self._instruction_limit()

    async def list(self) -> list[AgentScheduleSchema]:
        schedules = await self.repository.list_owned()
        latest = [run_id for schedule in schedules for run_id in _run_ids(schedule.history)[:1]]
        states = await self.repository.run_states(latest)
        return [self._schema(schedule, states) for schedule in schedules]

    async def get(self, schedule_id: int) -> AgentScheduleDetailSchema:
        return await self._detail(await self._owned(schedule_id))

    async def create(self, payload: AgentScheduleCreateSchema) -> AgentScheduleDetailSchema:
        await self.repository.lock_account()
        await self._check_limit()
        await self._check_instruction(payload.instruction)
        if payload.chat_endpoint_id is not None:
            await self._check_endpoint(payload.chat_endpoint_id)
        now = utcnow()
        schedule = _new_schedule(payload, now)
        schedule.chat_provider_config_id = payload.chat_endpoint_id
        return await self._detail(await self.repository.add(schedule))

    async def preview_create(self, payload: AgentScheduleCreateSchema) -> ScheduleDraft:
        """What ``create`` would store now, without storing it (the limit is checked)."""
        await self._check_limit()
        await self._check_instruction(payload.instruction)
        return _draft(_new_schedule(payload, utcnow()))

    async def update(
        self, schedule_id: int, payload: AgentScheduleUpdateSchema
    ) -> AgentScheduleDetailSchema:
        schedule = await self._owned(schedule_id, lock=True)
        await self._check_changed_instruction(schedule, payload)
        now = utcnow()
        plan = _plan_update(schedule, payload, now)
        renamed = plan.draft.name != schedule.name
        schedule.name = plan.draft.name
        schedule.instruction = plan.draft.instruction
        schedule.recurrence = plan.draft.recurrence
        schedule.time_of_day = plan.draft.time_of_day
        schedule.weekdays = plan.draft.weekdays
        schedule.interval_minutes = plan.draft.interval_minutes
        schedule.run_date = plan.draft.run_date
        schedule.time_zone = plan.draft.time_zone
        schedule.locale = plan.locale
        schedule.enabled = plan.draft.enabled
        schedule.auto_approve = list(plan.draft.auto_approve)
        if plan.reanchor:
            # An interval counts from this edit; a calendar preset ignores it.
            schedule.anchor_at = now
        if plan.reschedule:
            schedule.next_run_at = plan.draft.next_run_at
            schedule.retry_after = None
        schedule.updated_at = now
        if renamed and schedule.conversation_id is not None:
            await self.repository.rename_conversation(
                schedule.conversation_id, schedule.name, now=now
            )
        if "chat_endpoint_id" in payload.model_fields_set:
            if payload.chat_endpoint_id is not None:
                await self._check_endpoint(payload.chat_endpoint_id)
            schedule.chat_provider_config_id = payload.chat_endpoint_id
            if schedule.conversation_id is not None:
                await self.repository.set_conversation_endpoint(
                    schedule.conversation_id, payload.chat_endpoint_id
                )
        return await self._detail(schedule)

    async def preview_update(
        self, schedule_id: int, payload: AgentScheduleUpdateSchema
    ) -> tuple[ScheduleDraft, ScheduleDraft]:
        """The schedule now and as ``update`` would leave it, without changing it."""
        schedule = await self._owned(schedule_id)
        await self._check_changed_instruction(schedule, payload)
        return _draft(schedule), _plan_update(schedule, payload, utcnow()).draft

    async def run_facts(self, run_id: int) -> ScheduleRunFacts | None:
        """Who started the run and the person's clock on its message (owner-scoped)."""
        return await self.repository.run_facts(run_id)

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

    async def _check_endpoint(self, endpoint_id: int) -> None:
        if self._endpoint_check is None:
            raise AgentEndpointNotSelectableError(endpoint_id)
        await self._endpoint_check(endpoint_id)

    async def _check_limit(self) -> None:
        if await self.repository.count() >= MAX_SCHEDULES_PER_ACCOUNT:
            raise AgentScheduleLimitError(MAX_SCHEDULES_PER_ACCOUNT)

    async def _check_instruction(self, instruction: str) -> None:
        limit = await self._instruction_limit()
        if len(instruction) > limit:
            raise AgentScheduleInstructionTooLongError(len(instruction), limit)

    async def _check_changed_instruction(
        self, schedule: AgentScheduleModel, payload: AgentScheduleUpdateSchema
    ) -> None:
        """Check only an instruction the update changes; the stored one stays as it is."""
        if payload.instruction is not None and payload.instruction != schedule.instruction:
            await self._check_instruction(payload.instruction)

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
            run_date=schedule.run_date,
            time_zone=schedule.time_zone,
            locale=schedule.locale,  # type: ignore[arg-type]
            enabled=schedule.enabled,
            auto_approve=normalize_grants(schedule.auto_approve),  # type: ignore[arg-type]
            conversation_id=schedule.conversation_id,
            chat_endpoint_id=schedule.chat_provider_config_id,
            next_run_at=schedule.next_run_at,
            run_now_requested_at=schedule.run_now_requested_at,
            last_run=recent[0] if recent else None,
            created_at=schedule.created_at,
            updated_at=schedule.updated_at,
        )


__all__ = ["AgentScheduleService", "days_to_mask", "mask_to_days"]
