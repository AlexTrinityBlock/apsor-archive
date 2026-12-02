"""Request and response schemas for companion personas and lore."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.module.companion.domain.story_domain import (
    PERSONA_MAX_CHARS,
)

StoryLocaleField = Literal["en", "zh-TW", "zh-CN"]
# How much a memory means to the librarian (metadata, never a lock).
LoreWeightField = Literal["everyday", "past", "heart"]


class CompanionPersonaSchema(BaseModel):
    """The persona a companion speaks with in this account and locale."""

    companion_ref: str
    locale: StoryLocaleField
    name: str
    persona: str
    is_default: bool = Field(description="True when no account override exists.")
    default_persona: str
    updated_at: datetime | None = None


class CompanionPersonaUpdateSchema(BaseModel):
    """Replace this account's persona for one companion and locale."""

    model_config = ConfigDict(extra="forbid")

    persona: str = Field(min_length=1, max_length=PERSONA_MAX_CHARS)

    @field_validator("persona")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("persona must not be blank")
        return stripped


__all__ = [
    "CompanionPersonaSchema",
    "CompanionPersonaUpdateSchema",
    "LoreWeightField",
    "StoryLocaleField",
]
