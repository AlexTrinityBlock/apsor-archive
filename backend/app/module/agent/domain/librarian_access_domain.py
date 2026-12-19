"""Which of the librarian's library changes wait for the person's approval.

Each account chooses, per kind of change, between automatic (the default and
the behaviour before the switches existed) and asking first. The tools are
always offered either way; asking reuses the ordinary approval flow.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

Capability = Literal["write", "move", "trash"]

# The tools whose calls change the owner's File Library. ``download_url``
# writes a new file, so the writing switch governs it like ``text_edit``.
FILE_CHANGE_TOOLS = frozenset({"text_edit", "move_file_directory", "trash", "download_url"})
# The trash actions that change the library; list and search never ask.
TRASH_CHANGING_ACTIONS = frozenset({"delete", "restore"})


@dataclass(frozen=True)
class LibrarianAccess:
    """The account's three switches; ``True`` means ask before that change."""

    ask_before_write: bool = False
    ask_before_move: bool = False
    ask_before_trash: bool = False

    def asks(self, capability: Capability) -> bool:
        if capability == "write":
            return self.ask_before_write
        if capability == "move":
            return self.ask_before_move
        return self.ask_before_trash


def file_change_capability(name: str, arguments: Mapping[str, Any]) -> Capability | None:
    """The switch that governs one tool call, or ``None`` for a call that never asks."""
    if name in {"text_edit", "download_url"}:
        return "write"
    if name == "move_file_directory":
        return "move"
    if name == "trash" and arguments.get("action") in TRASH_CHANGING_ACTIONS:
        return "trash"
    return None
