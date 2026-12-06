"""Host-side root account initialization and password recovery.

These operations back ``apsor-archive init-root``, ``apsor-archive
reset-root-password``, and the first-run auto-initialization. They are not
reachable over HTTP: whoever can run a command inside the API container
already controls the database credentials, so the command line is the
recovery channel of last resort for a lost root password.
"""

import logging
from dataclasses import dataclass

from app.module.auth.domain.auth_domain import AuthDomain
from app.module.auth.exception.domain_error import (
    InvalidUsernameError,
    RootAccountMissingError,
    SetupAlreadyCompleteError,
    UsernameTakenError,
    WeakPasswordError,
)
from app.module.auth.model.auth_model import AppUserModel
from app.module.auth.protocol.auth_repository_protocol import (
    SessionRepositoryProtocol,
    UserRepositoryProtocol,
)
from app.module.auth.protocol.initial_password_protocol import (
    InitialRootPasswordStoreProtocol,
)
from app.module.auth.protocol.security_protocol import PasswordHasherProtocol
from app.module.auth.service.account_service import generate_temporary_password
from app.module.auth.service.password_work import hash_password
from app.shared.time import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RootCredentials:
    """The outcome of a root initialization or reset.

    ``password`` is set only when the password was generated here; a password
    the operator supplied is never echoed back. Never log this object.
    """

    user_id: int
    username: str
    password: str | None
    must_change_password: bool

    def __repr__(self) -> str:
        return (
            f"RootCredentials(user_id={self.user_id}, username={self.username!r}, "
            f"password=<redacted>, must_change_password={self.must_change_password})"
        )


class RootAccountService:
    """Create the root account or replace its password outside the web flow."""

    def __init__(
        self,
        *,
        user_repository: UserRepositoryProtocol,
        session_repository: SessionRepositoryProtocol,
        password_hasher: PasswordHasherProtocol,
        initial_password_store: InitialRootPasswordStoreProtocol,
    ) -> None:
        self.user_repository = user_repository
        self.session_repository = session_repository
        self.password_hasher = password_hasher
        self.initial_password_store = initial_password_store

    @staticmethod
    def _valid_username(username: str) -> str:
        normalized = AuthDomain.normalize_username(username)
        if not AuthDomain.is_valid_username(normalized):
            raise InvalidUsernameError()
        return normalized

    async def initialize_root(
        self,
        username: str,
        *,
        write_password_file: bool,
    ) -> RootCredentials:
        """Create root with a random password that must be changed at sign-in.

        The advisory lock serializes this with the web setup form and with a
        concurrent API or worker startup; the second caller sees the root row
        and receives ``SetupAlreadyCompleteError``. With
        ``write_password_file`` the password is also written to the
        operator-only store before the transaction commits.
        """
        normalized = self._valid_username(username)
        await self.user_repository.lock_root_bootstrap()
        if await self.user_repository.get_root() is not None:
            raise SetupAlreadyCompleteError()
        if await self.user_repository.get_by_username(normalized) is not None:
            raise UsernameTakenError(normalized)
        password = generate_temporary_password()
        user = await self.user_repository.create(
            normalized,
            await hash_password(self.password_hasher, password),
            role="root",
            is_active=True,
            must_change_password=True,
        )
        if write_password_file:
            location = await self.initial_password_store.write(password)
            logger.warning(
                "root account initialized user_id=%s username=%s; "
                "the initial password was written to %s",
                user.id,
                user.username,
                location,
            )
        else:
            await self.initial_password_store.discard()
            logger.warning(
                "root account initialized from the command line user_id=%s username=%s",
                user.id,
                user.username,
            )
        return RootCredentials(
            user_id=user.id,
            username=user.username,
            password=password,
            must_change_password=True,
        )

    async def reset_root_password(
        self,
        *,
        username: str | None = None,
        password: str | None = None,
    ) -> RootCredentials:
        """Replace root's password and revoke every session root holds.

        Without ``password`` a random one is generated and must be changed at
        the next sign-in. A supplied password must satisfy the login policy and
        is not forced to change, because the operator chose it. ``username``
        optionally renames root. Every root session and every impersonation
        session that root started are deleted, root is re-enabled if needed,
        and a stale first-run password file is removed.
        """
        root = await self.user_repository.get_root()
        if root is None:
            raise RootAccountMissingError()
        if password is not None and not AuthDomain.is_valid_password(password):
            raise WeakPasswordError()
        now = utcnow()
        if username is not None:
            root = await self._rename(root, self._valid_username(username))
        generated = password is None
        new_password = generate_temporary_password() if password is None else password
        root = await self.user_repository.update_password(
            root,
            password_hash=await hash_password(self.password_hasher, new_password),
            must_change_password=generated,
            password_changed_at=now,
            now=now,
        )
        if not root.is_active:
            root = await self.user_repository.update_active(root, is_active=True, now=now)
        await self.session_repository.delete_impersonations_for_actor(root.id)
        await self.session_repository.delete_by_user_id(root.id)
        await self.initial_password_store.discard()
        logger.warning(
            "root password reset from the command line user_id=%s username=%s "
            "generated=%s must_change_password=%s; every root session was revoked",
            root.id,
            root.username,
            generated,
            generated,
        )
        return RootCredentials(
            user_id=root.id,
            username=root.username,
            password=new_password if generated else None,
            must_change_password=generated,
        )

    async def _rename(self, root: AppUserModel, username: str) -> AppUserModel:
        if username == root.username:
            return root
        existing = await self.user_repository.get_by_username(username)
        if existing is not None and existing.id != root.id:
            raise UsernameTakenError(username)
        return await self.user_repository.update_username(
            root,
            username=username,
            now=utcnow(),
        )

    async def read_initial_password(self) -> str | None:
        """Return the first-run password while it is still pending."""
        return await self.initial_password_store.read()
