"""HTTP adapters for companion personas (the story editor).

The lore editor is retired: the librarians' story is the global story
memories that only root edits, and each account's own agent memories are read
and edited through the memory API (``subject=agent``).

``companion_ref`` is ``preset:<id>`` or ``custom:<id>``. Every route takes a
``locale`` query (``en``, ``zh-TW``, ``zh-CN``); edits are copy-on-write per
locale and reset restores that locale's default. These routes are registered
before the ``/{companion_id}`` routes so the literal ``stories`` segment never
reaches the integer path parameter.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from app.module.companion.dependencies import get_companion_story_service
from app.module.companion.schema.companion_story_schema import (
    CompanionPersonaSchema,
    CompanionPersonaUpdateSchema,
    StoryLocaleField,
)
from app.module.companion.service.companion_story_service import CompanionStoryService

router = APIRouter(prefix="/companions/stories", tags=["companions"])

Service = Annotated[CompanionStoryService, Depends(get_companion_story_service)]
Locale = Annotated[StoryLocaleField, Query(description="Story language to read or edit.")]
CompanionRef = Annotated[
    str,
    Path(max_length=64, description="preset:<id> or custom:<id>"),
]


@router.get(
    "/{companion_ref}/persona",
    response_model=CompanionPersonaSchema,
    operation_id="getCompanionPersona",
)
async def get_companion_persona(
    companion_ref: CompanionRef,
    service: Service,
    locale: Locale = "en",
) -> CompanionPersonaSchema:
    """Return the persona in effect for this account and locale."""
    return await service.get_persona(companion_ref, locale)


@router.put(
    "/{companion_ref}/persona",
    response_model=CompanionPersonaSchema,
    operation_id="updateCompanionPersona",
)
async def update_companion_persona(
    companion_ref: CompanionRef,
    payload: CompanionPersonaUpdateSchema,
    service: Service,
    locale: Locale = "en",
) -> CompanionPersonaSchema:
    """Replace this account's persona; it applies to new conversations."""
    return await service.update_persona(companion_ref, locale, payload)


@router.delete(
    "/{companion_ref}/persona",
    response_model=CompanionPersonaSchema,
    operation_id="resetCompanionPersona",
)
async def reset_companion_persona(
    companion_ref: CompanionRef,
    service: Service,
    locale: Locale = "en",
) -> CompanionPersonaSchema:
    """Drop this locale's persona override and return the default."""
    return await service.reset_persona(companion_ref, locale)


__all__ = ["router"]
