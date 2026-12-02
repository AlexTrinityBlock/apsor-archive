"""Companion stories: persona editing, the active persona, life stories, and bonds.

Preset personas, the configuration, and root's per-account policy come from
providers over the live, root-editable tables (the seed files are only seed
data). An account edits one locale of a preset persona copy-on-write; reset
deletes the copy. A custom companion has no shipped default; its rows are the
story, falling back from the requested locale to English and then to any
locale the owner wrote.

The librarians' lore is not here: the central story is the global story
memories (``memory.subject = 'story'``) and each account's own memories are
its agent memories (``memory.subject = 'agent'``), both in the memory table.
Life stories written for an account stay in the companion slice and are read
through :meth:`CompanionStoryService.life_stories`.
"""

from dataclasses import dataclass
from typing import Any

from app.module.companion.domain.companion_domain import parse_selection
from app.module.companion.domain.companion_policy_domain import (
    resolve_active_companion,
    resolve_persona,
)
from app.module.companion.domain.story_domain import (
    Bond,
    CompanionRuntimeConfig,
    LoreWeight,
    StoryItem,
    StoryLocale,
    custom_persona,
    normalize_themes,
    normalize_weight,
)
from app.module.companion.exception.domain_error import (
    CompanionRefNotFoundError,
)
from app.module.companion.model.companion_life_story_model import CompanionGeneratedStoryModel
from app.module.companion.model.companion_story_model import (
    CompanionBondModel,
    CompanionStoryModel,
)
from app.module.companion.protocol.companion_story_protocol import (
    CompanionContentProviderProtocol,
    CompanionLookupProtocol,
    CompanionPolicyProviderProtocol,
    CompanionStoryConfigProviderProtocol,
    CompanionStoryRepositoryProtocol,
)
from app.module.companion.schema.companion_story_schema import (
    CompanionPersonaSchema,
    CompanionPersonaUpdateSchema,
)
from app.shared.time import utcnow


@dataclass(frozen=True)
class StoryTarget:
    """A resolved companion reference: a preset or an owned custom one."""

    ref: str
    name: str
    preset_id: str | None = None
    companion_id: int | None = None


@dataclass(frozen=True)
class ActiveCompanion:
    """The companion a new conversation speaks as, frozen at creation."""

    ref: str
    name: str
    persona: str
    locale: StoryLocale


