"""Consumer-owned port for the pictures the agent's HTML mail embeds (archive-tools-v48).

Wired in ``dependencies.py``. Each method reads in its own short owner-scoped
session and returns the source bytes after the session is closed, so no
database connection is held while a picture is compressed or mail is sent.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class MailImageSource:
    """One picture's original bytes, the name it is sent under, and its card identity.

    ``svg`` marks a drawing to rasterize first. ``card`` names the source for
    the approval card (file id and name, or which avatar); it never holds bytes.
    ``fallback_name`` set (with empty ``data``) means there is no picture: the
    img element is replaced by that name as text (archive-tools-v49).
    """

    data: bytes
    file_name: str
    svg: bool = False
    card: Mapping[str, object] = field(default_factory=dict)
    fallback_name: str | None = None


class MailImageSourceProtocol(Protocol):
    async def library_image(self, file_id: int) -> MailImageSource:
        """The person's own image file; any other id raises ``MailImageError``.

        Only the account's own current, non-deleted files are read (another
        account's file and a shared-with-me file are not found), and a file
        that is not an image is refused.
        """
        ...

    async def avatar(self, conversation_id: int | None) -> MailImageSource:
        """The portrait of whoever speaks in the conversation now.

        The speaking librarian's own portrait; the archive's default avatar
        for the plain assistant (or without a conversation).
        """
        ...

    async def user_avatar(self) -> MailImageSource:
        """The person's own profile picture (archive-tools-v49).

        Only the run owner's own avatar is read. An account without one
        returns its display name (else its username) as ``fallback_name``.
        """
        ...


__all__ = ["MailImageSource", "MailImageSourceProtocol"]
