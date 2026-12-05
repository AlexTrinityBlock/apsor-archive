"""HTTP adapters for root storage cleanup.

Root-only (``require_root`` on the router). Responses carry account identities
and counts only, never file names, paths, or content. Running a cleanup
requires the root password again and returns at once; the worker carries the
run out and the run row is its audit record.
"""

from fastapi import APIRouter, Depends, status

from app.dependency.auth import require_root
from app.module.knowledge.dependencies import get_storage_cleanup_admin_service
from app.module.knowledge.schema.storage_cleanup_schema import (
    StorageCleanupPreviewRequestSchema,
    StorageCleanupPreviewSchema,
    StorageCleanupRunListSchema,
    StorageCleanupRunRequestSchema,
    StorageCleanupRunSchema,
    StorageUsageSchema,
)
from app.module.knowledge.service.storage_cleanup_service import StorageCleanupAdminService

router = APIRouter(
    prefix="/admin/storage-cleanup",
    tags=["storage-cleanup"],
    dependencies=[Depends(require_root)],
)


@router.get("/usage", response_model=StorageUsageSchema, operation_id="getStorageUsage")
async def get_storage_usage(
    service: StorageCleanupAdminService = Depends(get_storage_cleanup_admin_service),
) -> StorageUsageSchema:
    """Per-account paper basket and old-version totals (counts and bytes only)."""
    return await service.usage()


@router.post(
    "/preview",
    response_model=StorageCleanupPreviewSchema,
    operation_id="previewStorageCleanup",
)
async def preview_storage_cleanup(
    payload: StorageCleanupPreviewRequestSchema,
    service: StorageCleanupAdminService = Depends(get_storage_cleanup_admin_service),
) -> StorageCleanupPreviewSchema:
    """What a cleanup with these options would remove, per account; removes nothing."""
    return await service.preview(payload)


@router.post(
    "/runs",
    response_model=StorageCleanupRunSchema,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="startStorageCleanup",
)
async def start_storage_cleanup(
    payload: StorageCleanupRunRequestSchema,
    service: StorageCleanupAdminService = Depends(get_storage_cleanup_admin_service),
) -> StorageCleanupRunSchema:
    """Queue a previewed cleanup; needs the root password and ``confirm: true``."""
    return await service.start(payload)


@router.get(
    "/runs",
    response_model=StorageCleanupRunListSchema,
    operation_id="listStorageCleanupRuns",
)
async def list_storage_cleanup_runs(
    service: StorageCleanupAdminService = Depends(get_storage_cleanup_admin_service),
) -> StorageCleanupRunListSchema:
    """The newest cleanup runs: the audit history."""
    return await service.list_runs()


@router.get(
    "/runs/{run_id}",
    response_model=StorageCleanupRunSchema,
    operation_id="getStorageCleanupRun",
)
async def get_storage_cleanup_run(
    run_id: int,
    service: StorageCleanupAdminService = Depends(get_storage_cleanup_admin_service),
) -> StorageCleanupRunSchema:
    """One run's progress and per-account result."""
    return await service.get_run(run_id)
