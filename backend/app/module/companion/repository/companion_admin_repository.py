"""Persistence for the root companion administration surface.

The session must already carry ``app.user_role = 'root'`` and
``app.admin_scope = 'companion'`` (see ``apply_admin_scope``). Row-level
security then exposes companion tables across accounts — and, through the
owner-approved ``memory_life_story_admin_read`` / ``_update`` policies, the
text of life stories (``memory`` rows with ``subject = 'life_story'``; read and
update only). Every other archive row (``user``, ``agent`` and ``story``
memories, ``file``, ``chunk``) stays owner-only. Every per-account statement
still filters by ``user_id`` explicitly, and the life story statements also by
``subject``.

``app_user`` sits outside RLS and belongs to the auth slice, so it is read with
plain SQL rather than by importing that slice's model.
"""

from datetime import datetime

from sqlalchemy import Select, column, func, select, table, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.companion.domain.life_story_domain import TRIGGER_SYNC
from app.module.companion.model.companion_admin_model import (
    CompanionAccountPolicyModel,
    CompanionAdminAccessLogModel,
    CompanionAdminStoryOverrideModel,
    CompanionUserConfigModel,
)
from app.module.companion.model.companion_life_story_model import (
    CompanionGeneratedStoryModel,
    CompanionStoryJobModel,
)
from app.module.companion.model.companion_model import CompanionModel, CompanionPreferenceModel
from app.module.companion.model.companion_story_model import (
    CompanionBondModel,
    CompanionStoryModel,
)
from app.module.companion.model.companion_world_model import (
    CompanionCanonEntityModel,
    CompanionConfigModel,
    CompanionPresetModel,
    CompanionPresetTextModel,
    CompanionPromptTemplateModel,
    CompanionSeedStateModel,
    CompanionWorldDocModel,
    CompanionWorldDocRevisionModel,
)
from app.module.companion.protocol.companion_admin_protocol import AccountRow
from app.module.companion.repository.companion_world_repository import (
    CompanionWorldRepository,
)

_SEED_TRACKED = (
    CompanionPresetModel,
    CompanionPresetTextModel,
    CompanionCanonEntityModel,
    CompanionWorldDocModel,
    CompanionPromptTemplateModel,
)


# A life story's text is a knowledge-slice ``memory`` row; only these columns
# are read or written here, and only on ``subject = 'life_story'`` rows.
_MEMORY = table(
    "memory",
    column("id"),
    column("user_id"),
    column("subject"),
    column("title"),
    column("content"),
    column("updated_at"),
    column("deleted_at"),
)
_LIFE_STORY = "life_story"


