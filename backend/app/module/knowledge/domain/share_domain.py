"""Pure rules for read-only shares and folder downloads.

A recipient never sees the owner's absolute archive paths. A folder share is
browsed through paths relative to the shared folder (``/`` is the shared folder
itself), so the names of the owner's parent folders never leave the server.
"""

from dataclasses import dataclass

from app.module.knowledge.domain.path_domain import (
    InvalidPathValueError,
    normalize_directory_path,
    path_segments,
)

# One item may be shared with at most this many accounts.
MAX_SHARES_PER_ITEM = 100

# Bounds for a streamed folder ZIP download (owner or recipient).
FOLDER_DOWNLOAD_MAX_FILES = 2000
FOLDER_DOWNLOAD_MAX_BYTES = 1024 * 1024 * 1024

# Bounds for copying a shared folder into the recipient's own archive. Each
# file becomes one durable ingestion job in the recipient's archive.
SHARED_COPY_MAX_FILES = 200
SHARED_COPY_MAX_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class AccountRef:
    """The minimal public identity of an account: never an email or a role."""

    user_id: int
    username: str
    display_name: str | None


def to_owner_path(share_root: str, relative: str) -> str:
    """Map a recipient-relative directory path into the owner's archive."""
    normalized = normalize_directory_path(relative)
    if normalized == "/":
        return share_root
    return f"{share_root.rstrip('/')}{normalized}"


def to_relative_path(share_root: str, owner_path: str) -> str:
    """Map an owner path inside a shared folder back to a recipient-relative path."""
    if owner_path == share_root:
        return "/"
    prefix = f"{share_root.rstrip('/')}/"
    if not owner_path.startswith(prefix):
        raise InvalidPathValueError("The path is outside the shared folder.")
    return "/" + owner_path[len(prefix) :]


def relative_depth(share_root: str, owner_path: str) -> int:
    """Depth below the shared root (the root itself is depth 0)."""
    return len(path_segments(owner_path)) - len(path_segments(share_root))


def archive_member_name(root: str, owner_path: str, root_name: str) -> str:
    """ZIP member name for a path under ``root``, prefixed by the root's own name.

    Paths are canonical archive paths (no ``.``/``..`` segments, no backslashes),
    so a member can never escape the extraction directory.
    """
    if owner_path == root:
        return root_name
    prefix = "/" if root == "/" else f"{root.rstrip('/')}/"
    if not owner_path.startswith(prefix):
        raise InvalidPathValueError("The path is outside the downloaded folder.")
    return f"{root_name}/{owner_path[len(prefix) :]}"