def _strings(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _generated_item(row: CompanionGeneratedStoryModel) -> StoryItem:
    return StoryItem(
        key=row.fragment_key,
        text=row.text,
        themes=normalize_themes(_strings(row.themes)),
        weight=normalize_weight(row.weight),
        origin="generated",
        written_at=row.created_at,
    )


def _bond(model: CompanionBondModel | None) -> Bond:
    if model is None:
        return Bond()
    return Bond(
        completed_runs=model.completed_runs,
        conversations=model.conversations,
        first_met_at=model.first_met_at,
        last_story_run=model.last_story_run,
    )


class CompanionStoryService:
    """Owner-bound story editing and the persona/lore reads the agent needs."""

    def __init__(
        self,
        *,
        repository: CompanionStoryRepositoryProtocol,
        companions: CompanionLookupProtocol,
        user_id: int,
        content: CompanionContentProviderProtocol,
        config: CompanionStoryConfigProviderProtocol,
        policy: CompanionPolicyProviderProtocol,
    ) -> None:
        self.repository = repository
        self.companions = companions
        self.user_id = user_id
        self.content = content
        self.config_provider = config
        self.policy = policy

    async def config(self) -> CompanionRuntimeConfig:
        """Return the live configuration for this account (root's overrides applied)."""
        return await self.config_provider.load(self.user_id)

    # --- resolution -------------------------------------------------------

    async def resolve(self, companion_ref: str) -> StoryTarget:
        """Resolve a ``preset:<id>`` or ``custom:<id>`` reference or raise 404."""
        selection = parse_selection(companion_ref)
        if selection is None:
            raise CompanionRefNotFoundError(companion_ref)
        if selection.kind == "preset" and selection.preset_id is not None:
            preset = await self.content.preset(selection.preset_id, "en")
            if preset is None:
                raise CompanionRefNotFoundError(companion_ref)
            return StoryTarget(
                ref=selection.serialize(),
                name=preset.name,
                preset_id=preset.preset_id,
            )
        assert selection.companion_id is not None
        companion = await self.companions.get_companion(self.user_id, selection.companion_id)
        if companion is None:
            raise CompanionRefNotFoundError(companion_ref)
        return StoryTarget(
            ref=selection.serialize(),
            name=companion.name,
            companion_id=companion.id,
        )

    async def preset_names(self, locale: str) -> list[str]:
        """Return every enabled preset's name in English and ``locale``."""
        names: set[str] = set()
        for each in {"en", locale}:
            names.update(preset.name for preset in await self.content.presets(each))
        return sorted(name for name in names if name)

    async def _story(self, target: StoryTarget, locale: str) -> CompanionStoryModel | None:
        return await self.repository.get_story(
            preset_id=target.preset_id,
            companion_id=target.companion_id,
            locale=locale,
        )

    async def _custom_fallback_stories(
        self,
        target: StoryTarget,
        locale: str,
    ) -> list[CompanionStoryModel]:
        """Return a custom companion's other-locale rows, English first."""
        if target.companion_id is None:
            return []
        rows = await self.repository.list_custom_stories(target.companion_id)
        others = [row for row in rows if row.locale != locale]
        return sorted(others, key=lambda row: (row.locale != "en", row.id))

    async def _display_name(self, target: StoryTarget, locale: str) -> str:
        if target.preset_id is not None:
            preset = await self.content.preset(target.preset_id, locale)
            if preset is not None:
                return preset.name
        return target.name

    async def default_persona(self, target: StoryTarget, locale: str) -> str:
        """Return the persona this locale falls back to without the account's edit."""
        admin = await self.repository.get_admin_persona(target.ref, locale)
        if target.preset_id is not None:
            preset = await self.content.preset(target.preset_id, locale)
            english = await self.content.preset(target.preset_id, "en")
            return resolve_persona(
                user_persona=None,
                admin_persona=admin,
                preset_persona=preset.persona if preset is not None else None,
                english_preset_persona=english.persona if english is not None else None,
                fallback=custom_persona(await self.config(), target.name),
            )
        if admin:
            return admin
        for row in await self._custom_fallback_stories(target, locale):
            if row.persona:
                return row.persona
        return custom_persona(await self.config(), target.name)

    async def life_stories(
        self,
        target: StoryTarget,
        locale: str | None = None,
    ) -> tuple[StoryItem, ...]:
        """Return the published life stories written for this account, oldest first.

        ``locale`` keeps only the stories written in that language; ``None``
        returns every language (her own look-ups: a story written while the
        person used another language is still hers).
        """
        rows = await self.repository.list_published_generated(target.ref)
        return tuple(
            _generated_item(row)
            for row in rows
            if (locale is None or row.locale == locale)
            and not row.fragment_key.startswith("g-pending-")
        )

    async def persona(self, target: StoryTarget, locale: str) -> tuple[str, bool]:
        """Return the persona in effect and whether it is the default."""
        story = await self._story(target, locale)
        if story is not None and story.persona:
            return story.persona, False
        return await self.default_persona(target, locale), True

    # --- agent reads -------------------------------------------------------

    async def active_companion(self, locale: StoryLocale) -> ActiveCompanion | None:
        """Return the enabled, active companion's persona, or ``None``.

        The active companion resolves as root's pin > the account's own choice
        (when allowed) > root's default for the account > the global default
        preset. A stale selection (deleted companion) falls through the same way.
        """
        preference = await self.companions.get_preference(self.user_id)
        if preference is not None and not preference.enabled:
            return None
        policy = await self.policy.load(self.user_id)
        enabled = await self.content.enabled_preset_ids()
        global_default = await self.content.global_default_preset_id()
        customs = [
            f"custom:{companion.id}"
            for companion in await self.companions.list_companions(self.user_id)
        ]
        choice = resolve_active_companion(
            user_selected=preference.selected if preference is not None else None,
            policy=policy,
            global_default=f"preset:{global_default}",
            enabled_presets=enabled,
            custom_refs=customs,
        )
        try:
            target = await self.resolve(choice.ref)
        except CompanionRefNotFoundError:
            return None
        persona, _default = await self.persona(target, locale)
        return ActiveCompanion(
            ref=target.ref,
            name=await self._display_name(target, locale),
            persona=persona,
            locale=locale,
        )

    async def bond(self, companion_ref: str) -> Bond:
        """Return the account's bond with one companion reference."""
        return _bond(await self.repository.get_bond(companion_ref))

    async def mark_story_moment(self, companion_ref: str, completed_runs: int) -> None:
        """Remember that a story moment was offered at ``completed_runs``."""
        await self.repository.set_last_story_run(companion_ref, completed_runs, utcnow())

    async def record_completed_run(self, companion_ref: str) -> Bond:
        """Count one completed run and remember when the two of them first met."""
        now = utcnow()
        model = await self.repository.increment_bond(companion_ref, now)
        if model.first_met_at is None:
            model.first_met_at = now
            await self.repository.flush()
        return _bond(model)

    # --- persona editing ---------------------------------------------------

    async def get_persona(self, companion_ref: str, locale: StoryLocale) -> CompanionPersonaSchema:
        target = await self.resolve(companion_ref)
        story = await self._story(target, locale)
        default = await self.default_persona(target, locale)
        override = story.persona if story is not None else None
        return CompanionPersonaSchema(
            companion_ref=target.ref,
            locale=locale,
            name=await self._display_name(target, locale),
            persona=override or default,
            is_default=not override,
            default_persona=default,
            updated_at=story.updated_at if story is not None and override else None,
        )

    async def update_persona(
        self,
        companion_ref: str,
        locale: StoryLocale,
        payload: CompanionPersonaUpdateSchema,
    ) -> CompanionPersonaSchema:
        target = await self.resolve(companion_ref)
        story = await self._ensure_story(target, locale)
        story.persona = payload.persona
        story.updated_at = utcnow()
        await self.repository.flush()
        return await self.get_persona(target.ref, locale)

    async def reset_persona(
        self,
        companion_ref: str,
        locale: StoryLocale,
    ) -> CompanionPersonaSchema:
        target = await self.resolve(companion_ref)
        story = await self._story(target, locale)
        if story is not None:
            story.persona = None
            story.updated_at = utcnow()
            await self._drop_if_empty(story)
        return await self.get_persona(target.ref, locale)

    # --- helpers -----------------------------------------------------------

    async def _ensure_story(self, target: StoryTarget, locale: str) -> CompanionStoryModel:
        story = await self._story(target, locale)
        if story is None:
            story = await self.repository.add_story(
                preset_id=target.preset_id,
                companion_id=target.companion_id,
                locale=locale,
                now=utcnow(),
            )
        return story

    async def _drop_if_empty(self, story: CompanionStoryModel) -> None:
        if story.persona is None:
            await self.repository.delete_story(story)
        else:
            await self.repository.flush()


__all__ = [
    "ActiveCompanion",
    "CompanionStoryService",
    "LoreWeight",
    "StoryTarget",
]
