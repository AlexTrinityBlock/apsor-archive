"""URL downloads: one download's state, its live progress (SSE), and cancel.

Mounted outside the knowledge aggregate behind the stateless guard (like
ingestion progress): the event stream must not hold the request session open,
so every read and write here opens its own short owner transaction.
"""

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.module.knowledge.dependencies import (
    get_url_download_progress_service,
    get_url_download_service,
)
from app.module.knowledge.router.ingest_progress_router import SSE_HEADERS
from app.module.knowledge.schema.url_download_schema import (
    UrlDownloadListSchema,
    UrlDownloadSchema,
)
from app.module.knowledge.service.url_download_service import (
    UrlDownloadProgressService,
    UrlDownloadService,
)

router = APIRouter(prefix="/url-downloads", tags=["url-downloads"])

_STREAM_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": (
            "Server-sent download progress: one `snapshot`, then `progress` frames "
            "(each a whole UrlDownloadSchema) and `: keepalive` comments, ending "
            "after a terminal status (ready, failed, canceled)."
        ),
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    },
}


@router.get("", response_model=UrlDownloadListSchema, operation_id="listUrlDownloads")
async def list_url_downloads(
    conversation_id: int | None = Query(default=None, ge=1),
    service: UrlDownloadService = Depends(get_url_download_service),
) -> UrlDownloadListSchema:
    """The account's downloads, newest first, optionally of one conversation."""
    return await service.list(conversation_id=conversation_id)


@router.get(
    "/{download_id}",
    response_model=UrlDownloadSchema,
    operation_id="getUrlDownload",
)
async def get_url_download(
    download_id: int,
    service: UrlDownloadService = Depends(get_url_download_service),
) -> UrlDownloadSchema:
    return await service.get(download_id)


@router.get(
    "/{download_id}/events",
    responses=_STREAM_RESPONSES,
    operation_id="streamUrlDownloadEvents",
)
async def stream_url_download_events(
    download_id: int,
    service: UrlDownloadProgressService = Depends(get_url_download_progress_service),
) -> StreamingResponse:
    """Stream one download until it is ready, failed, or canceled.

    A missing or another account's download is a 404 before the stream starts.
    """
    initial = await service.snapshot(download_id)
    return StreamingResponse(
        service.stream(download_id, initial=initial),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post(
    "/{download_id}/cancel",
    response_model=UrlDownloadSchema,
    operation_id="cancelUrlDownload",
)
async def cancel_url_download(
    download_id: int,
    service: UrlDownloadService = Depends(get_url_download_service),
) -> UrlDownloadSchema:
    """Cancel a queued or running download; a finished one is returned unchanged."""
    return await service.cancel(download_id)


__all__ = ["router"]
