"""Account setup, login, password change, session resolution, and throttling."""

import logging
from datetime import timedelta
from typing import cast

from app.module.auth.domain.auth_domain import AuthDomain
from app.module.auth.domain.avatar_domain import avatar_version
from app.module.auth.exception.domain_error import (
    AccountDisabledError,
    AccountNotFoundError,
    AccountNotImpersonatableError,
    AdminPasswordInvalidError,
    AuthenticationRequiredError,
    CannotImpersonateRootError,
    CannotImpersonateSelfError,
    CurrentPasswordInvalidError,
    ForbiddenError,
    ImpersonationPasswordChangeForbiddenError,
    ImpersonationPasswordInvalidError,
    InvalidCredentialsError,
    InvalidProfileError,
    InvalidUsernameError,
    LoginThrottledError,
    NotImpersonatingError,
    PasswordMismatchError,
    SetupAlreadyCompleteError,
    WeakPasswordError,
)
from app.module.auth.model.auth_model import (
    AppUserModel,
    UserProfileCardModel,
    UserSessionModel,
)
from app.module.auth.protocol.auth_repository_protocol import (
    SessionRepositoryProtocol,
    UserRepositoryProtocol,
)
from app.module.auth.protocol.initial_password_protocol import (
    InitialRootPasswordStoreProtocol,
)
from app.module.auth.protocol.security_protocol import (
    LoginThrottleProtocol,
    PasswordHasherProtocol,
    SessionTokenProtocol,
)
from app.module.auth.schema.auth_schema import (
    AuthStatusSchema,
    ImpersonationSchema,
    UserProfileCardSchema,
    UserProfileSchema,
    UserProfileUpdateSchema,
    UserRole,
    UserSchema,
)
from app.module.auth.service.password_work import (
    hash_password,
    password_queue_full,
    verify_password,
)
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

# The per-address sign-in window across all usernames is this many times the
# per-username limit: room for a household behind one address, not for a
# stream of made-up usernames.
LOGIN_ADDRESS_LIMIT_SCALE = 3


