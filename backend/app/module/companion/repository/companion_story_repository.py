"""SQLAlchemy persistence for companion stories and bonds.

The repository runs on an owner-scoped ``AsyncSession`` (``apsor_app`` with the
owner's RLS context). Every statement also filters by ``user_id``.
"""

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.companion.model.companion_admin_model import (
    CompanionAdminStoryOverrideModel,
)
from app.module.companion.model.companion_life_story_model import (
    CompanionGeneratedStoryModel,
)
from app.module.companion.model.companion_story_model import (
    CompanionBondModel,
    CompanionStoryModel,
)


class CompanionStoryRepository:
    """Owner-scoped CRUD for story overrides and bonds."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def get_story(
        self,
        *,
        preset_id: str | None,
        companion_id: int | None,
        locale: str,
    ) -> CompanionStoryModel | None:
        statement = select(CompanionStoryModel).where(
            CompanionStoryModel.user_id == self.user_id,
            CompanionStoryModel.locale == locale,
        )
        if preset_id is not None:
            statement = statement.where(CompanionStoryModel.preset_id == preset_id)
        else:
            statement = statement.where(CompanionStoryModel.companion_id == companion_id)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_custom_stories(self, companion_id: int) -> list[CompanionStoryModel]:
        statement = (
            select(CompanionStoryModel)
            .where(
                CompanionStoryModel.user_id == self.user_id,
                CompanionStoryModel.companion_id == companion_id,
            )
            .order_by(CompanionStoryModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def add_story(
        self,
        *,
        preset_id: str | None,
        companion_id: int | None,
        locale: str,
        now: datetime,
    ) -> CompanionStoryModel:
        story = CompanionStoryModel(
            user_id=self.user_id,
            preset_id=preset_id,
            companion_id=companion_id,
            locale=locale,
            persona=None,
            created_at=now,
            updated_at=now,
        )
        self.session.add(story)
        await self.session.flush()
        return story

    async def delete_story(self, story: CompanionStoryModel) -> None:
        await self.session.delete(story)
        await self.session.flush()

    async def flush(self) -> None:
        await self.session.flush()

    async def get_bond(self, companion_ref: str) -> CompanionBondModel | None:
        statement = select(CompanionBondModel).where(
            CompanionBondModel.user_id == self.user_id,
            CompanionBondModel.companion_ref == companion_ref,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def increment_bond(self, companion_ref: str, now: datetime) -> CompanionBondModel:
        """Add one completed run atomically and return the updated bond."""
        statement = (
            insert(CompanionBondModel)
            .values(
                user_id=self.user_id,
                companion_ref=companion_ref,
                completed_runs=1,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[CompanionBondModel.user_id, CompanionBondModel.companion_ref],
                set_={
                    "completed_runs": CompanionBondModel.completed_runs + 1,
                    "updated_at": now,
                },
            )
            .returning(CompanionBondModel)
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(statement)).scalar_one()

    async def set_last_story_run(self, companion_ref: str, run: int, now: datetime) -> None:
        """Remember the completed-run count at the latest story moment."""
        statement = (
            insert(CompanionBondModel)
            .values(
                user_id=self.user_id,
                companion_ref=companion_ref,
                completed_runs=run,
                last_story_run=run,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[CompanionBondModel.user_id, CompanionBondModel.companion_ref],
                set_={"last_story_run": run, "updated_at": now},
            )
        )
        await self.session.execute(statement)

    async def clear_companion_ref(self, companion_ref: str) -> None:
        """Delete the bond rows for a companion that no longer exists."""
        await self.session.execute(
            delete(CompanionBondModel).where(
                CompanionBondModel.user_id == self.user_id,
                CompanionBondModel.companion_ref == companion_ref,
            )
        )

    # --- root's layer and generated stories (owner-readable) ---------------

    async def get_admin_persona(self, companion_ref: str, locale: str) -> str | None:
        """Return root's persona override for this account, companion, and locale."""
        statement = select(CompanionAdminStoryOverrideModel.persona).where(
            CompanionAdminStoryOverrideModel.user_id == self.user_id,
            CompanionAdminStoryOverrideModel.companion_ref == companion_ref,
            CompanionAdminStoryOverrideModel.locale == locale,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_published_generated(
        self,
        companion_ref: str,
    ) -> list[CompanionGeneratedStoryModel]:
        """Return this account's published life stories for one companion."""
        statement = (
            select(CompanionGeneratedStoryModel)
            .where(
                CompanionGeneratedStoryModel.user_id == self.user_id,
                CompanionGeneratedStoryModel.companion_ref == companion_ref,
                CompanionGeneratedStoryModel.status == "published",
            )
            .order_by(CompanionGeneratedStoryModel.created_at, CompanionGeneratedStoryModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())


__all__ = ["CompanionStoryRepository"]
