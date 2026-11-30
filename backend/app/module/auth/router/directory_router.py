"""HTTP adapter for the account directory used to pick share recipients."""

from fastapi import APIRouter, Depends, Query

from app.module.auth.directory_dependencies import get_user_directory_service
from app.module.auth.schema.directory_schema import DirectorySearchSchema
from app.module.auth.service.directory_service import (
    MAX_PAGE_SIZE,
    MAX_QUERY_LENGTH,
    UserDirectoryService,
)

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/search",
    response_model=DirectorySearchSchema,
    operation_id="searchUsers",
)
async def search_users(
    q: str = Query(max_length=MAX_QUERY_LENGTH),
    limit: int = Query(default=10, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0, le=10_000),
    service: UserDirectoryService = Depends(get_user_directory_service),
) -> DirectorySearchSchema:
    """Find active accounts other than the caller by username or display name.

    Returns only the id, username, and display name. A query needs at least
    two characters; shorter queries are ``422 invalid_directory_query``.
    """
    return await service.search(q, limit=limit, offset=offset)