class AuthService:
    """Coordinate password verification, sessions, and the first-run setup."""

    def __init__(
        self,
        *,
        user_repository: UserRepositoryProtocol,
        session_repository: SessionRepositoryProtocol,
        password_hasher: PasswordHasherProtocol,
        token_generator: SessionTokenProtocol,
        session_ttl_hours: int,
        login_throttle: LoginThrottleProtocol,
        initial_password_store: InitialRootPasswordStoreProtocol | None = None,
    ) -> None:
        self.user_repository = user_repository
        self.session_repository = session_repository
        self.password_hasher = password_hasher
        self.token_generator = token_generator
        self.session_ttl = timedelta(hours=session_ttl_hours)
        self.login_throttle = login_throttle
        self.initial_password_store = initial_password_store

    @staticmethod
    def _to_schema(user: AppUserModel) -> UserSchema:
        return UserSchema(
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            role=cast(UserRole, user.role),
            is_active=user.is_active,
            must_change_password=user.must_change_password,
            created_at=user.created_at,
            last_login_at=user.last_login_at,
            avatar_version=avatar_version(user.avatar_sha256),
        )

    @staticmethod
    def _impersonation_schema(actor: AppUserModel) -> ImpersonationSchema:
        return ImpersonationSchema(
            actor_user_id=actor.id,
            username=actor.username,
            display_name=actor.display_name,
        )

    @staticmethod
    def _refuse_if_queue_full() -> None:
        """Refuse before touching any window when the password queue is full.

        A request turned away for depth then costs the address nothing. This
        is only a cheap pre-check; the shed in ``_verify`` stays authoritative.
        """
        if password_queue_full():
            raise LoginThrottledError()

    async def _acquire_attempt(
        self, purpose: str, remote_address: str, *rest: str
    ) -> tuple[str, ...]:
        """Count this attempt before any lookup or Argon2 work; raise when full.

        The count is taken atomically up front, so concurrent requests cannot
        all pass a read-only check and then verify. A correct password clears
        the window; any other outcome leaves the attempt counted.
        """
        self._refuse_if_queue_full()
        key = (purpose, AuthDomain.throttle_address(remote_address), *rest)
        if not await self.login_throttle.acquire(*key):
            raise LoginThrottledError()
        return key

    async def _verify(
        self, password_hash: str | None, password: str, *, shed_when_busy: bool = False
    ) -> bool:
        """One Argon2 verify on the bounded password pool; the dummy hash when no account.

        Unauthenticated-style checks (sign-in and the root-password
        confirmations) pass ``shed_when_busy`` so a deep queue answers
        ``login_throttled`` at once instead of holding a database connection.
        """
        return await verify_password(
            self.password_hasher, password_hash, password, shed_when_busy=shed_when_busy
        )

    async def _new_session(
        self,
        user: AppUserModel,
        *,
        impersonator_user_id: int | None = None,
    ) -> str:
        token = self.token_generator.generate()
        await self.session_repository.add(
            token_hash=self.token_generator.hash(token),
            user_id=user.id,
            expires_at=utcnow() + self.session_ttl,
            impersonator_user_id=impersonator_user_id,
        )
        return token

    async def setup(
        self,
        *,
        username: str,
        password: str,
        confirm_password: str,
    ) -> tuple[UserSchema, str]:
        """Create the owner account on the first run and sign it in.

        The root-bootstrap advisory lock serializes this form with the startup
        auto-initialization, so the two can never both create root.
        """
        await self.user_repository.lock_root_bootstrap()
        if await self.user_repository.count() > 0:
            raise SetupAlreadyCompleteError()
        normalized = AuthDomain.normalize_username(username)
        if not AuthDomain.is_valid_username(normalized):
            raise InvalidUsernameError()
        if not AuthDomain.is_valid_password(password):
            raise WeakPasswordError()
        if password != confirm_password:
            raise PasswordMismatchError()
        user = await self.user_repository.create(
            normalized,
            await hash_password(self.password_hasher, password),
            role="root",
            is_active=True,
            must_change_password=False,
        )
        await self.user_repository.touch_login(user, utcnow())
        token = await self._new_session(user)
        return self._to_schema(user), token

    async def login(
        self,
        *,
        username: str,
        password: str,
        remote_address: str,
    ) -> tuple[UserSchema, str]:
        """Verify credentials and issue a new opaque session."""
        normalized = AuthDomain.normalize_username(username)
        # First a wider window for the address across every username, so one
        # address cannot rotate made-up names to keep the Argon2 queue full. It
        # only slows that address; it never locks an account, and a correct
        # password does not clear it.
        self._refuse_if_queue_full()
        address = AuthDomain.throttle_address(remote_address)
        if not await self.login_throttle.acquire(
            "login-address", address, scale=LOGIN_ADDRESS_LIMIT_SCALE
        ):
            raise LoginThrottledError()
        # Then one window per address (IPv6 per /64) and username: a stranger's
        # failures never lock the account for a different address.
        throttle_key = await self._acquire_attempt("login", remote_address, normalized)
        user = await self.user_repository.get_by_username(normalized)
        # An unknown username still pays for one Argon2 verify, against a fixed
        # dummy hash, so response time does not reveal which usernames exist.
        verified = await self._verify(
            user.password_hash if user else None, password, shed_when_busy=True
        )
        if user is None or not verified:
            # Unknown usernames and wrong passwords share one response. A disabled
            # account is only revealed after the correct password is supplied.
            raise InvalidCredentialsError()
        if not user.is_active:
            await self.login_throttle.clear(*throttle_key)
            raise AccountDisabledError()
        await self.login_throttle.clear(*throttle_key)
        now = utcnow()
        await self.user_repository.touch_login(user, now)
        await self.session_repository.delete_expired(now)
        token = await self._new_session(user)
        return self._to_schema(user), token

    async def sign_in_linked_account(self, user_id: int) -> tuple[UserSchema, str]:
        """Issue a session for an account an external identity (Google) proved.

        The identity provider already authenticated the person, so no password
        is checked; everything else is exactly password sign-in: a disabled
        account is refused, the login time is recorded, expired sessions are
        swept, and a forced password change stays forced (the request guards
        enforce it). Root signs in with its password only.
        """
        user = await self.user_repository.get_by_id(user_id)
        if user is None:
            raise AccountNotFoundError(user_id)
        if not user.is_active:
            raise AccountDisabledError()
        if user.role == "root":
            raise ForbiddenError()
        now = utcnow()
        await self.user_repository.touch_login(user, now)
        await self.session_repository.delete_expired(now)
        token = await self._new_session(user)
        return self._to_schema(user), token

    async def session_details(self, token: str | None) -> tuple[UserSchema, bool] | None:
        """The signed-in account and whether the session is an impersonation.

        ``None`` when there is no valid session; never raises for a missing,
        expired, or disabled one.
        """
        try:
            user, user_session = await self._resolve_session(token)
        except (AuthenticationRequiredError, AccountDisabledError):
            return None
        return self._to_schema(user), user_session.impersonator_user_id is not None

    async def change_password(
        self,
        *,
        user_id: int,
        current_password: str,
        new_password: str,
        confirm_password: str,
        current_token: str | None,
        remote_address: str,
    ) -> None:
        """Change the signed-in password and keep only the current session.

        The current-password check is throttled per address and account and
        shed when the password queue is full, like sign-in: a signed-in
        session must not be able to fill the Argon2 queue either.
        """
        user = await self.user_repository.get_by_id(user_id)
        if user is None:
            raise AuthenticationRequiredError()
        if current_token:
            current_session = await self.session_repository.get_by_token_hash(
                self.token_generator.hash(current_token)
            )
            if current_session is not None and current_session.impersonator_user_id is not None:
                raise ImpersonationPasswordChangeForbiddenError()
        throttle_key = await self._acquire_attempt("password-change", remote_address, str(user.id))
        if not await self._verify(user.password_hash, current_password, shed_when_busy=True):
            raise CurrentPasswordInvalidError()
        await self.login_throttle.clear(*throttle_key)
        if not AuthDomain.is_valid_password(new_password):
            raise WeakPasswordError()
        if new_password != confirm_password:
            raise PasswordMismatchError()
        if new_password == current_password:
            raise WeakPasswordError(
                "Choose a new password that differs from the current password."
            )

        now = utcnow()
        await self.user_repository.update_password(
            user,
            password_hash=await hash_password(self.password_hasher, new_password),
            must_change_password=False,
            password_changed_at=now,
            now=now,
        )
        # Rotating a root password must also revoke sessions that root started
        # as another account. For a normal account this is a harmless no-op.
        await self.session_repository.delete_impersonations_for_actor(user.id)
        if current_token:
            await self.session_repository.delete_others_for_user(
                user.id,
                keep_token_hash=self.token_generator.hash(current_token),
            )
        else:
            await self.session_repository.delete_by_user_id(user.id)
        if user.role == "root":
            await self._discard_initial_password()

    async def _discard_initial_password(self) -> None:
        """Remove the first-run password file once root has chosen its own.

        A filesystem failure must not undo a successful password change; the
        stale file no longer opens anything, so it is only reported.
        """
        if self.initial_password_store is None:
            return
        try:
            if await self.initial_password_store.discard():
                logger.info("removed the initial root password file after a password change")
        except OSError:
            logger.warning(
                "could not remove the initial root password file at %s",
                self.initial_password_store.location,
            )

    @staticmethod
    def _profile_schema(
        user: AppUserModel,
        cards: list[UserProfileCardModel],
    ) -> UserProfileSchema:
        return UserProfileSchema(
            display_name=user.display_name or user.username,
            cards=[
                UserProfileCardSchema(
                    card_id=card.id,
                    title=card.title,
                    content=card.content,
                    sort_order=card.sort_order,
                )
                for card in cards
            ],
        )

    async def get_profile(self, user_id: int) -> UserProfileSchema:
        """Return the effective display name and every ordered profile card."""
        user = await self.user_repository.get_by_id(user_id)
        if user is None:
            raise AuthenticationRequiredError()
        cards = await self.user_repository.list_profile_cards(user_id)
        return self._profile_schema(user, cards)

    async def update_profile(
        self,
        user_id: int,
        payload: UserProfileUpdateSchema,
    ) -> UserProfileSchema:
        """Replace the display name and every card in one request transaction."""
        user = await self.user_repository.get_by_id(user_id)
        if user is None:
            raise AuthenticationRequiredError()

        cleaned_name = " ".join(payload.display_name.split())
        if not cleaned_name or len(cleaned_name) > 80:
            raise InvalidProfileError("Display name must contain between 1 and 80 characters.")

        cleaned_cards: list[tuple[str, str]] = []
        for card in payload.cards:
            title = " ".join(card.title.split())
            content = card.content.strip()
            if not title or not content:
                raise InvalidProfileError("Every profile card needs a title and content.")
            if len(title) > 120 or len(content) > 2000:
                raise InvalidProfileError("A profile card exceeds its length limit.")
            cleaned_cards.append((title, content))

        now = utcnow()
        updated = await self.user_repository.update_display_name(
            user,
            display_name=cleaned_name,
            now=now,
        )
        rows = await self.user_repository.replace_profile_cards(
            user_id,
            cards=cleaned_cards,
            now=now,
        )
        return self._profile_schema(updated, rows)

    async def _resolve_session(
        self,
        token: str | None,
    ) -> tuple[AppUserModel, UserSessionModel]:
        """Resolve a cookie token to its account and session row.

        Expiry, disabled-account rejection, and the hourly ``last_seen_at``
        touch are shared by every authenticated entry point.
        """
        if not token:
            raise AuthenticationRequiredError()
        token_hash = self.token_generator.hash(token)
        user_session = await self.session_repository.get_by_token_hash(token_hash)
        now = utcnow()
        if user_session is None:
            raise AuthenticationRequiredError()
        if user_session.expires_at <= now:
            await self.session_repository.delete_by_token_hash(token_hash)
            raise AuthenticationRequiredError()
        user = await self.user_repository.get_by_id(user_session.user_id)
        if user is None:
            await self.session_repository.delete_by_token_hash(token_hash)
            raise AuthenticationRequiredError()
        if not user.is_active:
            await self.session_repository.delete_by_token_hash(token_hash)
            raise AccountDisabledError()
        # must_change_password is intentionally not rejected here; the request
        # guard decides which routes remain reachable while a change is forced.
        if now - user_session.last_seen_at > timedelta(hours=1):
            await self.session_repository.touch(user_session, now)
        return user, user_session

    async def resolve_session(self, token: str | None) -> UserSchema:
        """Return the signed-in user or raise a 401 domain error."""
        user, _ = await self._resolve_session(token)
        return self._to_schema(user)

    async def impersonate(
        self,
        *,
        actor_user_id: int,
        target_user_id: int,
    ) -> tuple[UserSchema, str, ImpersonationSchema]:
        """Act as one normal account from a root session."""
        actor = await self.user_repository.get_by_id(actor_user_id)
        if actor is None or not actor.is_active or actor.role != "root":
            raise ForbiddenError()
        target = await self.user_repository.get_by_id(target_user_id)
        if target is None:
            raise AccountNotFoundError(target_user_id)
        if target.id == actor.id:
            raise CannotImpersonateSelfError()
        if target.role == "root":
            raise CannotImpersonateRootError()
        if not target.is_active or target.must_change_password:
            raise AccountNotImpersonatableError()
        token = await self._new_session(target, impersonator_user_id=actor.id)
        return self._to_schema(target), token, self._impersonation_schema(actor)

    async def stop_impersonation(
        self,
        token: str | None,
        password: str,
        *,
        remote_address: str,
    ) -> tuple[UserSchema, str, None]:
        """Replace an impersonation session with a fresh root session.

        The root password is re-verified before the target session is deleted,
        so a borrowed browser cannot silently regain root access. Failed
        attempts use the login-throttle mechanism with a stop-specific bucket;
        a stolen impersonation cookie must not become an unthrottled
        root-password oracle.
        """
        if not token:
            raise AuthenticationRequiredError()
        token_hash = self.token_generator.hash(token)
        user_session = await self.session_repository.get_by_token_hash(token_hash)
        if user_session is None:
            raise AuthenticationRequiredError()
        if user_session.expires_at <= utcnow():
            await self.session_repository.delete_by_token_hash(token_hash)
            raise AuthenticationRequiredError()
        actor_user_id = user_session.impersonator_user_id
        if actor_user_id is None:
            raise NotImpersonatingError()
        actor = await self.user_repository.get_by_id(actor_user_id)
        if actor is None or not actor.is_active or actor.role != "root":
            raise NotImpersonatingError()
        throttle_key = await self._acquire_attempt(
            "impersonation-stop", remote_address, str(actor.id)
        )
        if not await self._verify(actor.password_hash, password, shed_when_busy=True):
            raise ImpersonationPasswordInvalidError()
        await self.login_throttle.clear(*throttle_key)
        await self.session_repository.delete_by_token_hash(token_hash)
        new_token = await self._new_session(actor)
        return self._to_schema(actor), new_token, None

    async def verify_root_password(
        self,
        actor_user_id: int,
        password: str,
        *,
        remote_address: str,
        purpose: str,
    ) -> None:
        """Re-verify root's password before an irreversible administrative action.

        Mirrors the impersonation-stop check: the actor must be an active
        root, and failures share the login throttle under a purpose-specific
        bucket so the confirmation is never an unthrottled password oracle.
        """
        actor = await self.user_repository.get_by_id(actor_user_id)
        if actor is None or not actor.is_active or actor.role != "root":
            raise ForbiddenError()
        # The purpose is part of the bucket name, before the address, as before.
        throttle_key = await self._acquire_attempt(
            f"admin-confirm:{purpose}", remote_address, str(actor.id)
        )
        if not await self._verify(actor.password_hash, password, shed_when_busy=True):
            raise AdminPasswordInvalidError()
        await self.login_throttle.clear(*throttle_key)

    async def logout(self, token: str | None) -> None:
        if token:
            await self.session_repository.delete_by_token_hash(self.token_generator.hash(token))

    async def status(self, token: str | None) -> AuthStatusSchema:
        requires_setup = await self.user_repository.count() == 0
        if requires_setup:
            return AuthStatusSchema(
                requires_setup=True,
                authenticated=False,
                user=None,
            )
        if not token:
            return AuthStatusSchema(
                requires_setup=False,
                authenticated=False,
                user=None,
            )
        try:
            user, user_session = await self._resolve_session(token)
        except (AuthenticationRequiredError, AccountDisabledError):
            return AuthStatusSchema(
                requires_setup=False,
                authenticated=False,
                user=None,
            )
        impersonation = None
        if user_session.impersonator_user_id is not None:
            actor = await self.user_repository.get_by_id(user_session.impersonator_user_id)
            if actor is not None and actor.is_active and actor.role == "root":
                impersonation = self._impersonation_schema(actor)
        return AuthStatusSchema(
            requires_setup=False,
            authenticated=True,
            user=self._to_schema(user),
            impersonation=impersonation,
        )

    async def me(self, token: str | None) -> UserSchema:
        return await self.resolve_session(token)
