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


@dataclass(frozen=True)
class SharedLocation:
    """Where a shared file sits, as its recipient may see it.

    ``share_name`` is the shared file's or shared folder's own name; ``path``
    is relative to the shared root (``/name.md`` for a file share);
    ``display_path`` is ``/<share_name><path>`` for a folder share and ``path``
    for a file share. None of them names the owner's parent folders.
    """

    share_name: str
    path: str
    display_path: str


def shared_location(
    *,
    item_kind: str,
    folder_path: str | None,
    raw_file_path: str,
    file_name: str,
) -> SharedLocation:
    """Map an owner file path into its recipient-visible location."""
    if item_kind == "file" or folder_path is None:
        path = f"/{file_name}"
        return SharedLocation(share_name=file_name, path=path, display_path=path)
    segments = path_segments(folder_path)
    root_name = segments[-1] if segments else ""
    relative = to_relative_path(folder_path, raw_file_path)
    return SharedLocation(
        share_name=root_name,
        path=relative,
        display_path=f"/{root_name}{relative}",
    )


def share_specificity(item_kind: str, folder_path: str | None, share_id: int) -> tuple[int, int]:
    """Sort key choosing the one share a hit is shown under (lowest first).

    A direct file share wins; otherwise the deepest folder share, so the
    shown path is the shortest one; ties go to the oldest share.
    """
    if item_kind == "file" or folder_path is None:
        return (-1_000_000, share_id)
    return (-len(path_segments(folder_path)), share_id)
