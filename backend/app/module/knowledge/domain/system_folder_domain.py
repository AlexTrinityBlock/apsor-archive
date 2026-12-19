"""Pure rules for the account's system folders.

Each account has at most one folder per system role (``folder.system_role``):
``chat_upload`` holds the files uploaded from the chat composer and
``downloads`` the agent's URL downloads. A system folder is found by its role,
never by its name. It always sits at the root under its canonical,
untranslated path (the interface shows a localized label for the role). It is
created on demand and it is locked: it can never be renamed, moved, or
deleted, while everything inside it stays manageable and anything may be
moved into it.
"""

from collections.abc import Iterable

from app.module.knowledge.exception.domain_error import SystemFolderLockedError

FOLDER_ROLE_CHAT_UPLOAD = "chat_upload"
FOLDER_ROLE_DOWNLOADS = "downloads"

# The canonical root path of each system role.
SYSTEM_FOLDER_PATHS: dict[str, str] = {
    FOLDER_ROLE_CHAT_UPLOAD: "/Chat uploads",
    FOLDER_ROLE_DOWNLOADS: "/Downloads",
}


def system_folder_path(role: str) -> str:
    """The canonical root path of ``role`` (a ``KeyError`` for an unknown role)."""
    return SYSTEM_FOLDER_PATHS[role]


def refuse_system_folders(folders: Iterable[tuple[str, str | None]]) -> None:
    """Refuse a rename, move, or delete that covers a system folder itself.

    ``folders`` are ``(path, system_role)`` pairs of every folder the change
    would rename, move, or remove.
    """
    locked = sorted(path for path, role in folders if role is not None)
    if locked:
        raise SystemFolderLockedError(locked[0])


__all__ = [
    "FOLDER_ROLE_CHAT_UPLOAD",
    "FOLDER_ROLE_DOWNLOADS",
    "SYSTEM_FOLDER_PATHS",
    "refuse_system_folders",
    "system_folder_path",
]
