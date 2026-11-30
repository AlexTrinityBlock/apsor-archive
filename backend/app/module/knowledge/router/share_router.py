"""HTTP adapters for read-only shares and the shared-with-me browser."""

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import StreamingResponse

from app.module.knowledge.dependencies import (
    get_file_share_service,
    get_shared_with_me_service,
)
from app.module.knowledge.router.file_router import content_disposition, stream_response
from app.module.knowledge.schema.share_schema import (
    ShareCreateSchema,
    SharedCopyResultSchema,
    SharedCopySchema,
    SharedItemListSchema,
    SharedListingSchema,
    ShareListSchema,
    ShareSchema,
)
from app.module.knowledge.service.file_share_service import (
    FileShareService,
    SharedWithMeService,
    zip_file_name,
)
from app.module.knowledge.service.zip_stream import stream_zip

router = APIRouter(tags=["shares"])

_ZIP_RESPONSE: dict[int | str, dict[str, object]] = {
    200: {
        "description": "A streamed ZIP archive of the folder.",
        "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
    }
}


@router.get("/shares", response_model=ShareListSchema, operation_id="listItemShares")
async def list_item_shares(
    file_id: int | None = Query(default=None, ge=1),
    folder_path: str | None = Query(default=None, max_length=1024),
    service: FileShareService = Depends(get_file_share_service),
) -> ShareListSchema:
    """List the accounts one of the caller's files or folders is shared with."""
    return await service.list_shares(file_id=file_id, folder_path=folder_path)


@router.post(
    "/shares",
    response_model=ShareSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createShare",
)
async def create_share(
    payload: ShareCreateSchema,
    service: FileShareService = Depends(get_file_share_service),
) -> ShareSchema:
    """Share one current file or folder read-only; repeating a grant returns it."""
    return await service.create_share(
        file_id=payload.file_id,
        folder_path=payload.folder_path,
        recipient_user_id=payload.recipient_user_id,
    )


@router.delete(
    "/shares/{share_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteShare",
)
async def delete_share(
    share_id: int,
    service: FileShareService = Depends(get_file_share_service),
) -> Response:
    """Revoke a share; the recipient loses access immediately."""
    await service.delete_share(share_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/shared-with-me",
    response_model=SharedItemListSchema,
    operation_id="listSharedWithMe",
)
async def list_shared_with_me(
    service: SharedWithMeService = Depends(get_shared_with_me_service),
) -> SharedItemListSchema:
    """Everything other accounts currently share with the caller."""
    return await service.list_shared_with_me()


@router.get(
    "/shared-with-me/{share_id}/paths",
    response_model=SharedListingSchema,
    operation_id="readSharedPath",
)
async def read_shared_path(
    share_id: int,
    path: str = Query(default="/", min_length=1, max_length=1024),
    service: SharedWithMeService = Depends(get_shared_with_me_service),
) -> SharedListingSchema:
    """List one directory inside a share; ``path`` is relative to the shared root."""
    return await service.browse(share_id, path=path)


@router.get(
    "/shared-with-me/{share_id}/files/{file_id}/download",
    operation_id="downloadSharedFile",
)
async def download_shared_file(
    share_id: int,
    file_id: int,
    service: SharedWithMeService = Depends(get_shared_with_me_service),
) -> Response:
    """Download the original bytes of one shared file."""
    stream, file_name, mime_type = await service.download_file(share_id, file_id)
    return stream_response(
        stream,
        media_type=mime_type,
        headers={
            "Content-Disposition": content_disposition("attachment", file_name),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/shared-with-me/{share_id}/download",
    operation_id="downloadSharedFolder",
    responses=_ZIP_RESPONSE,
)
async def download_shared_folder(
    share_id: int,
    path: str = Query(default="/", min_length=1, max_length=1024),
    service: SharedWithMeService = Depends(get_shared_with_me_service),
) -> StreamingResponse:
    """Stream a folder inside a share as a ZIP archive."""
    name, entries = await service.download_folder(share_id, path=path)
    return StreamingResponse(
        stream_zip(entries),
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition("attachment", zip_file_name(name)),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post(
    "/shared-with-me/{share_id}/copy",
    response_model=SharedCopyResultSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="copySharedItem",
)
async def copy_shared_item(
    share_id: int,
    payload: SharedCopySchema,
    service: SharedWithMeService = Depends(get_shared_with_me_service),
) -> SharedCopyResultSchema:
    """Copy a shared file or folder into the caller's own archive as ingest jobs."""
    return await service.copy_to_archive(
        share_id,
        file_id=payload.file_id,
        path=payload.path,
        target_path=payload.target_path,
    )
