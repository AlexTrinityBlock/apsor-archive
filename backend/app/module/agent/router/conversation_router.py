"""HTTP adapters for agent conversations, entries, and turns."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Response, status
from fastapi.responses import JSONResponse, StreamingResponse

from app.dependency.auth import require_stateless_authenticated
from app.module.agent.dependencies import (
    get_agent_service,
    get_companion_persona_loader,
    get_current_user_profile,
    get_run_attach_service,
)
from app.module.agent.domain.agent_domain import AgentStreamEvent
from app.module.agent.domain.user_profile_domain import UserProfile
from app.module.agent.protocol.companion_protocol import CompanionPersonaLoaderProtocol
from app.module.agent.schema.agent_schema import (
    AgentActiveRunSchema,
    AgentApprovalSchema,
    AgentApprovalStatus,
    AgentConversationCreateSchema,
    AgentConversationDetailSchema,
    AgentConversationForkSchema,
    AgentConversationPatchSchema,
    AgentConversationSchema,
    AgentConversationStatus,
    AgentConversationViewSchema,
    AgentEntryPageSchema,
    AgentEntrySchema,
    AgentMessageCreateSchema,
    AgentRetrySchema,
    AgentRunSchema,
    AgentTurnResultSchema,
    AgentWebSourceSchema,
    approval_list_response,
)
from app.module.agent.service.agent_service import AgentService
from app.module.agent.service.run_attach_service import AgentRunAttachService
from app.shared.types.list_response import ListResponseSchema

router = APIRouter(
    prefix="/conversations",
    tags=["agent"],
    # Stateless: a request-scoped session would hold one connection for the
    # whole request (an SSE turn included) while the agent opens its own.
    dependencies=[Depends(require_stateless_authenticated)],
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
}

_TURN_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": ("A server-sent event stream. Send Accept: application/json for JSON."),
        "content": {
            "text/event-stream": {"schema": {"type": "string"}},
        },
    }
}


@router.post(
    "",
    response_model=AgentConversationSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createAgentConversation",
)
async def create_conversation(
    payload: AgentConversationCreateSchema,
    agent_service: AgentService = Depends(get_agent_service),
    user_profile: UserProfile = Depends(get_current_user_profile),
    companion_loader: CompanionPersonaLoaderProtocol = Depends(get_companion_persona_loader),
) -> AgentConversationSchema:
    """Create a transcript scope and its immutable system entry.

    The account's active companion persona (in ``locale``) is frozen with it.
    """
    return await agent_service.create_conversation(
        payload,
        user_profile=user_profile,
        companion=await companion_loader(payload.locale),
    )


@router.get(
    "",
    response_model=ListResponseSchema[AgentConversationSchema],
    operation_id="listAgentConversations",
)
async def list_conversations(
    status_filter: AgentConversationStatus | None = Query(
        default=None,
        alias="status",
    ),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    agent_service: AgentService = Depends(get_agent_service),
) -> ListResponseSchema[AgentConversationSchema]:
    """List active and archived conversations, newest activity first."""
    resources, total = await agent_service.list_conversations(
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    return ListResponseSchema[AgentConversationSchema](
        total_results=total,
        start_index=offset + 1,
        items_per_page=limit,
        resources=resources,
    )


@router.get(
    "/{conversation_id}",
    response_model=AgentConversationDetailSchema,
    operation_id="getAgentConversation",
)
async def get_conversation(
    conversation_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentConversationDetailSchema:
    """Return conversation metadata and the first entry page."""
    return await agent_service.get_conversation(conversation_id, limit=limit)


@router.get(
    "/{conversation_id}/view",
    response_model=AgentConversationViewSchema,
    operation_id="getAgentConversationView",
)
async def get_conversation_view(
    conversation_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentConversationViewSchema:
    """Open a conversation in one request: detail, active run, approvals, web sources.

    Each field equals its own endpoint's response; those endpoints stay for
    targeted refreshes and polling.
    """
    return await agent_service.conversation_view(conversation_id, limit=limit)


@router.get(
    "/{conversation_id}/entries",
    response_model=AgentEntryPageSchema,
    operation_id="listAgentEntries",
)
async def list_entries(
    conversation_id: int,
    after_id: int | None = Query(default=None, ge=1),
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentEntryPageSchema:
    """Read entries around one exclusive cursor, always in ascending id order."""
    return await agent_service.list_entries(
        conversation_id,
        after_id=after_id,
        before_id=before_id,
        limit=limit,
    )


@router.get(
    "/{conversation_id}/web-sources",
    response_model=list[AgentWebSourceSchema],
    operation_id="listAgentWebSources",
)
async def list_web_sources(
    conversation_id: int,
    agent_service: AgentService = Depends(get_agent_service),
) -> list[AgentWebSourceSchema]:
    """List the web pages this conversation cited or saw, by their short ids."""
    return await agent_service.list_web_sources(conversation_id)


@router.patch(
    "/{conversation_id}",
    response_model=AgentConversationSchema,
    operation_id="updateAgentConversation",
)
async def update_conversation(
    conversation_id: int,
    payload: AgentConversationPatchSchema,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentConversationSchema:
    """Rename or archive a conversation; transcript entries never change."""
    return await agent_service.update_conversation(conversation_id, payload)


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteAgentConversation",
)
async def delete_conversation(
    conversation_id: int,
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    """Soft-delete a conversation; entries remain for audit."""
    await agent_service.delete_conversation(conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{conversation_id}/fork",
    response_model=AgentConversationSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="forkAgentConversation",
)
async def fork_conversation(
    conversation_id: int,
    payload: AgentConversationForkSchema | None = None,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentConversationSchema:
    """Copy the immutable transcript through an inclusive entry cutoff."""
    return await agent_service.fork_conversation(
        conversation_id,
        payload or AgentConversationForkSchema(),
    )


_COMPACT_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": (
            "The new compaction boundary as JSON, or, with Accept: "
            "text/event-stream, the compaction run as a server-sent event stream."
        ),
        "content": {
            "text/event-stream": {"schema": {"type": "string"}},
        },
    }
}


@router.post(
    "/{conversation_id}/compact",
    response_model=AgentEntrySchema,
    responses=_COMPACT_RESPONSES,
    operation_id="compactAgentConversation",
)
async def compact_conversation(
    conversation_id: int,
    accept: Annotated[str | None, Header(alias="Accept")] = None,
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    """Ask the agent to compact its context now.

    The agent writes its own handoff note in a compaction run of its own
    (without a model or anything to summarize, the boundary is built by code).
    Browsers send ``Accept: text/event-stream`` and receive the run as a
    stream, like a message turn; other clients receive the new boundary.
    """
    start = await agent_service.begin_compaction(conversation_id)
    if accept is not None and "text/event-stream" in accept:
        return StreamingResponse(
            _sse(agent_service.stream_compaction(start)),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    entry = await agent_service.finish_compaction(start)
    return JSONResponse(content=entry.model_dump(mode="json"))


@router.post(
    "/{conversation_id}/clear",
    response_model=AgentEntrySchema,
    operation_id="clearAgentConversation",
)
async def clear_conversation(
    conversation_id: int,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentEntrySchema:
    """Append a reset boundary without deleting the transcript."""
    return await agent_service.clear_conversation(conversation_id)


@router.get(
    "/{conversation_id}/approvals",
    response_model=ListResponseSchema[AgentApprovalSchema],
    operation_id="listAgentApprovals",
)
async def list_approvals(
    conversation_id: int,
    status_filter: AgentApprovalStatus | None = Query(
        default="pending",
        alias="status",
    ),
    agent_service: AgentService = Depends(get_agent_service),
) -> ListResponseSchema[AgentApprovalSchema]:
    """Return durable approvals for one conversation, oldest first."""
    resources = await agent_service.list_approvals(
        conversation_id,
        status=status_filter,
    )
    return approval_list_response(resources)


@router.post(
    "/{conversation_id}/messages",
    response_model=AgentTurnResultSchema,
    responses=_TURN_RESPONSES,
    operation_id="sendAgentMessage",
)
async def send_message(
    conversation_id: int,
    payload: AgentMessageCreateSchema,
    accept: Annotated[str | None, Header(alias="Accept")] = None,
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    """Persist the user entry and run the model/tool loop.

    Browsers receive ``text/event-stream``. Tests and non-streaming clients can
    send ``Accept: application/json`` to receive the completed turn.
    """
    turn = await agent_service.begin_message(conversation_id, payload)
    if _wants_json(accept):
        result = await agent_service.collect_turn(turn)
        return JSONResponse(content=result.model_dump(mode="json"))
    return StreamingResponse(
        _sse(agent_service.stream_turn(turn)),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post(
    "/{conversation_id}/retry",
    response_model=AgentTurnResultSchema,
    responses=_TURN_RESPONSES,
    operation_id="retryAgentRun",
)
async def retry_run(
    conversation_id: int,
    payload: AgentRetrySchema,
    accept: Annotated[str | None, Header(alias="Accept")] = None,
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    """Retry the latest failed or cancelled run without duplicating the user entry."""
    turn = await agent_service.begin_retry(conversation_id, payload)
    if _wants_json(accept):
        result = await agent_service.collect_turn(turn)
        return JSONResponse(content=result.model_dump(mode="json"))
    return StreamingResponse(
        _sse(agent_service.stream_turn(turn)),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.get(
    "/{conversation_id}/active-run",
    response_model=AgentActiveRunSchema,
    operation_id="getAgentActiveRun",
)
async def get_active_run(
    conversation_id: int,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentActiveRunSchema:
    """Return the conversation's running or waiting run, request-bound or headless."""
    return await agent_service.active_run(conversation_id)


