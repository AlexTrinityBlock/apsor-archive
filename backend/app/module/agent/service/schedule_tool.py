"""Run the agent's ``manage_schedule`` tool (archive-tools-v45): the person's schedules.

``content`` is checked against the stored limit root sets in Settings
(``agent_config.schedule_instruction_max_chars``); list shows it as
``content_limit`` and a longer content fails with the limit named.

Every action goes through the Schedules API's own service and schemas, so the
presets, the time zone check, the field limits, and the per-account limit are
the same as on the Schedules page. Two rules are decided here from the run
row, never from a model argument:

* a run a schedule started (``agent_run.origin = 'schedule'``) may list and
  read schedules but never create, change, or delete one, so a schedule cannot
  multiply itself;
* a new schedule without ``time_zone`` takes the browser zone stored on the
  run's message, else the deployment's zone.

The model never sets ``auto_approve``. ``request_mail_calendar_writes=true``
makes the call wait for one approval card of the whole request; the Google
actions the person ticks there arrive as ``granted`` when the approved call
runs. ``false`` clears every grant at once (narrowing needs no card).
"""

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.module.agent.domain.schedule_domain import (
    MAX_SCHEDULES_PER_ACCOUNT,
    RUN_ORIGIN_SCHEDULE,
    SCHEDULE_GRANTS,
    ScheduleDraft,
    describe_recurrence,
    local_iso,
    normalize_grants,
    valid_time_zone,
)
from app.module.agent.domain.tool_args import ManageScheduleArgs
from app.module.agent.domain.xml_domain import attributes, clipped_text, xml_text
from app.module.agent.exception.domain_error import (
    AgentScheduleApprovalRequiredError,
    AgentScheduleInstructionTooLongError,
    AgentScheduleInvalidError,
    AgentScheduleRunWriteError,
    AgentScheduleToolUnavailableError,
)
from app.module.agent.protocol.tool_service_protocol import (
    AgentToolServices,
    ScheduleToolServiceProtocol,
)
from app.module.agent.schema.schedule_schema import (
    AgentScheduleCreateSchema,
    AgentScheduleSchema,
    AgentScheduleUpdateSchema,
)
from app.module.agent.service.schedule_service import days_to_mask, mask_to_days

SCHEDULES_PAGE = "/schedules"
# A listed schedule's content is clipped to this; get, create, and update show it whole.
LIST_CONTENT_CHARS = 600
# Tool argument names for the API's field names, in error messages.
_ARGUMENT_NAMES = {"name": "title", "instruction": "content"}

LIST_NOTE = (
    f"The person sees and edits these on the Schedules page ({SCHEDULES_PAGE}); each "
    "schedule runs in its own conversation. Change one with action update and its id. "
    "A clipped content ends in <truncated/>: action get with its id shows it whole; "
    "read it whole before an update of content, which replaces it. content_limit is the "
    "most characters a new or changed content may have (root sets it); a longer "
    "existing content keeps running unchanged."
)
SAVED_NOTE = (
    "It is on the Schedules page ({page}), where the person can run, pause, edit, or "
    "delete it. Each run writes into the schedule's own conversation in Chat."
)
DELETED_NOTE = (
    "The schedule is gone and will not run again. Its conversation stays in Chat with "
    "everything it wrote."
)
GRANTS_NOTE = (
    "Its runs send and trash mail and change calendar events only as auto_approve "
    "lists; every other such action waits for the person's approval."
)


@dataclass(frozen=True)
class _RunContext:
    """What the run making the call allows: writes, and the default time zone."""

    may_write: bool
    time_zone: str


def _service(services: AgentToolServices) -> ScheduleToolServiceProtocol:
    if services.schedules is None:
        raise AgentScheduleToolUnavailableError()
    return services.schedules


async def _run_context(
    schedules: ScheduleToolServiceProtocol, services: AgentToolServices, run_id: int | None
) -> _RunContext:
    """Read the run row: a schedule's run may only read; a missing run fails closed."""
    fallback = services.server_timezone if valid_time_zone(services.server_timezone) else "UTC"
    if run_id is None:
        return _RunContext(may_write=True, time_zone=fallback)
    facts = await schedules.run_facts(run_id)
    if facts is None:
        return _RunContext(may_write=False, time_zone=fallback)
    zone = facts.client_timezone
    return _RunContext(
        may_write=facts.origin != RUN_ORIGIN_SCHEDULE,
        time_zone=zone if zone is not None and valid_time_zone(zone) else fallback,
    )


def _invalid(exc: ValidationError) -> AgentScheduleInvalidError:
    """The Schedules API's own validation message, in the tool's argument names."""
    messages: list[str] = []
    for error in exc.errors()[:6]:
        location = ".".join(_ARGUMENT_NAMES.get(str(part), str(part)) for part in error["loc"])
        message = str(error.get("msg", "invalid value")).removeprefix("Value error, ")
        messages.append(f"{location}: {message}" if location else message)
    return AgentScheduleInvalidError("; ".join(messages) or "The schedule is not valid.")


