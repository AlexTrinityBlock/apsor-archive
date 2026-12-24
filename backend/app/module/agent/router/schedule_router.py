"""HTTP adapters for the signed-in account's daily schedules.

Personal data: every account reads and writes only its own schedules
(owner-only RLS); root has no cross-account view. The worker fires them; these
routes only edit them and record a "Run now" request.
"""

from fastapi import APIRouter, Depends, Response, status

from app.dependency.auth import require_authenticated
from app.module.agent.dependencies import get_schedule_service
from app.module.agent.schema.schedule_schema import (
    AgentScheduleCreateSchema,
    AgentScheduleDetailSchema,
    AgentScheduleLimitsSchema,
    AgentScheduleSchema,
    AgentScheduleUpdateSchema,
)
from app.module.agent.service.schedule_service import AgentScheduleService
from app.shared.types.list_response import ListResponseSchema

router = APIRouter(
    prefix="/schedules",
    tags=["agent"],
    dependencies=[Depends(require_authenticated)],
)


@router.get(
    "",
    response_model=ListResponseSchema[AgentScheduleSchema],
    operation_id="listAgentSchedules",
)
async def list_schedules(
    service: AgentScheduleService = Depends(get_schedule_service),
) -> ListResponseSchema[AgentScheduleSchema]:
    """List the account's schedules (at most 50) with what each did last."""
    resources = await service.list()
    return ListResponseSchema[AgentScheduleSchema](
        total_results=len(resources),
        start_index=1,
        items_per_page=len(resources),
        resources=resources,
    )


@router.post(
    "",
    response_model=AgentScheduleDetailSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createAgentSchedule",
)
async def create_schedule(
    payload: AgentScheduleCreateSchema,
    service: AgentScheduleService = Depends(get_schedule_service),
) -> AgentScheduleDetailSchema:
    """Create a schedule; its conversation is created when it first runs."""
    return await service.create(payload)


@router.get(
    "/limits",
    response_model=AgentScheduleLimitsSchema,
    operation_id="getAgentScheduleLimits",
)
async def get_schedule_limits(
    service: AgentScheduleService = Depends(get_schedule_service),
) -> AgentScheduleLimitsSchema:
    """The longest instruction a schedule may be saved with now (root sets it)."""
    return AgentScheduleLimitsSchema(instruction_max_chars=await service.instruction_limit())


@router.get(
    "/{schedule_id}",
    response_model=AgentScheduleDetailSchema,
    operation_id="getAgentSchedule",
)
async def get_schedule(
    schedule_id: int,
    service: AgentScheduleService = Depends(get_schedule_service),
) -> AgentScheduleDetailSchema:
    """Return one schedule with its recent runs (newest first, at most 10)."""
    return await service.get(schedule_id)


@router.patch(
    "/{schedule_id}",
    response_model=AgentScheduleDetailSchema,
    operation_id="updateAgentSchedule",
)
async def update_schedule(
    schedule_id: int,
    payload: AgentScheduleUpdateSchema,
    service: AgentScheduleService = Depends(get_schedule_service),
) -> AgentScheduleDetailSchema:
    """Change any of a schedule's fields; a rename also renames its conversation."""
    return await service.update(schedule_id, payload)


@router.delete(
    "/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteAgentSchedule",
)
async def delete_schedule(
    schedule_id: int,
    service: AgentScheduleService = Depends(get_schedule_service),
) -> Response:
    """Delete a schedule; its conversation stays, and a pending approval expires."""
    await service.delete(schedule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{schedule_id}/run",
    response_model=AgentScheduleDetailSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="runAgentScheduleNow",
)
async def run_schedule_now(
    schedule_id: int,
    service: AgentScheduleService = Depends(get_schedule_service),
) -> AgentScheduleDetailSchema:
    """Run the schedule once now, even while paused; the next regular run does not move."""
    return await service.run_now(schedule_id)
