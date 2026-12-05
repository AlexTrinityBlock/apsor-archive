"""Pure rules of the paper basket: references, restored names, and path math."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from app.module.knowledge.domain.path_domain import (
    MAX_PATH_LENGTH,
    parent_directory,
    path_segments,
)

# A folder entry is named ``F<entry id>`` to the agent; a deleted file (a file
# entry, or one file inside a deleted folder) by its plain file id.
FOLDER_REF_PREFIX = "F"
RESTORED_LABEL = "restored"
# How many "(restored N)" names a restore tries before giving up.
MAX_RESTORE_ATTEMPTS = 1000
# Page size of the basket lists.
TRASH_PAGE_SIZE = 50
TRASH_PAGE_MAX = 200
TRASH_SEARCH_LIMIT = 100
TRASH_QUERY_MAX_CHARS = 120


class InvalidTrashRefError(ValueError):
    """Raised when a basket reference is neither ``F<id>`` nor a file id."""


@dataclass(frozen=True)
class TrashRef:
    """A parsed basket reference: a folder entry id or a deleted file id."""

    kind: Literal["folder", "file"]
    id: int


def folder_ref(entry_id: int) -> str:
    """The agent-facing reference of a folder entry."""
    return f"{FOLDER_REF_PREFIX}{entry_id}"


def parse_trash_ref(raw: str | int) -> TrashRef:
    """Parse ``F7`` (folder entry 7) or ``123`` (deleted file 123)."""
    value = str(raw).strip()
    kind: Literal["folder", "file"] = "file"
    if value[:1] in {FOLDER_REF_PREFIX, FOLDER_REF_PREFIX.lower()}:
        kind = "folder"
        value = value[1:]
    if not value.isdigit() or int(value) < 1:
        raise InvalidTrashRefError(
            "An id is a deleted file id such as 123 or a deleted folder id such as F7."
        )
    return TrashRef(kind=kind, id=int(value))


def restored_name(name: str, attempt: int, *, suffix: str = "", max_length: int = 0) -> str:
    """Return ``name (restored).ext``, then ``name (restored 2).ext``, ...

    ``suffix`` is the part that must stay at the end (a file's extension); a
    folder passes none. With ``max_length`` the stem is shortened so the name
    fits; an empty string means no stem is left to shorten. The label stays
    English: names are archive content.
    """
    label = RESTORED_LABEL if attempt <= 1 else f"{RESTORED_LABEL} {attempt}"
    stem, tail = name, ""
    if suffix and name.lower().endswith(suffix.lower()) and len(name) > len(suffix):
        stem, tail = name[: len(name) - len(suffix)], name[len(name) - len(suffix) :]
    marker = f" ({label})"
    if max_length > 0:
        room = max_length - len(marker) - len(tail)
        if room < 1:
            return ""
        stem = stem[:room].rstrip() or stem[:room]
    return f"{stem}{marker}{tail}"


def join_path(directory: str, name: str) -> str:
    """Join a canonical directory and one segment."""
    return f"/{name}" if directory == "/" else f"{directory}/{name}"


def restore_candidates(path: str, *, suffix: str = "") -> Iterator[str]:
    """Yield the original path, then each "(restored N)" path in the same folder.

    A renamed candidate never exceeds the path limit: the stem is shortened
    to fit, and the candidates stop when even one character of it cannot.
    """
    yield path
    parent = parent_directory(path)
    name = path_segments(path)[-1]
    budget = MAX_PATH_LENGTH - len(join_path(parent, ""))
    for attempt in range(1, MAX_RESTORE_ATTEMPTS + 1):
        candidate = restored_name(name, attempt, suffix=suffix, max_length=budget)
        if not candidate:
            return
        yield join_path(parent, candidate)


def relative_to(root: str, path: str) -> str:
    """Return ``path`` relative to ``root`` as ``/sub/file``; the root itself is ``/``."""
    if path == root:
        return "/"
    prefix = directory_prefix(root)
    if not path.startswith(prefix):
        raise ValueError(f"{path} is not under {root}.")
    return "/" + path[len(prefix) :]


def rebase(path: str, old_root: str, new_root: str) -> str:
    """Move ``path`` from below ``old_root`` to the same place below ``new_root``."""
    relative = relative_to(old_root, path)
    if relative == "/":
        return new_root
    return new_root + relative if new_root != "/" else relative


def directory_prefix(directory: str) -> str:
    """``/`` stays ``/``; any other directory gets a trailing slash."""
    return "/" if directory == "/" else f"{directory.rstrip('/')}/"


def is_under(path: str, directory: str) -> bool:
    """Whether ``path`` lies strictly below ``directory``."""
    return path != directory and path.startswith(directory_prefix(directory))


def child_segment(directory: str, path: str) -> str | None:
    """The first segment of ``path`` below ``directory``, or None when not below it."""
    if not is_under(path, directory):
        return None
    return path[len(directory_prefix(directory)) :].split("/", 1)[0]


def escape_like(value: str) -> str:
    """Escape LIKE wildcards so a name query matches literally (escape char ``\\``)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def normalize_trash_query(raw: str) -> str:
    """Trim and bound a basket name query."""
    value = " ".join(raw.split())
    if not value:
        raise ValueError("A search needs at least one character.")
    if len(value) > TRASH_QUERY_MAX_CHARS:
        raise ValueError(f"A search may be at most {TRASH_QUERY_MAX_CHARS} characters.")
    return value
