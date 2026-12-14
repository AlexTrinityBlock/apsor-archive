"""Delete a disabled account and its whole archive for good.

Only root may do it, only for a normal account that is already disabled, and
only after typing the account's username and root's own password again. The
account's rows go in one transaction in the account's own session: deleting
the ``app_user`` row cascades to every private table. The stored objects (file
bytes, companion frames, the avatar) are listed in that same transaction and
deleted after it commits, so a failed deletion never loses a byte; an object
that cannot be deleted is logged and left behind, never kept referenced.
"""

import logging

from app.module.auth.exception.domain_error import (
    AccountBusyError,
    AccountDeleteConfirmationError,
    AccountNotDisabledError,
    AccountNotFoundError,
    CannotDeleteRootError,
)
from app.module.auth.protocol.account_deletion_protocol import (
    AccountDeletionStorageProtocol,
    AccountLookupProtocol,
    DeletionScope,
    RootPasswordCheck,
)

logger = logging.getLogger(__name__)


class AccountDeletionService:
    def __init__(
        self,
        *,
        users: AccountLookupProtocol,
        scope: DeletionScope,
        storage: AccountDeletionStorageProtocol,
        verify_password: RootPasswordCheck,
    ) -> None:
        self.users = users
        self.scope = scope
        self.storage = storage
        self.verify_password = verify_password

    async def delete_account(self, *, user_id: int, username: str, password: str) -> None:
        user = await self.users.get_by_id(user_id)
        if user is None:
            raise AccountNotFoundError(user_id)
        if user.role == "root":
            raise CannotDeleteRootError()
        if user.is_active:
            raise AccountNotDisabledError()
        if username.strip() != user.username:
            raise AccountDeleteConfirmationError()
        await self.verify_password(password)

        async with self.scope(user_id) as repository:
            if await repository.has_running_work():
                raise AccountBusyError()
            objects = await repository.stored_objects()
            if not await repository.delete_disabled_account():
                # Re-enabled (or already deleted) since it was read above.
                raise AccountNotDisabledError()

        logger.info("Deleted account %s and %d stored objects", user_id, len(objects))
        for key, backend in sorted(objects, key=lambda item: item[0]):
            try:
                await self.storage.delete(key, backend=backend)
            except Exception:
                logger.warning(
                    "Could not delete a stored object of deleted account %s from %s",
                    user_id,
                    backend,
                )
