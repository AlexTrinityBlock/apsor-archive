"""Root storage cleanup: the durable run ledger (root-only) and owner notices (private).

``storage_cleanup_run`` is one root-requested cleanup: empty paper baskets or
prune old file versions, for one account or all of them. It is the job the
worker drains and the append-mostly audit of who ran what, when, with which
options, and the per-account counts and bytes it removed. It never stores a
file name, a path, or content. Only a transaction carrying
``app.user_role = 'root'`` can read or write it.

``storage_cleanup_notice`` is one owner-only row per run and account, which
the worker accumulates in the affected account's own session in the same
transaction as each purge batch, so the paper basket page can say "An
administrator cleared N items on <date>" for everything that was removed.

``storage_cleanup_tombstone`` is one owner-only row per file version a prune
removed, written in that same transaction, so a link to it reads "cleaned up"
rather than a plain not-found.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.shared.time import utcnow

CLEANUP_EMPTY_BASKET = "empty_basket"
CLEANUP_PRUNE_VERSIONS = "prune_versions"
CLEANUP_ACTIONS = (CLEANUP_EMPTY_BASKET, CLEANUP_PRUNE_VERSIONS)

CLEANUP_QUEUED = "queued"
CLEANUP_RUNNING = "running"
CLEANUP_COMPLETED = "completed"
CLEANUP_FAILED = "failed"
CLEANUP_STATUSES = (CLEANUP_QUEUED, CLEANUP_RUNNING, CLEANUP_COMPLETED, CLEANUP_FAILED)
CLEANUP_ACTIVE_STATUSES = (CLEANUP_QUEUED, CLEANUP_RUNNING)
# A run whose worker vanished this many times is failed, not requeued again.
CLEANUP_MAX_ATTEMPTS = 3


class StorageCleanupRunModel(Base):
    """One root-requested cleanup and its audit record."""

    __tablename__ = "storage_cleanup_run"
    __table_args__ = (
        CheckConstraint(
            "action IN ('empty_basket', 'prune_versions')",
            name="action_valid",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "older_than_days BETWEEN 0 AND 36500",
            name="older_than_days_range",
        ),
        CheckConstraint("keep_versions BETWEEN 0 AND 1000", name="keep_versions_range"),
        CheckConstraint(
            "action = 'prune_versions' OR keep_versions = 0",
            name="keep_versions_prune_only",
        ),
        CheckConstraint(
            "accounts_total >= 0 AND accounts_done >= 0 AND items_deleted >= 0 "
            "AND files_deleted >= 0 AND bytes_deleted >= 0 AND items_skipped >= 0 "
            "AND attempts >= 0",
            name="counters_non_negative",
        ),
        # One queued or running cleanup at a time.
        Index(
            "uq_storage_cleanup_run_active",
            text("(status IN ('queued', 'running'))"),
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_storage_cleanup_run_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    requested_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="SET NULL",
            name="fk_storage_cleanup_run_requested_by_user_id_app_user",
        ),
        nullable=True,
    )
    requested_by_username: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    # NULL means every account.
    target_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="SET NULL",
            name="fk_storage_cleanup_run_target_user_id_app_user",
        ),
        nullable=True,
    )
    older_than_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    keep_versions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # The moment the preview was computed; the cutoff is ``as_of - older_than_days``.
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cutoff_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=CLEANUP_QUEUED)
    # Per-account counts only: user_id, username, items, files, bytes (and, in
    # results, skipped and done). Never names, paths, or content.
    preview: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    results: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # The entry ids (empty_basket) or file ids (prune_versions) counted when the
    # run started, keyed by account id as a string. The worker removes only
    # these, so a run never removes more than it showed.
    targets: Mapped[dict[str, list[int]]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    accounts_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accounts_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_deleted: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    files_deleted: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    bytes_deleted: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("now()"),
    )


class StorageCleanupNoticeModel(Base):
    """What an administrator's cleanup removed from one account, for its owner."""

    __tablename__ = "storage_cleanup_notice"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_storage_cleanup_notice_id_user_id"),
        CheckConstraint(
            "action IN ('empty_basket', 'prune_versions')",
            name="action_valid",
        ),
        CheckConstraint(
            "items >= 0 AND files >= 0 AND bytes >= 0",
            name="counts_non_negative",
        ),
        Index("ix_storage_cleanup_notice_user_id_id", "user_id", "id"),
        # One notice per run and account, accumulated across purge batches.
        Index(
            "uq_storage_cleanup_notice_run_user",
            "run_id",
            "user_id",
            unique=True,
            postgresql_where=text("run_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_storage_cleanup_notice_user_id_app_user",
        ),
        nullable=False,
    )
    run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "storage_cleanup_run.id",
            ondelete="SET NULL",
            name="fk_storage_cleanup_notice_run_id_storage_cleanup_run",
        ),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    files: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StorageCleanupTombstoneModel(Base):
    """A file version a storage cleanup removed, so its old links say so."""

    __tablename__ = "storage_cleanup_tombstone"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "app_user.id",
            ondelete="RESTRICT",
            name="fk_storage_cleanup_tombstone_user_id_app_user",
        ),
        primary_key=True,
    )
    file_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "storage_cleanup_run.id",
            ondelete="SET NULL",
            name="fk_storage_cleanup_tombstone_run_id_storage_cleanup_run",
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


__all__ = [
    "CLEANUP_ACTIONS",
    "CLEANUP_ACTIVE_STATUSES",
    "CLEANUP_COMPLETED",
    "CLEANUP_EMPTY_BASKET",
    "CLEANUP_FAILED",
    "CLEANUP_MAX_ATTEMPTS",
    "CLEANUP_PRUNE_VERSIONS",
    "CLEANUP_QUEUED",
    "CLEANUP_RUNNING",
    "CLEANUP_STATUSES",
    "StorageCleanupNoticeModel",
    "StorageCleanupRunModel",
    "StorageCleanupTombstoneModel",
]
