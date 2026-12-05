"""Schemas for the paper basket (deleted files and folders)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TrashKind = Literal["file", "folder"]
TrashDeletedBy = Literal["user", "agent"]
TrashView = Literal["location", "recent"]


class TrashEntrySchema(BaseModel):
    """One item in the paper basket: a deleted file or a whole deleted folder."""

    model_config = ConfigDict(frozen=True)

    id: int
    ref: str = Field(
        description=(
            "The agent-facing reference: F<id> for a folder entry, the file id for a file."
        )
    )
    kind: TrashKind
    name: str
    original_path: str
    original_parent: str
    deleted_at: datetime
    deleted_by: TrashDeletedBy
    conversation_id: int | None = None
    conversation_title: str | None = Field(
        default=None,
        description="Title of the conversation the agent deleted it in, while it still exists.",
    )
    size_bytes: int
    file_count: int
    folder_count: int
    file_id: int | None = Field(default=None, description="File entries only.")
    mime_type: str | None = None
    version: int | None = None


class TrashLocationSchema(BaseModel):
    """A folder of original paths that holds basket entries below it (navigation only)."""

    model_config = ConfigDict(frozen=True)

    path: str
    name: str
    entry_count: int


class TrashTotalsSchema(BaseModel):
    """Whole-basket totals, never the sum of a loaded page."""

    model_config = ConfigDict(frozen=True)

    entries: int
    files: int
    size_bytes: int
    by_agent: int = Field(description="Entries the agent moved to the basket.")
    max_entry_id: int | None = Field(
        default=None,
        description="Newest entry id; pass it to emptyTrash so later arrivals are kept.",
    )


class TrashListSchema(BaseModel):
    """One page of the basket, by original location or newest first."""

    model_config = ConfigDict(frozen=True)

    view: TrashView
    location: str
    locations: list[TrashLocationSchema]
    entries: list[TrashEntrySchema]
    next_cursor: int | None = None
    totals: TrashTotalsSchema


class TrashInsideFolderSchema(BaseModel):
    """A subfolder inside a deleted folder entry."""

    model_config = ConfigDict(frozen=True)

    name: str
    path: str = Field(description="Path relative to the deleted folder, such as /raw.")
    original_path: str
    file_count: int


class TrashInsideFileSchema(BaseModel):
    """A file still inside a deleted folder entry."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    name: str
    path: str = Field(description="Path relative to the deleted folder, such as /raw/a.jpg.")
    original_path: str
    size_bytes: int
    mime_type: str
    version: int


class TrashEntryDetailSchema(BaseModel):
    """A deleted folder entry opened at one of its levels (or a file entry)."""

    model_config = ConfigDict(frozen=True)

    entry: TrashEntrySchema
    path: str = Field(description="The level shown, relative to the entry root ('/').")
    folders: list[TrashInsideFolderSchema]
    files: list[TrashInsideFileSchema]


class TrashSearchHitSchema(BaseModel):
    """A name match: a whole entry, or a file or folder inside a deleted folder."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["entry", "file", "folder"]
    entry: TrashEntrySchema
    name: str
    original_path: str
    file_id: int | None = None
    size_bytes: int | None = None
    mime_type: str | None = None
    path: str | None = Field(
        default=None,
        description="For a match inside a folder entry: its path relative to the entry.",
    )


class TrashSearchSchema(BaseModel):
    """Case-insensitive name matches in the basket."""

    model_config = ConfigDict(frozen=True)

    query: str
    path: str
    hits: list[TrashSearchHitSchema]
    truncated: bool


class TrashBrowseInsideSchema(BaseModel):
    """One deleted folder entry's contents at the browsed original path."""

    model_config = ConfigDict(frozen=True)

    entry: TrashEntrySchema
    path: str
    folders: list[TrashInsideFolderSchema]
    files: list[TrashInsideFileSchema]


class TrashBrowseSchema(BaseModel):
    """The basket at one original path, one level deep (the agent's ``list``)."""

    model_config = ConfigDict(frozen=True)

    path: str
    locations: list[TrashLocationSchema]
    entries: list[TrashEntrySchema]
    inside: list[TrashBrowseInsideSchema]
    truncated: bool
    totals: TrashTotalsSchema


class TrashRestoreResultSchema(BaseModel):
    """Where a restored file or folder landed."""

    model_config = ConfigDict(frozen=True)

    kind: TrashKind
    entry_id: int
    name: str
    original_path: str
    restored_path: str
    renamed: bool = Field(description="The original path was taken, so a new name was used.")
    folders_recreated: bool = Field(description="Missing parent folders were created again.")
    entry_removed: bool = Field(description="Nothing is left of the entry in the basket.")
    restored_files: int
    file_id: int | None = Field(default=None, description="The restored file, for a file.")


class TrashMoveResultSchema(BaseModel):
    """The entries one move to the basket created."""

    model_config = ConfigDict(frozen=True)

    entries: list[TrashEntrySchema]
    deleted_files: int
    deleted_folders: int


class TrashEmptySchema(BaseModel):
    """Empty the basket up to the newest entry the person saw."""

    model_config = ConfigDict(extra="forbid")

    up_to_entry_id: int = Field(
        ge=0,
        description=(
            "Only entries with an id at or below this one are deleted forever "
            "(totals.max_entry_id when the confirmation opened)."
        ),
    )


class TrashPurgeResultSchema(BaseModel):
    """What a permanent delete removed."""

    model_config = ConfigDict(frozen=True)

    deleted_entries: int
    deleted_files: int = Field(description="File rows removed, every stored version included.")
    remaining_entries: int = Field(description="Entries still in the basket afterwards.")
