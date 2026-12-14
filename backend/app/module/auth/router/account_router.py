"""HTTP adapters for root-only account management."""

from fastapi import APIRouter, Depends, Response, status

from app.dependency.auth import require_root
from app.infrastructure.config.settings import Settings
from app.module.auth.account_deletion_dependencies import get_account_deletion_service
from app.module.auth.dependencies import (
    get_account_service,
    get_auth_service,
    get_auth_settings,
)
from app.module.auth.router.session_cookie import set_session_cookie
from app.module.auth.schema.account_schema import (
    AccountCreateSchema,
    AccountDeleteSchema,
    AccountListSchema,
    AccountQuotaResetSchema,
    AccountQuotaTopUpSchema,
    AccountQuotaUpdateSchema,
    AccountSchema,
    AccountTemporaryPasswordSchema,
)
from app.module.auth.schema.auth_schema import AuthResponseSchema, UserSchema
from app.module.auth.service.account_deletion_service import AccountDeletionService
from app.module.auth.service.account_service import AccountService
from app.module.auth.service.auth_service import AuthService

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.get("", response_model=AccountListSchema, operation_id="listAccounts")
async def list_accounts(
    _root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountListSchema:
    """List every account; the root row is always first."""
    return await service.list_accounts()


@router.post(
    "",
    response_model=AccountTemporaryPasswordSchema,
    status_code=status.HTTP_201_CREATED,
    operation_id="createAccount",
)
async def create_account(
    payload: AccountCreateSchema,
    response: Response,
    root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountTemporaryPasswordSchema:
    """Create a normal user and return its one-time temporary password."""
    response.headers["Cache-Control"] = "no-store"
    return await service.create_account(actor_user_id=root.user_id, payload=payload)


@router.post(
    "/{user_id}/impersonate",
    response_model=AuthResponseSchema,
    operation_id="impersonateAccount",
)
async def impersonate_account(
    user_id: int,
    response: Response,
    root: UserSchema = Depends(require_root),
    settings: Settings = Depends(get_auth_settings),
    service: AuthService = Depends(get_auth_service),
) -> AuthResponseSchema:
    """Replace the root cookie with a session acting as one normal account."""
    response.headers["Cache-Control"] = "no-store"
    user, token, impersonation = await service.impersonate(
        actor_user_id=root.user_id,
        target_user_id=user_id,
    )
    set_session_cookie(response, token, settings)
    return AuthResponseSchema(user=user, impersonation=impersonation)


@router.post(
    "/{user_id}/disable",
    response_model=AccountSchema,
    operation_id="disableAccount",
)
async def disable_account(
    user_id: int,
    root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountSchema:
    """Disable an account and revoke every session it owns."""
    return await service.disable_account(actor_user_id=root.user_id, user_id=user_id)


@router.post(
    "/{user_id}/enable",
    response_model=AccountSchema,
    operation_id="enableAccount",
)
async def enable_account(
    user_id: int,
    _root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountSchema:
    """Enable a disabled account without issuing a session."""
    return await service.enable_account(user_id=user_id)


@router.post(
    "/{user_id}/delete",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    operation_id="deleteAccount",
)
async def delete_account(
    user_id: int,
    payload: AccountDeleteSchema,
    service: AccountDeletionService = Depends(get_account_deletion_service),
) -> Response:
    """Delete a disabled account and its whole archive for good.

    Requires the account's username and root's password again. The account,
    its files, memories, conversations, companions, and shares are removed;
    the username becomes free.
    """
    await service.delete_account(
        user_id=user_id, username=payload.username, password=payload.password
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{user_id}/reset-password",
    response_model=AccountTemporaryPasswordSchema,
    operation_id="resetAccountPassword",
)
async def reset_account_password(
    user_id: int,
    response: Response,
    root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountTemporaryPasswordSchema:
    """Replace another user's password with a one-time temporary password."""
    response.headers["Cache-Control"] = "no-store"
    return await service.reset_account_password(actor_user_id=root.user_id, user_id=user_id)


@router.put(
    "/{user_id}/quotas/{category}",
    response_model=AccountSchema,
    operation_id="updateAccountQuota",
)
async def update_account_quota(
    user_id: int,
    category: str,
    payload: AccountQuotaUpdateSchema,
    _root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountSchema:
    """Set one category's enabled switch and finite grant."""
    return await service.update_quota(user_id=user_id, category=category, payload=payload)


@router.post(
    "/{user_id}/quotas/{category}/top-up",
    response_model=AccountSchema,
    operation_id="topUpAccountQuota",
)
async def top_up_account_quota(
    user_id: int,
    category: str,
    payload: AccountQuotaTopUpSchema,
    _root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountSchema:
    """Increase one category's finite grant atomically."""
    return await service.top_up_quota(
        user_id=user_id,
        category=category,
        amount=payload.amount,
    )


@router.post(
    "/{user_id}/quotas/{category}/reset",
    response_model=AccountSchema,
    operation_id="resetAccountQuota",
)
async def reset_account_quota(
    user_id: int,
    category: str,
    payload: AccountQuotaResetSchema,
    _root: UserSchema = Depends(require_root),
    service: AccountService = Depends(get_account_service),
) -> AccountSchema:
    """Start a new cycle while preserving the prior cumulative usage."""
    return await service.reset_quota(
        user_id=user_id,
        category=category,
        granted=payload.granted,
    )