async def _saving[T](call: Awaitable[T]) -> T:
    """Run a save or its preview; a too-long instruction is named as the content."""
    try:
        return await call
    except AgentScheduleInstructionTooLongError as exc:
        raise AgentScheduleInvalidError(
            f"content: {exc.length:,} characters is over the limit of {exc.limit:,} "
            "characters a schedule's content may have now; shorten it."
        ) from exc


def _create_payload(
    args: ManageScheduleArgs, context: _RunContext, granted: Sequence[str] | None
) -> AgentScheduleCreateSchema:
    try:
        return AgentScheduleCreateSchema.model_validate(
            {
                "name": args.title,
                "instruction": args.content,
                "recurrence": args.recurrence,
                "time_of_day": args.time_of_day,
                "run_date": args.run_date,
                "weekdays": args.weekdays,
                "interval_minutes": args.interval_minutes,
                "time_zone": args.time_zone or context.time_zone,
                "auto_approve": list(granted or []),
            }
        )
    except ValidationError as exc:
        raise _invalid(exc) from exc


def _update_payload(
    args: ManageScheduleArgs, granted: Sequence[str] | None
) -> AgentScheduleUpdateSchema:
    names = {
        "title": "name",
        "content": "instruction",
        "recurrence": "recurrence",
        "time_of_day": "time_of_day",
        "run_date": "run_date",
        "weekdays": "weekdays",
        "interval_minutes": "interval_minutes",
        "time_zone": "time_zone",
        "enabled": "enabled",
    }
    values: dict[str, Any] = {
        field: getattr(args, argument)
        for argument, field in names.items()
        if getattr(args, argument) is not None
    }
    if args.request_mail_calendar_writes is False:
        values["auto_approve"] = []
    elif args.request_mail_calendar_writes is True:
        values["auto_approve"] = list(granted or [])
    try:
        return AgentScheduleUpdateSchema.model_validate(values)
    except ValidationError as exc:
        raise _invalid(exc) from exc


def _checked_grants(args: ManageScheduleArgs, granted: Sequence[str] | None) -> list[str] | None:
    """The grants an approved request carries; a request never runs unapproved."""
    if args.request_mail_calendar_writes is not True:
        return None
    if granted is None:
        raise AgentScheduleApprovalRequiredError()
    return normalize_grants(list(granted))


async def run_manage_schedule(
    args: ManageScheduleArgs,
    services: AgentToolServices,
    *,
    run_id: int | None,
    granted: Sequence[str] | None = None,
) -> tuple[str, dict[str, Any], None]:
    """Run one action. ``granted`` is set only by an approved request's resolution."""
    schedules = _service(services)
    context = await _run_context(schedules, services, run_id)
    if args.action == "list":
        return _list_result(await schedules.list(), await schedules.instruction_limit())
    if args.action == "get":
        assert args.schedule_id is not None
        found = await schedules.get(args.schedule_id)
        content = f"<schedule_read>{_schedule_element(found)}</schedule_read>"
        return content, {"action": "get", "schedule_id": found.id}, None
    if not context.may_write:
        raise AgentScheduleRunWriteError()
    grants = _checked_grants(args, granted)
    if args.action == "create":
        created = await _saving(schedules.create(_create_payload(args, context, grants)))
        return _saved_result("schedule_created", "create", created, grants)
    assert args.schedule_id is not None
    if args.action == "update":
        updated = await _saving(schedules.update(args.schedule_id, _update_payload(args, grants)))
        return _saved_result("schedule_updated", "update", updated, grants)
    gone = await schedules.get(args.schedule_id)
    await schedules.delete(args.schedule_id)
    content = (
        f"<schedule_deleted{attributes({'id': gone.id, 'name': gone.name})}>"
        f"<note>{xml_text(DELETED_NOTE)}</note></schedule_deleted>"
    )
    return content, {"action": "delete", "schedule_id": gone.id, "name": gone.name}, None


async def schedule_request_preview(
    args: ManageScheduleArgs,
    services: AgentToolServices,
    *,
    run_id: int | None,
) -> dict[str, Any]:
    """The approval card of a request: the whole schedule as the call would leave it.

    Nothing is saved. A request that would fail anyway (a schedule's own run,
    an unknown id, fields that do not fit) raises the error it would end with.
    """
    schedules = _service(services)
    context = await _run_context(schedules, services, run_id)
    if not context.may_write:
        raise AgentScheduleRunWriteError()
    requested = list(SCHEDULE_GRANTS)
    before: ScheduleDraft | None = None
    if args.action == "create":
        after = await _saving(schedules.preview_create(_create_payload(args, context, requested)))
    else:
        assert args.schedule_id is not None
        before, after = await _saving(
            schedules.preview_update(args.schedule_id, _update_payload(args, requested))
        )
    return {
        "tool": "manage_schedule",
        "kind": "schedule_request",
        "action": args.action,
        "schedule_id": args.schedule_id,
        "schedule": _draft_view(after),
        "before": _draft_view(before) if before is not None else None,
        "requested_grants": requested,
    }


