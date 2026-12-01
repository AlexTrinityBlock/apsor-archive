"""HTTP adapters for the file index profile and per-account index rebuilds.

Every account reads the profile and manages its own archive's rebuild; only
root changes the profile or queues rebuilds for every account. Responses
carry counts and statuses, never file names or chunk text.
"""

from fastapi import APIRouter, Depends, Query, status

from app.dependency.auth import require_authenticated, require_root
from app.module.knowledge.dependencies import (
    get_file_index_admin_service,
    get_file_index_rebuild_service,
    get_file_index_settings_service,
)
from app.module.knowledge.schema.file_index_schema import (
    FileIndexAccountStatusSchema,
    FileIndexEstimateSchema,
    FileIndexRebuildAllResultSchema,
    FileIndexRebuildJobSchema,
    FileIndexRebuildRequestSchema,
    FileIndexScope,
    FileIndexSettingsReadSchema,
    FileIndexSettingsUpdateSchema,
    FileIndexStatusSchema,
)
from app.module.knowledge.service.file_index_service import (
    FileIndexAdminService,
    FileIndexRebuildService,
    FileIndexSettingsService,
)

router = APIRouter(tags=["file-index"], dependencies=[Depends(require_authenticated)])


@router.get(
    "/settings/file-index",
    response_model=FileIndexSettingsReadSchema,
    operation_id="getFileIndexSettings",
)
async def get_file_index_settings(
    service: FileIndexSettingsService = Depends(get_file_index_settings_service),
) -> FileIndexSettingsReadSchema:
    """Return the file chunking profile, its presets, and the editing limits."""
    return await service.get_settings()


@router.put(
    "/settings/file-index",
    response_model=FileIndexSettingsReadSchema,
    operation_id="updateFileIndexSettings",
    dependencies=[Depends(require_root)],
)
async def update_file_index_settings(
    payload: FileIndexSettingsUpdateSchema,
    service: FileIndexSettingsService = Depends(get_file_index_settings_service),
) -> FileIndexSettingsReadSchema:
    """Replace the profile; existing files keep their chunks until rebuilt."""
    return await service.update_settings(payload)


@router.post(
    "/settings/file-index/reset",
    response_model=FileIndexSettingsReadSchema,
    operation_id="resetFileIndexSettings",
    dependencies=[Depends(require_root)],
)
async def reset_file_index_settings(
    service: FileIndexSettingsService = Depends(get_file_index_settings_service),
) -> FileIndexSettingsReadSchema:
    """Restore the recommended (precise) preset."""
    return await service.reset_settings()


@router.get(
    "/settings/file-index/accounts",
    response_model=list[FileIndexAccountStatusSchema],
    operation_id="listFileIndexAccountStatus",
    dependencies=[Depends(require_root)],
)
async def list_file_index_account_status(
    service: FileIndexAdminService = Depends(get_file_index_admin_service),
) -> list[FileIndexAccountStatusSchema]:
    """Per-account file counts and rebuild status (counts only)."""
    return await service.account_statuses()


@router.post(
    "/settings/file-index/rebuild-all",
    response_model=FileIndexRebuildAllResultSchema,
    operation_id="startFileIndexRebuildAll",
    dependencies=[Depends(require_root)],
)
async def start_file_index_rebuild_all(
    service: FileIndexAdminService = Depends(get_file_index_admin_service),
) -> FileIndexRebuildAllResultSchema:
    """Queue an out-of-date rebuild for every account that needs one."""
    return await service.rebuild_all()


@router.get(
    "/file-index/status",
    response_model=FileIndexStatusSchema,
    operation_id="getFileIndexStatus",
)
async def get_file_index_status(
    service: FileIndexRebuildService = Depends(get_file_index_rebuild_service),
) -> FileIndexStatusSchema:
    """Return this archive's index status and its active or last rebuild."""
    return await service.status()


@router.get(
    "/file-index/rebuild/estimate",
    response_model=FileIndexEstimateSchema,
    operation_id="estimateFileIndexRebuild",
)
async def estimate_file_index_rebuild(
    scope: FileIndexScope = Query(default="outdated"),
    service: FileIndexRebuildService = Depends(get_file_index_rebuild_service),
) -> FileIndexEstimateSchema:
    """Estimate how much work a rebuild of this archive would be."""
    return await service.estimate(scope)


@router.post(
    "/file-index/rebuild",
    response_model=FileIndexRebuildJobSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="startFileIndexRebuild",
)
async def start_file_index_rebuild(
    payload: FileIndexRebuildRequestSchema,
    service: FileIndexRebuildService = Depends(get_file_index_rebuild_service),
) -> FileIndexRebuildJobSchema:
    """Queue a rebuild of this archive's file index; the worker runs it."""
    return await service.start(payload.scope)


@router.post(
    "/file-index/rebuild/{job_id}/cancel",
    response_model=FileIndexRebuildJobSchema,
    operation_id="cancelFileIndexRebuild",
)
async def cancel_file_index_rebuild(
    job_id: int,
    service: FileIndexRebuildService = Depends(get_file_index_rebuild_service),
) -> FileIndexRebuildJobSchema:
    """Stop a rebuild; files already rebuilt keep their new index."""
    return await service.cancel(job_id)


@router.post(
    "/file-index/rebuild/{job_id}/resume",
    response_model=FileIndexRebuildJobSchema,
    operation_id="resumeFileIndexRebuild",
)
async def resume_file_index_rebuild(
    job_id: int,
    service: FileIndexRebuildService = Depends(get_file_index_rebuild_service),
) -> FileIndexRebuildJobSchema:
    """Continue a paused rebuild."""
    return await service.resume(job_id)


__all__ = ["router"]
