"""Pure rules for root storage cleanup: options, cutoffs, and per-account counts.

Two actions exist. ``empty_basket`` permanently deletes paper basket entries
moved there at or before the cutoff, with every version of their files.
``prune_versions`` keeps each live file's current version plus its newest
``keep_versions`` historical versions and removes older historical versions
that were replaced at or before the cutoff. The cutoff is fixed when the
preview is computed (``as_of - older_than_days``), so the run removes exactly
what the preview counted, and anything that arrives later is kept.

Counts here are numbers only. Names, paths, and content never leave an
owner's session.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

CleanupAction = Literal["empty_basket", "prune_versions"]

MAX_OLDER_THAN_DAYS = 36500
MAX_KEEP_VERSIONS = 1000
# A preview older than this must be computed again before it can run.
PREVIEW_MAX_AGE = timedelta(hours=24)
# Allowed clock skew for a preview timestamp from the future.
PREVIEW_FUTURE_SKEW = timedelta(minutes=5)
# File versions removed per owner transaction.
VERSION_BATCH = 100


class InvalidCleanupOptionsError(ValueError):
    """Options that cannot describe a cleanup."""


class CleanupPreviewExpiredError(ValueError):
    """The preview timestamp is too old (or in the future) to run."""


@dataclass(frozen=True)
class CleanupOptions:
    """What a cleanup removes; ``user_id`` ``None`` means every account."""

    action: CleanupAction
    user_id: int | None
    older_than_days: int
    keep_versions: int
    as_of: datetime

    @property
    def cutoff(self) -> datetime:
        return cutoff_for(self.as_of, self.older_than_days)


@dataclass(frozen=True)
class CleanupCounts:
    """What one account holds for a cleanup: items, file rows, and their bytes.

    For ``empty_basket`` an item is a basket entry and ``files`` counts every
    version of every file in those entries. For ``prune_versions`` an item is
    one historical version, so ``items == files``.
    """

    items: int = 0
    files: int = 0
    bytes: int = 0

    def __add__(self, other: "CleanupCounts") -> "CleanupCounts":
        return CleanupCounts(
            items=self.items + other.items,
            files=self.files + other.files,
            bytes=self.bytes + other.bytes,
        )

    @property
    def empty(self) -> bool:
        return self.items == 0


def cutoff_for(as_of: datetime, older_than_days: int) -> datetime:
    return as_of - timedelta(days=older_than_days)


def build_options(
    *,
    action: str,
    user_id: int | None,
    older_than_days: int,
    keep_versions: int,
    as_of: datetime,
) -> CleanupOptions:
    """Validate raw options; ``keep_versions`` applies to version pruning only."""
    if action not in ("empty_basket", "prune_versions"):
        raise InvalidCleanupOptionsError("Unknown cleanup action.")
    if not 0 <= older_than_days <= MAX_OLDER_THAN_DAYS:
        raise InvalidCleanupOptionsError(
            f"older_than_days must be between 0 and {MAX_OLDER_THAN_DAYS}."
        )
    if not 0 <= keep_versions <= MAX_KEEP_VERSIONS:
        raise InvalidCleanupOptionsError(
            f"keep_versions must be between 0 and {MAX_KEEP_VERSIONS}."
        )
    if action == "empty_basket" and keep_versions != 0:
        raise InvalidCleanupOptionsError("keep_versions applies only to prune_versions.")
    if user_id is not None and user_id < 1:
        raise InvalidCleanupOptionsError("user_id must be a positive account id.")
    if as_of.tzinfo is None:
        raise InvalidCleanupOptionsError("as_of must carry a time zone.")
    return CleanupOptions(
        action=action,  # type: ignore[arg-type]
        user_id=user_id,
        older_than_days=older_than_days,
        keep_versions=keep_versions,
        as_of=as_of,
    )


def check_preview_fresh(as_of: datetime, now: datetime) -> None:
    """Refuse a run whose preview is stale or from the future."""
    if as_of > now + PREVIEW_FUTURE_SKEW or now - as_of > PREVIEW_MAX_AGE:
        raise CleanupPreviewExpiredError("The preview has expired; preview the cleanup again.")


def account_entry(user_id: int, username: str, counts: CleanupCounts) -> dict[str, Any]:
    """One per-account JSON row for the run's preview (counts only)."""
    return {
        "user_id": user_id,
        "username": username,
        "items": counts.items,
        "files": counts.files,
        "bytes": counts.bytes,
    }


def result_entry(
    user_id: int,
    username: str,
    counts: CleanupCounts,
    *,
    skipped: int,
    done: bool,
) -> dict[str, Any]:
    """One per-account JSON row for the run's results (counts only)."""
    return {**account_entry(user_id, username, counts), "skipped": skipped, "done": done}


def total_of(rows: Iterable[Mapping[str, Any]]) -> CleanupCounts:
    total = CleanupCounts()
    for row in rows:
        total = total + CleanupCounts(
            items=int(row.get("items", 0)),
            files=int(row.get("files", 0)),
            bytes=int(row.get("bytes", 0)),
        )
    return total


def batches(ids: list[int], size: int) -> list[list[int]]:
    step = max(1, size)
    return [ids[index : index + step] for index in range(0, len(ids), step)]


__all__ = [
    "MAX_KEEP_VERSIONS",
    "MAX_OLDER_THAN_DAYS",
    "PREVIEW_MAX_AGE",
    "VERSION_BATCH",
    "CleanupAction",
    "CleanupCounts",
    "CleanupOptions",
    "CleanupPreviewExpiredError",
    "InvalidCleanupOptionsError",
    "account_entry",
    "batches",
    "build_options",
    "check_preview_fresh",
    "cutoff_for",
    "result_entry",
    "total_of",
]