_ATTACH_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": (
            "A server-sent event stream: one `snapshot` event (AgentRunSnapshotSchema), "
            "then the run's live events, keepalive comments, and a final `run_end`; or "
            "`live_unavailable` when no live view exists (poll the entries instead)."
        ),
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


@router.get(
    "/{conversation_id}/runs/{run_id}/events",
    response_class=StreamingResponse,
    responses=_ATTACH_RESPONSES,
    operation_id="attachAgentRun",
)
async def attach_run(
    conversation_id: int,
    run_id: int,
    attach: AgentRunAttachService = Depends(get_run_attach_service),
) -> StreamingResponse:
    """Watch a run the browser did not start (a wake-up run in the worker).

    The stream starts with a snapshot of the run and its entries, then
    forwards the live events, and ends at a terminal state. Reconnecting gives
    a fresh snapshot.
    """
    await attach.check(conversation_id, run_id)
    return StreamingResponse(
        _sse(attach.stream(conversation_id, run_id)),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post(
    "/{conversation_id}/runs/{run_id}/cancel",
    response_model=AgentRunSchema,
    operation_id="cancelAgentRun",
)
async def cancel_run(
    conversation_id: int,
    run_id: int,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentRunSchema:
    """Stop a run: headless runs stop within about a second; idempotent."""
    return await agent_service.cancel_run(conversation_id, run_id)


@router.post(
    "/{conversation_id}/seen",
    response_model=AgentConversationSchema,
    operation_id="markAgentConversationSeen",
)
async def mark_seen(
    conversation_id: int,
    agent_service: AgentService = Depends(get_agent_service),
) -> AgentConversationSchema:
    """Record that the person has seen the conversation (clears ``unread``)."""
    return await agent_service.mark_seen(conversation_id)


def _wants_json(accept: str | None) -> bool:
    if not accept:
        return False
    return "application/json" in accept and "text/event-stream" not in accept


SSE_HEARTBEAT_SECONDS = 15.0
SSE_HEARTBEAT_FRAME = ": keepalive\n\n"

_EVENT = "event"
_DONE = "done"
_FAILED = "failed"


def _frame(event: AgentStreamEvent) -> str:
    payload = json.dumps(
        event.data,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"event: {event.event}\ndata: {payload}\n\n"


async def _sse(
    events: AsyncIterator[AgentStreamEvent],
    *,
    heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    """Frame agent events as SSE and keep a quiet stream alive.

    A provider can think, or a tool can run, for minutes without an event.
    Proxies and tunnels close an idle response, so an SSE comment frame is
    written after ``heartbeat_seconds`` of silence; clients ignore comments.
    The event source runs in one pump task for its whole life, so waiting with
    a timeout never cancels it mid-step, and a client disconnect cancels the
    pump exactly as it used to cancel the inline loop.
    """
    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()

    async def pump() -> None:
        try:
            async for event in events:
                await queue.put((_EVENT, event))
        except Exception as exc:  # re-raised in the response task below
            await queue.put((_FAILED, exc))
            return
        await queue.put((_DONE, None))

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                kind, item = await asyncio.wait_for(queue.get(), heartbeat_seconds)
            except TimeoutError:
                yield SSE_HEARTBEAT_FRAME
                continue
            if kind == _EVENT and isinstance(item, AgentStreamEvent):
                yield _frame(item)
            elif kind == _FAILED and isinstance(item, Exception):
                raise item
            else:
                return
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task
