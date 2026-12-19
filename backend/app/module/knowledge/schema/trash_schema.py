"""Schemas for the paper basket (deleted files and folders)."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.module.knowledge.domain.trash_domain import TRASH_BATCH_MAX

TrashKind = Literal["file", "folder"]
TrashDeletedBy = Literal["user", "agent"]
TrashView = Literal["location", "recent", "table"]
TrashSort = Literal["deleted_at", "name", "original_location", "size", "type", "modified_at"]
TrashOrder = Literal["asc", "desc"]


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
    modified_at: datetime = Field(
        description=(
            "Date modified as the File Library showed it before the deletion; for a "
            "folder, the newest of its files. Entries deleted before this was recorded "
            "carry an approximation (the deleted version's creation time)."
        )
    )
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
    mime_type: str | None = Field(default=None, description="File entries only.")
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
    newest_deleted_at: datetime | None = Field(
        default=None,
        description=(
            "When the newest entry was deleted; pass it with the entry count to "
            "emptyTrash so later arrivals are kept."
        ),
    )


class TrashListSchema(BaseModel):
    """One page of the basket: by original location, newest first, or a sorted table."""

    model_config = ConfigDict(frozen=True)

    view: TrashView
    location: str
    locations: list[TrashLocationSchema]
    entries: list[TrashEntrySchema]
    next_cursor: int | None = Field(
        default=None,
        description="The next page of the location and recent views (pass it as cursor).",
    )
    next_table_cursor: str | None = Field(
        default=None,
        description=(
            "The next page of the table view: pass it back unchanged as table_cursor "
            "with the same sort and order."
        ),
    )
    sort: TrashSort | None = Field(default=None, description="The table view's sort.")
    order: TrashOrder | None = Field(default=None, description="The table view's order.")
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
    files_truncated: bool = Field(
        default=False,
        description="More files sit at this level than are listed (500 per level).",
    )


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
    files_truncated: bool = False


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
    renamed: bool = Field(
        description=(
            "A file's original path was taken, so a new name was used. A folder is "
            "merged into an existing folder at its path; then this says whether any "
            "of its files had to be renamed."
        )
    )
    renamed_files: int = Field(
        default=0,
        description="How many restored files came back under a '(restored)' name.",
    )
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
    # Internal (the agent's approval check); not part of an HTTP response.
    fingerprint: str = ""


class TrashEmptySchema(BaseModel):
    """Empty the basket as the person saw it when the confirmation opened."""

    model_config = ConfigDict(extra="forbid")

    deleted_through: datetime = Field(
        description=(
            "Only entries deleted at or before this time are deleted forever "
            "(totals.newest_deleted_at when the confirmation opened)."
        ),
    )
    expected_entries: int = Field(
        ge=0,
        description=(
            "The entry count the person confirmed (totals.entries). When more "
            "entries match, the basket changed and nothing is deleted "
            "(409 trash_changed)."
        ),
    )


class TrashPurgeResultSchema(BaseModel):
    """What a permanent delete removed."""

    model_config = ConfigDict(frozen=True)

    deleted_entries: int
    deleted_files: int = Field(description="File rows removed, every stored version included.")
    remaining_entries: int = Field(description="Entries still in the basket afterwards.")


class TrashBatchSchema(BaseModel):
    """Basket entries to restore or delete forever in one call."""

    model_config = ConfigDict(extra="forbid")

    entry_ids: list[Annotated[int, Field(ge=1)]] = Field(
        min_length=1,
        max_length=TRASH_BATCH_MAX,
        description=f"1 to {TRASH_BATCH_MAX} entry ids; a repeated id is handled once.",
    )


class TrashBatchRestoreItemSchema(BaseModel):
    """What happened to one entry of a batch restore."""

    model_config = ConfigDict(frozen=True)

    id: int
    status: Literal["restored", "renamed", "missing", "failed"] = Field(
        description=(
            "renamed: something came back under a '(restored)' name; missing: not in "
            "this basket; failed: the entry stays in the basket."
        )
    )
    path: str | None = Field(default=None, description="Where it was restored.")
    renamed_count: int | None = Field(
        default=None,
        description="Files that came back under a '(restored)' name.",
    )
    error: str | None = Field(default=None, description="Error code when missing or failed.")


class TrashBatchRestoreResultSchema(BaseModel):
    """Per-entry results of a batch restore, in request order."""

    model_config = ConfigDict(frozen=True)

    results: list[TrashBatchRestoreItemSchema]
    restored: int = Field(description="Entries restored (with or without new names).")


class TrashBatchPurgeItemSchema(BaseModel):
    """What happened to one entry of a batch permanent delete."""

    model_config = ConfigDict(frozen=True)

    id: int
    status: Literal["deleted", "missing", "failed"] = Field(
        description="missing: not in this basket; failed: the entry stays in the basket."
    )
    deleted_files: int | None = Field(
        default=None,
        description="File rows removed for this entry, every stored version included.",
    )
    error: str | None = Field(default=None, description="Error code when missing or failed.")


class TrashBatchPurgeResultSchema(BaseModel):
    """Per-entry results of a batch permanent delete, in request order."""

    model_config = ConfigDict(frozen=True)

    results: list[TrashBatchPurgeItemSchema]
    deleted_entries: int
    deleted_files: int = Field(description="File rows removed, every stored version included.")
    remaining_entries: int = Field(description="Entries still in the basket afterwards.")
