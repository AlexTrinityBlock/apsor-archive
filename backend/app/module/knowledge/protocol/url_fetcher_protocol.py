"""Port for the guarded HTTP fetch behind URL downloads.

The implementation (``app.infrastructure.net.url_fetcher``) resolves every
host once, refuses non-public addresses, pins the connection to the vetted
address, follows at most a few redirects by hand (each hop vetted again, never
https to http), and ignores proxy settings. Failures are raised as the
knowledge slice's ``UrlDownload*Error`` types.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class UrlResponseHead:
    """What a successful response says before its body is read."""

    final_url: str
    status_code: int
    # ``None`` when the server did not send a usable Content-Length.
    content_length: int | None
    content_type: str | None
    content_disposition: str | None


class UrlBodyProtocol(Protocol):
    """An open response: its head, and its body as bounded chunks."""

    @property
    def head(self) -> UrlResponseHead: ...

    def chunks(self) -> AsyncIterator[bytes]:
        """The body, chunk by chunk; an idle read past the timeout raises."""
        ...


class UrlFetcherProtocol(Protocol):
    def open(self, url: str) -> AbstractAsyncContextManager[UrlBodyProtocol]:
        """Connect, follow redirects, and yield the final 2xx response."""
        ...


__all__ = ["UrlBodyProtocol", "UrlFetcherProtocol", "UrlResponseHead"]
