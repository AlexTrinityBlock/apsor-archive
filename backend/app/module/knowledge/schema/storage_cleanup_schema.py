"""Schemas for root storage cleanup and the owner's cleanup notices.

Every root-facing shape carries account identities and numbers only: never a
file name, a path, or content.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.module.knowledge.domain.storage_cleanup_domain import (
    MAX_KEEP_VERSIONS,
    MAX_OLDER_THAN_DAYS,
)

CleanupActionSchema = Literal["empty_basket", "prune_versions"]
CleanupRunStatus = Literal["queued", "running", "completed", "failed"]


class StorageAccountUsageSchema(BaseModel):
    """One account's reclaimable storage, as counts and bytes."""

    model_config = ConfigDict(frozen=True)

    user_id: int
    username: str
    display_name: str
    role: Literal["root", "user"]
    is_active: bool
    basket_entries: int
    basket_files: int = Field(description="Every version of every file in the basket entries.")
    basket_bytes: int
    old_versions: int = Field(
        description="Historical (non-current, not deleted) versions of live files."
    )
    old_version_bytes: int


class StorageUsageSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    accounts: list[StorageAccountUsageSchema]
    basket_entries: int
    basket_bytes: int
    old_versions: int
    old_version_bytes: int


class StorageCleanupOptionsSchema(BaseModel):
    """What to clean: one action, one account or every account."""

    model_config = ConfigDict(extra="forbid")

    action: CleanupActionSchema
    user_id: int | None = Field(default=None, ge=1, description="NULL means every account.")
    older_than_days: int = Field(default=0, ge=0, le=MAX_OLDER_THAN_DAYS)
    keep_versions: int = Field(
        default=0,
        ge=0,
        le=MAX_KEEP_VERSIONS,
        description="prune_versions only: historical versions kept per file.",
    )


class StorageCleanupPreviewRequestSchema(StorageCleanupOptionsSchema):
    as_of: datetime | None = Field(
        default=None,
        description="Recompute an earlier preview at the same moment; defaults to now.",
    )


class StorageCleanupAccountCountsSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: int
    username: str
    items: int
    files: int
    bytes: int


class StorageCleanupAccountResultSchema(StorageCleanupAccountCountsSchema):
    skipped: int = 0
    done: bool = False


class StorageCleanupPreviewSchema(BaseModel):
    """What a run with these options would remove, per account."""

    model_config = ConfigDict(frozen=True)

    action: CleanupActionSchema
    user_id: int | None
    older_than_days: int
    keep_versions: int
    as_of: datetime = Field(description="Pass back unchanged to run exactly this preview.")
    cutoff_at: datetime
    accounts: list[StorageCleanupAccountCountsSchema]
    items: int
    files: int
    bytes: int


class StorageCleanupRunRequestSchema(StorageCleanupOptionsSchema):
    """Run a previewed cleanup; requires the root password and a confirmation."""

    as_of: datetime
    expected_items: int = Field(
        ge=0,
        description="The preview's item total; a run that would remove more is refused.",
    )
    password: str = Field(min_length=1, max_length=1024)
    confirm: Literal[True]


class StorageCleanupRunSchema(BaseModel):
    """One cleanup run: its options, progress, and audit record."""

    model_config = ConfigDict(frozen=True)

    id: int
    action: CleanupActionSchema
    status: CleanupRunStatus
    target_user_id: int | None
    target_username: str | None
    older_than_days: int
    keep_versions: int
    as_of: datetime
    cutoff_at: datetime
    requested_by_user_id: int | None
    requested_by_username: str
    accounts_total: int
    accounts_done: int
    items_deleted: int
    files_deleted: int
    bytes_deleted: int
    items_skipped: int
    error_code: str | None
    preview: list[StorageCleanupAccountCountsSchema]
    results: list[StorageCleanupAccountResultSchema]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class StorageCleanupRunListSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    runs: list[StorageCleanupRunSchema]


class StorageCleanupNoticeSchema(BaseModel):
    """What an administrator's cleanup removed from this account."""

    model_config = ConfigDict(frozen=True)

    id: int
    action: CleanupActionSchema
    items: int
    files: int
    bytes: int
    created_at: datetime


class StorageCleanupNoticeListSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    notices: list[StorageCleanupNoticeSchema]