class CompanionAdminRepository:
    """Cross-account companion reads and writes under the admin scope."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # --- generic -----------------------------------------------------------

    async def add(self, row: object) -> None:
        self.session.add(row)
        await self.session.flush()

    async def delete(self, row: object) -> None:
        await self.session.delete(row)
        await self.session.flush()

    async def flush(self) -> None:
        await self.session.flush()

    async def _all[RowT](self, statement: Select[RowT]) -> list[RowT]:
        return list((await self.session.execute(statement)).scalars().all())

    # --- accounts ----------------------------------------------------------

    async def list_accounts(self) -> list[AccountRow]:
        rows = await self.session.execute(
            text(
                "SELECT id, username, display_name, role, is_active FROM app_user "
                "ORDER BY role = 'root' DESC, lower(username)"
            )
        )
        return [AccountRow(*row) for row in rows.all()]

    async def get_account(self, user_id: int) -> AccountRow | None:
        row = (
            await self.session.execute(
                text(
                    "SELECT id, username, display_name, role, is_active FROM app_user "
                    "WHERE id = :user_id"
                ),
                {"user_id": user_id},
            )
        ).first()
        return AccountRow(*row) if row is not None else None

    # --- global content ----------------------------------------------------

    async def list_presets(self) -> list[CompanionPresetModel]:
        return await self._all(
            select(CompanionPresetModel).order_by(
                CompanionPresetModel.position, CompanionPresetModel.id
            )
        )

    async def get_preset(self, preset_id: str) -> CompanionPresetModel | None:
        return await self.session.get(CompanionPresetModel, preset_id)

    async def clear_global_default(self, except_id: str) -> None:
        for preset in await self.list_presets():
            if preset.id != except_id and preset.is_global_default:
                preset.is_global_default = False
        await self.session.flush()

    async def list_preset_texts(
        self, preset_id: str | None = None
    ) -> list[CompanionPresetTextModel]:
        statement = select(CompanionPresetTextModel)
        if preset_id is not None:
            statement = statement.where(CompanionPresetTextModel.preset_id == preset_id)
        return await self._all(statement)

    async def get_preset_text(self, preset_id: str, locale: str) -> CompanionPresetTextModel | None:
        return await self.session.get(CompanionPresetTextModel, (preset_id, locale))

    async def list_world_docs(self) -> list[CompanionWorldDocModel]:
        return await self._all(
            select(CompanionWorldDocModel).order_by(
                CompanionWorldDocModel.doc_key, CompanionWorldDocModel.locale
            )
        )

    async def get_world_doc(self, doc_key: str, locale: str) -> CompanionWorldDocModel | None:
        return await self.session.get(CompanionWorldDocModel, (doc_key, locale))

    async def list_doc_revisions(
        self, doc_key: str, locale: str
    ) -> list[CompanionWorldDocRevisionModel]:
        return await self._all(
            select(CompanionWorldDocRevisionModel)
            .where(
                CompanionWorldDocRevisionModel.doc_key == doc_key,
                CompanionWorldDocRevisionModel.locale == locale,
            )
            .order_by(CompanionWorldDocRevisionModel.version.desc())
        )

    async def list_canon(self, locale: str | None = None) -> list[CompanionCanonEntityModel]:
        statement = select(CompanionCanonEntityModel)
        if locale is not None:
            statement = statement.where(CompanionCanonEntityModel.locale == locale)
        return await self._all(statement.order_by(CompanionCanonEntityModel.entity_id))

    async def get_canon(self, entity_id: str, locale: str) -> CompanionCanonEntityModel | None:
        return await self.session.get(CompanionCanonEntityModel, (entity_id, locale))

    async def get_config(self) -> CompanionConfigModel | None:
        return await self.session.get(CompanionConfigModel, 1)

    async def list_templates(self) -> list[CompanionPromptTemplateModel]:
        return await self._all(
            select(CompanionPromptTemplateModel).order_by(
                CompanionPromptTemplateModel.template_key, CompanionPromptTemplateModel.locale
            )
        )

    async def get_template(self, key: str, locale: str) -> CompanionPromptTemplateModel | None:
        return await self.session.get(CompanionPromptTemplateModel, (key, locale))

    async def get_seed_state(self) -> CompanionSeedStateModel | None:
        return (
            await self.session.execute(select(CompanionSeedStateModel).limit(1))
        ).scalar_one_or_none()

    async def bump_content_version(self) -> None:
        """Bump the content version through the one shared implementation."""
        await CompanionWorldRepository(self.session).bump_content_version()

    async def count_seed_flags(self) -> tuple[int, int]:
        """Return (admin-modified rows, rows whose shipped seed changed under an edit)."""
        modified = 0
        upstream = 0
        for model in _SEED_TRACKED:
            modified += int(
                (
                    await self.session.execute(
                        select(func.count()).select_from(model).where(model.admin_modified)
                    )
                ).scalar_one()
            )
            upstream += int(
                (
                    await self.session.execute(
                        select(func.count())
                        .select_from(model)
                        .where(
                            model.upstream_seed_hash.is_not(None),
                            model.upstream_seed_hash != model.seed_hash,
                        )
                    )
                ).scalar_one()
            )
        return modified, upstream

    # --- per account -------------------------------------------------------

    async def get_policy(self, user_id: int) -> CompanionAccountPolicyModel | None:
        return await self.session.get(CompanionAccountPolicyModel, user_id)

    async def get_user_config(self, user_id: int) -> CompanionUserConfigModel | None:
        return await self.session.get(CompanionUserConfigModel, user_id)

    async def list_preferences(self) -> list[CompanionPreferenceModel]:
        return await self._all(select(CompanionPreferenceModel))

    async def get_preference(self, user_id: int) -> CompanionPreferenceModel | None:
        return (
            await self.session.execute(
                select(CompanionPreferenceModel).where(CompanionPreferenceModel.user_id == user_id)
            )
        ).scalar_one_or_none()

    async def list_custom_companions(self, user_id: int) -> list[CompanionModel]:
        return await self._all(
            select(CompanionModel)
            .where(CompanionModel.user_id == user_id)
            .order_by(CompanionModel.id)
        )

    async def list_bonds(self, user_id: int | None = None) -> list[CompanionBondModel]:
        statement = select(CompanionBondModel)
        if user_id is not None:
            statement = statement.where(CompanionBondModel.user_id == user_id)
        return await self._all(statement.order_by(CompanionBondModel.companion_ref))

    async def get_bond(self, user_id: int, companion_ref: str) -> CompanionBondModel | None:
        return await self.session.get(CompanionBondModel, (user_id, companion_ref))

    async def get_user_story(
        self, user_id: int, *, preset_id: str | None, companion_id: int | None, locale: str
    ) -> CompanionStoryModel | None:
        statement = select(CompanionStoryModel).where(
            CompanionStoryModel.user_id == user_id,
            CompanionStoryModel.locale == locale,
        )
        if preset_id is not None:
            statement = statement.where(CompanionStoryModel.preset_id == preset_id)
        else:
            statement = statement.where(CompanionStoryModel.companion_id == companion_id)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_persona_override(
        self, user_id: int, companion_ref: str, locale: str
    ) -> CompanionAdminStoryOverrideModel | None:
        return await self.session.get(
            CompanionAdminStoryOverrideModel, (user_id, companion_ref, locale)
        )

    async def list_generated(
        self, user_id: int | None = None, companion_ref: str | None = None
    ) -> list[CompanionGeneratedStoryModel]:
        statement = select(CompanionGeneratedStoryModel)
        if user_id is not None:
            statement = statement.where(CompanionGeneratedStoryModel.user_id == user_id)
        if companion_ref is not None:
            statement = statement.where(CompanionGeneratedStoryModel.companion_ref == companion_ref)
        return await self._all(statement.order_by(CompanionGeneratedStoryModel.id.desc()))

    async def get_generated(
        self, user_id: int, story_id: int
    ) -> CompanionGeneratedStoryModel | None:
        story = await self.session.get(CompanionGeneratedStoryModel, story_id)
        return story if story is not None and story.user_id == user_id else None

    async def list_jobs(self, user_id: int, limit: int = 50) -> list[CompanionStoryJobModel]:
        # Sync jobs re-cut windows; they are not story jobs root manages.
        return await self._all(
            select(CompanionStoryJobModel)
            .where(
                CompanionStoryJobModel.user_id == user_id,
                CompanionStoryJobModel.trigger != TRIGGER_SYNC,
            )
            .order_by(CompanionStoryJobModel.id.desc())
            .limit(limit)
        )

    async def get_job(self, user_id: int, job_id: int) -> CompanionStoryJobModel | None:
        job = await self.session.get(CompanionStoryJobModel, job_id)
        return job if job is not None and job.user_id == user_id else None

    # --- life story text (memory rows, subject 'life_story') ---------------

    async def life_story_lengths(self, user_id: int, memory_ids: list[int]) -> dict[int, int]:
        """Return each life story's length in characters (never its text)."""
        if not memory_ids:
            return {}
        rows = await self.session.execute(
            select(_MEMORY.c.id, func.char_length(_MEMORY.c.content)).where(
                _MEMORY.c.user_id == user_id,
                _MEMORY.c.subject == _LIFE_STORY,
                _MEMORY.c.id.in_(memory_ids),
            )
        )
        return {int(memory_id): int(length) for memory_id, length in rows.all()}

    async def life_story_text(self, user_id: int, memory_id: int) -> str | None:
        """Return one life story's full text (the caller logs the read)."""
        return (
            await self.session.execute(
                select(_MEMORY.c.content).where(
                    _MEMORY.c.id == memory_id,
                    _MEMORY.c.user_id == user_id,
                    _MEMORY.c.subject == _LIFE_STORY,
                )
            )
        ).scalar_one_or_none()

    async def update_life_story(
        self,
        user_id: int,
        memory_id: int,
        *,
        now: datetime,
        title: str | None = None,
        content: str | None = None,
        deleted: bool = False,
    ) -> None:
        """Change one life story's title, text, or deletion mark (the caller logs it)."""
        values: dict[str, object] = {"updated_at": now}
        if title is not None:
            values["title"] = title
        if content is not None:
            values["content"] = content
        if deleted:
            values["deleted_at"] = now
        await self.session.execute(
            update(_MEMORY)
            .where(
                _MEMORY.c.id == memory_id,
                _MEMORY.c.user_id == user_id,
                _MEMORY.c.subject == _LIFE_STORY,
            )
            .values(**values)
        )

    async def active_job(self, user_id: int, companion_ref: str) -> CompanionStoryJobModel | None:
        return (
            await self.session.execute(
                select(CompanionStoryJobModel)
                .where(
                    CompanionStoryJobModel.user_id == user_id,
                    CompanionStoryJobModel.companion_ref == companion_ref,
                    CompanionStoryJobModel.trigger != TRIGGER_SYNC,
                    CompanionStoryJobModel.status.in_(("queued", "running", "cancel_requested")),
                )
                .limit(1)
            )
        ).scalar_one_or_none()

    async def log_access(
        self,
        *,
        actor_user_id: int,
        target_user_id: int,
        action: str,
        story_id: int | None = None,
        companion_ref: str | None = None,
        at: datetime | None = None,
    ) -> None:
        row = CompanionAdminAccessLogModel(
            actor_user_id=actor_user_id,
            target_user_id=target_user_id,
            action=action,
            story_id=story_id,
            companion_ref=companion_ref,
        )
        if at is not None:
            row.at = at
        self.session.add(row)
        await self.session.flush()

    async def list_access(
        self, target_user_id: int, limit: int = 100
    ) -> list[CompanionAdminAccessLogModel]:
        return await self._all(
            select(CompanionAdminAccessLogModel)
            .where(CompanionAdminAccessLogModel.target_user_id == target_user_id)
            .order_by(CompanionAdminAccessLogModel.id.desc())
            .limit(limit)
        )


__all__ = ["AccountRow", "CompanionAdminRepository"]
