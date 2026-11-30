"""HTTP adapters for folder creation, rename, move, and copy."""

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse

from app.module.knowledge.dependencies import get_file_service
from app.module.knowledge.router.file_router import content_disposition
from app.module.knowledge.schema.file_schema import (
    DirectorySchema,
    FolderCopySchema,
    FolderCreateSchema,
    FolderMoveSchema,
    FolderMutationSchema,
    FolderRenameSchema,
)
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.file_share_service import zip_file_name
from app.module.knowledge.service.zip_stream import stream_zip

router = APIRouter(prefix="/folders", tags=["folders"])


@router.post(
    "",
    response_model=DirectorySchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createFolder",
)
async def create_folder(
    payload: FolderCreateSchema,
    file_service: FileService = Depends(get_file_service),
) -> DirectorySchema:
    """Create a folder and its missing ancestors; return 201 on every success.

    Returning the existing folder with the same 201 keeps the API idempotent
    for clients without a second status branch.
    """
    return await file_service.create_folder(payload.path)


@router.post(
    "/rename",
    response_model=FolderMutationSchema,
    status_code=status.HTTP_200_OK,
    operation_id="renameFolder",
)
async def rename_folder(
    payload: FolderRenameSchema,
    file_service: FileService = Depends(get_file_service),
) -> FolderMutationSchema:
    """Rename one folder in place; the parent folder never changes."""
    return await file_service.rename_folder(payload.path, new_name=payload.new_name)


@router.post(
    "/move",
    response_model=FolderMutationSchema,
    status_code=status.HTTP_200_OK,
    operation_id="moveFolder",
)
async def move_folder(
    payload: FolderMoveSchema,
    file_service: FileService = Depends(get_file_service),
) -> FolderMutationSchema:
    """Move one folder subtree to a complete destination path."""
    return await file_service.move_folder(payload.path, target_path=payload.target_path)


@router.post(
    "/copy",
    response_model=FolderMutationSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="copyFolder",
)
async def copy_folder(
    payload: FolderCopySchema,
    file_service: FileService = Depends(get_file_service),
) -> FolderMutationSchema:
    """Copy one folder subtree, cloning its chunks without re-embedding."""
    return await file_service.copy_folder(payload.path, target_path=payload.target_path)


@router.get(
    "/download",
    operation_id="downloadFolder",
    responses={
        200: {
            "description": "A streamed ZIP archive of the folder.",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def download_folder(
    path: str = Query(min_length=1, max_length=1024),
    file_service: FileService = Depends(get_file_service),
) -> StreamingResponse:
    """Stream one folder subtree, with its stored originals, as a ZIP archive.

    The member list is resolved and bounded before streaming starts; the stream
    itself only reads stored bytes and never holds the request session.
    """
    name, entries = await file_service.folder_download(path)
    return StreamingResponse(
        stream_zip(entries),
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition("attachment", zip_file_name(name)),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
