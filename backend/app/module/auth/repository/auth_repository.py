"""SQLAlchemy persistence for accounts and their sessions."""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import case, delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.auth.domain.quota_domain import QUOTA_FIELDS, QuotaCategory
from app.module.auth.model.auth_model import (
    AppUserModel,
    UserProfileCardModel,
    UserSessionModel,
)
from app.shared.time import utcnow

# Serializes every path that may create the root account (web setup, startup
# auto-initialization in the API and the worker, ``apsor-archive init-root``).
# The partial unique index ``uq_app_user_single_root`` remains the final guard.
ROOT_BOOTSTRAP_LOCK_KEY = 0x41505352_524F4F54  # "APSR" "ROOT"


class UserRepository:
    """Queries over every account and its root/user role."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def count(self) -> int:
        return int((await self.session.execute(select(func.count(AppUserModel.id)))).scalar_one())

    async def count_roots(self) -> int:
        statement = select(func.count(AppUserModel.id)).where(AppUserModel.role == "root")
        return int((await self.session.execute(statement)).scalar_one())

    async def lock_root_bootstrap(self) -> None:
        """Hold a transaction-scoped advisory lock over root creation."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": ROOT_BOOTSTRAP_LOCK_KEY},
        )

    async def get_root(self) -> AppUserModel | None:
        """Return the single root account, if one exists."""
        statement = select(AppUserModel).where(AppUserModel.role == "root")
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def update_username(
        self,
        user: AppUserModel,
        *,
        username: str,
        now: datetime,
    ) -> AppUserModel:
        user.username = username
        user.updated_at = now
        self.session.add(user)
        await self.session.flush()
        return user

    async def list_users(self) -> list[AppUserModel]:
        """List accounts with the single root first, then creation order."""
        statement = select(AppUserModel).order_by(
            case((AppUserModel.role == "root", 0), else_=1),
            AppUserModel.created_at,
            AppUserModel.id,
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def search_active(
        self,
        query: str,
        *,
        exclude_user_id: int,
        limit: int,
        offset: int,
    ) -> tuple[list[AppUserModel], int]:
        """Active accounts whose username or display name contains ``query``.

        ``query`` is matched literally: ``%``, ``_``, and ``\\`` are escaped so
        a search cannot become a wildcard enumeration. Exact and prefix
        username matches sort first.
        """
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        lowered = query.lower()
        conditions = (
            AppUserModel.is_active.is_(True),
            AppUserModel.id != exclude_user_id,
            or_(
                AppUserModel.username.ilike(pattern, escape="\\"),
                AppUserModel.display_name.ilike(pattern, escape="\\"),
            ),
        )
        total = int(
            (
                await self.session.execute(select(func.count(AppUserModel.id)).where(*conditions))
            ).scalar_one()
        )
        statement = (
            select(AppUserModel)
            .where(*conditions)
            .order_by(
                case(
                    (func.lower(AppUserModel.username) == lowered, 0),
                    (func.lower(AppUserModel.username).startswith(lowered, autoescape=True), 1),
                    else_=2,
                ),
                AppUserModel.username,
                AppUserModel.id,
            )
            .limit(limit)
            .offset(offset)
        )
        return list((await self.session.execute(statement)).scalars().all()), total

    async def list_active_by_ids(self, user_ids: Sequence[int]) -> list[AppUserModel]:
        if not user_ids:
            return []
        statement = select(AppUserModel).where(
            AppUserModel.id.in_(list(user_ids)),
            AppUserModel.is_active.is_(True),
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def get_by_username(self, username: str) -> AppUserModel | None:
        statement = select(AppUserModel).where(AppUserModel.username == username)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_by_id(self, user_id: int) -> AppUserModel | None:
        return await self.session.get(AppUserModel, user_id)

    async def create(
        self,
        username: str,
        password_hash: str,
        *,
        role: str = "user",
        display_name: str | None = None,
        created_by_user_id: int | None = None,
        is_active: bool = True,
        must_change_password: bool = False,
        chat_provider_config_id: int | None = None,
        chat_model: str | None = None,
        story_locale: str = "en",
    ) -> AppUserModel:
        user = AppUserModel(
            username=username,
            display_name=display_name,
            password_hash=password_hash,
            role=role,
            is_active=is_active,
            must_change_password=must_change_password,
            created_by_user_id=created_by_user_id,
            chat_provider_config_id=chat_provider_config_id,
            chat_model=chat_model,
            story_locale=story_locale,
        )
        self.session.add(user)
        await self.session.flush()
        return user

    async def touch_login(self, user: AppUserModel, now: datetime) -> None:
        user.last_login_at = now
        user.updated_at = now
        self.session.add(user)
        await self.session.flush()

    async def update_active(
        self,
        user: AppUserModel,
        *,
        is_active: bool,
        now: datetime,
    ) -> AppUserModel:
        user.is_active = is_active
        user.disabled_at = None if is_active else now
        user.updated_at = now
        self.session.add(user)
        await self.session.flush()
        return user

    async def update_password(
        self,
        user: AppUserModel,
        *,
        password_hash: str,
        must_change_password: bool,
        password_changed_at: datetime,
        now: datetime,
    ) -> AppUserModel:
        user.password_hash = password_hash
        user.must_change_password = must_change_password
        user.password_changed_at = password_changed_at
        user.updated_at = now
        self.session.add(user)
        await self.session.flush()
        return user

    async def update_display_name(
        self,
        user: AppUserModel,
        *,
        display_name: str,
        now: datetime,
    ) -> AppUserModel:
        user.display_name = display_name
        user.updated_at = now
        self.session.add(user)
        await self.session.flush()
        return user

    async def lock_by_id(self, user_id: int) -> AppUserModel | None:
        """Read an account row with ``FOR UPDATE`` so avatar swaps serialize."""
        return (
            await self.session.execute(
                select(AppUserModel)
                .where(AppUserModel.id == user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def update_avatar(
        self,
        user: AppUserModel,
        *,
        storage_backend: str | None,
        storage_key: str | None,
        sha256: str | None,
        now: datetime,
    ) -> AppUserModel:
        """Point the account at a new avatar object, or clear it with all NULLs."""
        user.avatar_storage_backend = storage_backend
        user.avatar_storage_key = storage_key
        user.avatar_sha256 = sha256
        user.avatar_updated_at = None if storage_key is None else now
        user.updated_at = now
        self.session.add(user)
        await self.session.flush()
        return user

    async def update_quota(
        self,
        user: AppUserModel,
        *,
        category: QuotaCategory,
        enabled: bool,
        granted: int | None,
        now: datetime,
    ) -> AppUserModel:
        """Assign the enabled switch and finite grant for one category."""
        fields = QUOTA_FIELDS[category]
        await self.session.execute(
            update(AppUserModel)
            .where(AppUserModel.id == user.id)
            .values(
                {
                    getattr(AppUserModel, fields.enabled).key: enabled,
                    getattr(AppUserModel, fields.granted).key: granted,
                    AppUserModel.updated_at.key: now,
                }
            )
        )
        await self.session.refresh(user)
        return user

    async def top_up_quota(
        self,
        user: AppUserModel,
        *,
        category: QuotaCategory,
        amount: int,
        now: datetime,
    ) -> bool:
        """Increase a finite grant in one statement.

        Returns false when the grant is null (unlimited), which the service
        translates into the stable quota error.
        """
        granted_column = getattr(AppUserModel, QUOTA_FIELDS[category].granted)
        result = await self.session.execute(
            update(AppUserModel)
            .where(
                AppUserModel.id == user.id,
                granted_column.is_not(None),
            )
            .values(
                {
                    granted_column.key: granted_column + amount,
                    AppUserModel.updated_at.key: now,
                }
            )
        )
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            return False
        await self.session.refresh(user)
        return True

    async def reset_quota_usage(
        self,
        user: AppUserModel,
        *,
        category: QuotaCategory,
        granted: int | None,
        now: datetime,
    ) -> AppUserModel:
        """Move the lifetime counter into the reset base and set a new grant.

        PostgreSQL evaluates every SET expression against the old row, so the
        base receives exactly the lifetime value that existed before this
        statement.
        """
        fields = QUOTA_FIELDS[category]
        lifetime_column = getattr(AppUserModel, fields.lifetime)
        await self.session.execute(
            update(AppUserModel)
            .where(AppUserModel.id == user.id)
            .values(
                {
                    getattr(AppUserModel, fields.used_before_reset).key: lifetime_column,
                    getattr(AppUserModel, fields.granted).key: granted,
                    AppUserModel.updated_at.key: now,
                }
            )
        )
        await self.session.refresh(user)
        return user

    async def list_profile_cards(self, user_id: int) -> list[UserProfileCardModel]:
        statement = (
            select(UserProfileCardModel)
            .where(UserProfileCardModel.user_id == user_id)
            .order_by(UserProfileCardModel.sort_order, UserProfileCardModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def replace_profile_cards(
        self,
        user_id: int,
        *,
        cards: list[tuple[str, str]],
        now: datetime,
    ) -> list[UserProfileCardModel]:
        """Replace every card in one transaction; new ids are stable for the request."""
        await self.session.execute(
            delete(UserProfileCardModel).where(UserProfileCardModel.user_id == user_id)
        )
        rows = [
            UserProfileCardModel(
                user_id=user_id,
                title=title,
                content=content,
                sort_order=(index + 1) * 10,
                created_at=now,
                updated_at=now,
            )
            for index, (title, content) in enumerate(cards)
        ]
        self.session.add_all(rows)
        await self.session.flush()
        return rows


class SessionRepository:
    """Queries over browser sessions."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(
        self,
        *,
        token_hash: str,
        user_id: int,
        expires_at: datetime,
        impersonator_user_id: int | None = None,
    ) -> UserSessionModel:
        session = UserSessionModel(
            token_hash=token_hash,
            user_id=user_id,
            impersonator_user_id=impersonator_user_id,
            expires_at=expires_at,
            created_at=utcnow(),
            last_seen_at=utcnow(),
        )
        self.session.add(session)
        await self.session.flush()
        return session

    async def get_by_token_hash(self, token_hash: str) -> UserSessionModel | None:
        statement = select(UserSessionModel).where(UserSessionModel.token_hash == token_hash)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def delete_by_token_hash(self, token_hash: str) -> None:
        await self.session.execute(
            delete(UserSessionModel).where(UserSessionModel.token_hash == token_hash)
        )

    async def delete_by_user_id(self, user_id: int) -> None:
        """Revoke every session owned by one account."""
        await self.session.execute(
            delete(UserSessionModel).where(UserSessionModel.user_id == user_id)
        )

    async def delete_impersonations_for_actor(self, actor_user_id: int) -> None:
        """Revoke every impersonation session started by one account."""
        await self.session.execute(
            delete(UserSessionModel).where(UserSessionModel.impersonator_user_id == actor_user_id)
        )

    async def delete_others_for_user(self, user_id: int, *, keep_token_hash: str) -> None:
        """Revoke every session except the browser token that changed the password."""
        await self.session.execute(
            delete(UserSessionModel).where(
                UserSessionModel.user_id == user_id,
                UserSessionModel.token_hash != keep_token_hash,
            )
        )

    async def delete_expired(self, now: datetime) -> None:
        await self.session.execute(
            delete(UserSessionModel).where(UserSessionModel.expires_at < now)
        )

    async def touch(self, user_session: UserSessionModel, now: datetime) -> None:
        user_session.last_seen_at = now
        self.session.add(user_session)
        await self.session.flush()