# ----- rendering ---------------------------------------------------------


def _recurrence_text(schedule: AgentScheduleSchema) -> str:
    return describe_recurrence(
        schedule.recurrence,
        schedule.time_of_day,
        days_to_mask(schedule.weekdays),
        schedule.interval_minutes,
        schedule.run_date,
    )


def _schedule_attributes(schedule: AgentScheduleSchema) -> dict[str, object]:
    values: dict[str, object] = {
        "id": schedule.id,
        "name": schedule.name,
        "recurrence": _recurrence_text(schedule),
        "time_zone": schedule.time_zone,
        "enabled": schedule.enabled,
    }
    if schedule.next_run_at is not None:
        values["next_run"] = local_iso(schedule.next_run_at, schedule.time_zone)
    values["auto_approve"] = " ".join(schedule.auto_approve) or "none"
    values["page"] = f"{SCHEDULES_PAGE}/{schedule.id}"
    return values


def _schedule_element(schedule: AgentScheduleSchema, *, limit: int | None = None) -> str:
    text = schedule.instruction
    body = clipped_text(text, limit) if limit is not None else xml_text(text)
    return f"<schedule{attributes(_schedule_attributes(schedule))}>{body}</schedule>"


def _schedule_data(schedule: AgentScheduleSchema) -> dict[str, Any]:
    return {
        "id": schedule.id,
        "name": schedule.name,
        "recurrence": _recurrence_text(schedule),
        "time_zone": schedule.time_zone,
        "enabled": schedule.enabled,
        "next_run_at": schedule.next_run_at.isoformat() if schedule.next_run_at else None,
        "auto_approve": list(schedule.auto_approve),
    }


def _list_result(
    schedules: list[AgentScheduleSchema], content_limit: int
) -> tuple[str, dict[str, Any], None]:
    head = attributes(
        {
            "count": len(schedules),
            "limit": MAX_SCHEDULES_PER_ACCOUNT,
            "content_limit": content_limit,
            "page": SCHEDULES_PAGE,
        }
    )
    if not schedules:
        content = (
            f"<schedules{head}><note>{xml_text('The person has no schedules yet.')}</note>"
            "</schedules>"
        )
    else:
        items = "".join(_schedule_element(item, limit=LIST_CONTENT_CHARS) for item in schedules)
        content = f"<schedules{head}>{items}<note>{xml_text(LIST_NOTE)}</note></schedules>"
    data = {"action": "list", "count": len(schedules), "schedules": [s.id for s in schedules]}
    return content, data, None


def _saved_result(
    element: str,
    action: str,
    schedule: AgentScheduleSchema,
    grants: list[str] | None,
) -> tuple[str, dict[str, Any], None]:
    notes = [SAVED_NOTE.format(page=f"{SCHEDULES_PAGE}/{schedule.id}")]
    if grants is not None or schedule.auto_approve:
        notes.append(GRANTS_NOTE)
    body = "".join(f"<note>{xml_text(note)}</note>" for note in notes)
    content = f"<{element}>{_schedule_element(schedule)}{body}</{element}>"
    data: dict[str, Any] = {
        "action": action,
        "schedule_id": schedule.id,
        "schedule": _schedule_data(schedule),
    }
    if grants is not None:
        data["granted"] = grants
    return content, data, None


def _draft_view(draft: ScheduleDraft) -> dict[str, Any]:
    """One side of the approval card (the person's own text, never translated)."""
    return {
        "name": draft.name,
        "instruction": draft.instruction,
        "recurrence": draft.recurrence,
        "recurrence_text": describe_recurrence(
            draft.recurrence,
            draft.time_of_day,
            draft.weekdays,
            draft.interval_minutes,
            draft.run_date,
        ),
        "time_of_day": draft.time_of_day.strftime("%H:%M") if draft.time_of_day else None,
        "run_date": draft.run_date.isoformat() if draft.run_date else None,
        "weekdays": mask_to_days(draft.weekdays),
        "interval_minutes": draft.interval_minutes,
        "time_zone": draft.time_zone,
        "enabled": draft.enabled,
        "next_run_at": draft.next_run_at.isoformat() if draft.next_run_at else None,
        "auto_approve": list(draft.auto_approve),
    }


__all__ = ["run_manage_schedule", "schedule_request_preview"]
