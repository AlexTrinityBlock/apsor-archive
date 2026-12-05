"""HTTP adapters for the signed-in account's Librarian access switches.

Personal settings: every account reads and writes only its own row (owner-only
RLS); root has no cross-account view, and an impersonated session sees the
target's switches.
"""

from fastapi import APIRouter, Depends

from app.dependency.auth import require_authenticated
from app.module.agent.dependencies import get_librarian_access_service
from app.module.agent.schema.librarian_access_schema import LibrarianAccessSchema
from app.module.agent.service.librarian_access_service import LibrarianAccessService

router = APIRouter(
    prefix="/librarian-access",
    tags=["agent"],
    dependencies=[Depends(require_authenticated)],
)


@router.get(
    "",
    response_model=LibrarianAccessSchema,
    operation_id="getLibrarianAccess",
)
async def get_librarian_access(
    service: LibrarianAccessService = Depends(get_librarian_access_service),
) -> LibrarianAccessSchema:
    """Return which library changes wait for the person's approval."""
    return await service.get()


@router.put(
    "",
    response_model=LibrarianAccessSchema,
    operation_id="updateLibrarianAccess",
)
async def update_librarian_access(
    payload: LibrarianAccessSchema,
    service: LibrarianAccessService = Depends(get_librarian_access_service),
) -> LibrarianAccessSchema:
    """Replace the three switches; the next file change follows them."""
    return await service.update(payload)
