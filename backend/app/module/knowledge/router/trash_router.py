"""HTTP adapters for the paper basket (deleted files and folders).

Every route is the signed-in person's own basket. Restoring is shared with the
agent's ``trash`` tool; deleting forever and emptying the basket exist only
here, for the person, never as an agent tool.
"""

from fastapi import APIRouter, Depends, Query, status

from app.module.knowledge.dependencies import (
    get_storage_cleanup_notice_service,
    get_trash_purge_service,
    get_trash_service,
)
from app.module.knowledge.domain.trash_domain import (
    TRASH_PAGE_MAX,
    TRASH_PAGE_SIZE,
    TRASH_TABLE_CURSOR_MAX_CHARS,
)
from app.module.knowledge.schema.storage_cleanup_schema import StorageCleanupNoticeListSchema
from app.module.knowledge.schema.trash_schema import (
    TrashBatchPurgeResultSchema,
    TrashBatchRestoreResultSchema,
    TrashBatchSchema,
    TrashEmptySchema,
    TrashEntryDetailSchema,
    TrashListSchema,
    TrashOrder,
    TrashPurgeResultSchema,
    TrashRestoreResultSchema,
    TrashSearchSchema,
    TrashSort,
    TrashTotalsSchema,
    TrashView,
)
from app.module.knowledge.service.storage_cleanup_service import StorageCleanupNoticeService
from app.module.knowledge.service.trash_service import TrashPurgeService, TrashService

router = APIRouter(prefix="/trash", tags=["trash"])


@router.get("", response_model=TrashListSchema, operation_id="listTrash")
async def list_trash(
    view: TrashView = Query(default="location"),
    location: str = Query(default="/", max_length=1024),
    cursor: int | None = Query(
        default=None,
        ge=1,
        description="The location and recent views' next page (their next_cursor).",
    ),
    limit: int = Query(default=TRASH_PAGE_SIZE, ge=1, le=TRASH_PAGE_MAX),
    sort: TrashSort = Query(default="deleted_at", description="The table view's sort."),
    order: TrashOrder = Query(default="desc", description="The table view's order."),
    table_cursor: str | None = Query(
        default=None,
        min_length=1,
        max_length=TRASH_TABLE_CURSOR_MAX_CHARS,
        description=(
            "The table view's next page: its next_table_cursor, with the same sort and order."
        ),
    ),
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashListSchema:
    """One page of the basket: by original location, newest first, or the sorted table."""
    return await trash_service.list_entries(
        view=view,
        location=location,
        cursor=cursor,
        limit=limit,
        sort=sort,
        order=order,
        table_cursor=table_cursor,
    )


@router.get("/totals", response_model=TrashTotalsSchema, operation_id="getTrashTotals")
async def get_trash_totals(
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashTotalsSchema:
    """Whole-basket counts, read again when the empty confirmation opens."""
    return await trash_service.totals()


@router.get("/search", response_model=TrashSearchSchema, operation_id="searchTrash")
async def search_trash(
    q: str = Query(min_length=1, max_length=120),
    path: str = Query(default="/", max_length=1024),
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashSearchSchema:
    """Case-insensitive name matches, including files and folders inside deleted folders."""
    return await trash_service.search(q, path)


@router.get(
    "/entries/{entry_id}",
    response_model=TrashEntryDetailSchema,
    operation_id="getTrashEntry",
)
async def get_trash_entry(
    entry_id: int,
    path: str = Query(default="/", max_length=1024),
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashEntryDetailSchema:
    """One entry; a deleted folder at one level (``path`` relative to the folder)."""
    return await trash_service.entry_detail(entry_id, path)


@router.post(
    "/entries/{entry_id}/restore",
    response_model=TrashRestoreResultSchema,
    operation_id="restoreTrashEntry",
)
async def restore_trash_entry(
    entry_id: int,
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashRestoreResultSchema:
    """Restore a whole entry; a taken path comes back as ``name (restored)``."""
    return await trash_service.restore_entry(entry_id)


@router.post(
    "/entries/restore",
    response_model=TrashBatchRestoreResultSchema,
    operation_id="restoreTrashEntries",
)
async def restore_trash_entries(
    payload: TrashBatchSchema,
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashBatchRestoreResultSchema:
    """Restore up to 200 entries; each is reported, one failure does not stop the rest."""
    return await trash_service.restore_entries(payload.entry_ids)


@router.post(
    "/entries/delete-forever",
    response_model=TrashBatchPurgeResultSchema,
    operation_id="deleteTrashEntriesForever",
)
async def delete_trash_entries_forever(
    payload: TrashBatchSchema,
    purge_service: TrashPurgeService = Depends(get_trash_purge_service),
) -> TrashBatchPurgeResultSchema:
    """Erase up to 200 entries forever; each is reported, one failure does not stop the rest."""
    return await purge_service.purge_entries(payload.entry_ids)


@router.post(
    "/files/{file_id}/restore",
    response_model=TrashRestoreResultSchema,
    operation_id="restoreTrashFile",
)
async def restore_trash_file(
    file_id: int,
    trash_service: TrashService = Depends(get_trash_service),
) -> TrashRestoreResultSchema:
    """Restore one deleted file, also a single file out of a deleted folder."""
    return await trash_service.restore_file(file_id)


@router.delete(
    "/entries/{entry_id}",
    response_model=TrashPurgeResultSchema,
    status_code=status.HTTP_200_OK,
    operation_id="deleteTrashEntryForever",
)
async def delete_trash_entry_forever(
    entry_id: int,
    purge_service: TrashPurgeService = Depends(get_trash_purge_service),
) -> TrashPurgeResultSchema:
    """Erase one entry: every version of its files, their index, and the stored bytes."""
    return await purge_service.purge_entry(entry_id)


@router.get(
    "/cleanup-notices",
    response_model=StorageCleanupNoticeListSchema,
    operation_id="listStorageCleanupNotices",
)
async def list_storage_cleanup_notices(
    service: StorageCleanupNoticeService = Depends(get_storage_cleanup_notice_service),
) -> StorageCleanupNoticeListSchema:
    """What an administrator's storage cleanup removed from this account."""
    return await service.list_notices()


@router.post(
    "/cleanup-notices/{notice_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="dismissStorageCleanupNotice",
)
async def dismiss_storage_cleanup_notice(
    notice_id: int,
    service: StorageCleanupNoticeService = Depends(get_storage_cleanup_notice_service),
) -> None:
    """Hide one cleanup notice for this account."""
    await service.dismiss(notice_id)


@router.post(
    "/empty",
    response_model=TrashPurgeResultSchema,
    status_code=status.HTTP_200_OK,
    operation_id="emptyTrash",
)
async def empty_trash(
    payload: TrashEmptySchema,
    purge_service: TrashPurgeService = Depends(get_trash_purge_service),
) -> TrashPurgeResultSchema:
    """Erase every entry deleted up to ``deleted_through``; later arrivals are kept."""
    return await purge_service.empty(payload.deleted_through, payload.expected_entries)
