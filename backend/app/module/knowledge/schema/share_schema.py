"""HTTP contracts for read-only shares and the shared-with-me browser."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.module.knowledge.schema.file_schema import FileChunksSchema

ShareItemKind = Literal["file", "folder"]
SharePermission = Literal["read"]


class ShareAccountSchema(BaseModel):
    """The minimal identity of the other party: never an email or a role."""

    model_config = ConfigDict(frozen=True)

    user_id: int
    username: str
    display_name: str | None


class ShareCreateSchema(BaseModel):
    """Share one current file (by id) or one folder (by path) with one account."""

    model_config = ConfigDict(extra="forbid")

    file_id: int | None = Field(default=None, ge=1)
    folder_path: str | None = Field(default=None, max_length=1024)
    recipient_user_id: int = Field(ge=1)

    @model_validator(mode="after")
    def _one_item(self) -> Self:
        if (self.file_id is None) == (self.folder_path is None):
            raise ValueError("Provide exactly one of file_id or folder_path.")
        return self


class ShareSchema(BaseModel):
    """One outgoing share as the owner sees it."""

    model_config = ConfigDict(frozen=True)

    id: int
    item_kind: ShareItemKind
    file_id: int | None
    folder_path: str | None
    permission: SharePermission
    recipient: ShareAccountSchema
    created_at: datetime


class ShareListSchema(BaseModel):
    """Every account one item is shared with."""

    model_config = ConfigDict(frozen=True)

    shares: list[ShareSchema]


class SharedFileSchema(BaseModel):
    """One file a recipient can see; ``path`` is relative to the shared root."""

    model_config = ConfigDict(frozen=True)

    file_id: int
    file_name: str
    path: str
    mime_type: str
    size_bytes: int
    has_original: bool
    update_time: datetime


class SharedDirectorySchema(BaseModel):
    """One folder inside a shared folder; ``path`` is relative to the shared root."""

    model_config = ConfigDict(frozen=True)

    path: str
    name: str
    depth: int


class SharedItemSchema(BaseModel):
    """One share addressed to the caller, with the item's current name."""

    model_config = ConfigDict(frozen=True)

    share_id: int
    item_kind: ShareItemKind
    name: str
    permission: SharePermission
    owner: ShareAccountSchema
    file: SharedFileSchema | None
    shared_at: datetime


class SharedItemListSchema(BaseModel):
    """Everything shared with the caller that is still available."""

    model_config = ConfigDict(frozen=True)

    items: list[SharedItemSchema]


class SharedListingSchema(BaseModel):
    """One directory inside a share, as the recipient browses it."""

    model_config = ConfigDict(frozen=True)

    share_id: int
    item_kind: ShareItemKind
    name: str
    owner: ShareAccountSchema
    path: str
    directories: list[SharedDirectorySchema]
    files: list[SharedFileSchema]


class SharedCopySchema(BaseModel):
    """Copy a shared file, or a folder inside a share, into the caller's archive.

    ``file_id`` copies one file; otherwise ``path`` (relative to the shared
    root, ``/`` for the shared folder itself) copies a folder subtree.
    ``target_path`` is the full destination path in the caller's own archive.
    """

    model_config = ConfigDict(extra="forbid")

    file_id: int | None = Field(default=None, ge=1)
    path: str | None = Field(default=None, max_length=1024)
    target_path: str = Field(max_length=1024)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.file_id is None) == (self.path is None):
            raise ValueError("Provide exactly one of file_id or path.")
        return self


class SharedCopyResultSchema(BaseModel):
    """Folders created and ingestion jobs queued in the caller's own archive."""

    model_config = ConfigDict(frozen=True)

    target_path: str
    folders_created: int
    job_ids: list[int]
    skipped_files: int


class SharedSearchOriginSchema(BaseModel):
    """Where a shared hit comes from: someone else's file, shared read-only.

    ``path`` is relative to the shared root (``/name.md`` for a shared file),
    the same path the Shared with me browser uses; the owner's own folders
    above the shared root are never named.
    """

    model_config = ConfigDict(frozen=True)

    share_id: int
    item_kind: ShareItemKind
    share_name: str
    path: str
    owner: ShareAccountSchema


class SharedFileChunksSchema(BaseModel):
    """A chunk window of a file shared with the caller (the agent's read_file).

    ``window.raw_file_path`` is the recipient-visible path
    ``/<shared name>/<path inside the share>``; ``window.verbatim`` is always
    false because a shared read returns the indexed chunk text only.
    """

    model_config = ConfigDict(frozen=True)

    window: FileChunksSchema
    shared: SharedSearchOriginSchema
