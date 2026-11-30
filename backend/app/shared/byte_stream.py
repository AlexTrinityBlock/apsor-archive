"""Framework-free types for streaming stored file bytes.

Storage adapters (infrastructure) produce these values and services and
routers consume them, so the types live in ``app.shared`` where every layer may
import them without crossing a slice or adapter boundary.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Final

# Unit of every streamed read and of each upload read from the request body.
STREAM_CHUNK_BYTES: Final[int] = 1024 * 1024


@dataclass(frozen=True)
class SavedObject:
    """The result of a completed streamed write."""

    key: str
    size: int
    sha256: str


class ByteStream:
    """An async iterator over one stored object, or one byte range of it.

    ``total_size`` is the size of the whole object; ``start`` and ``end`` are
    the inclusive offsets this stream yields (``end`` is ``start - 1`` for an
    empty object). Opening the stream already resolved the object, so a
    missing key fails before any response header is sent. Call ``aclose`` when
    the consumer stops early so the backend file or HTTP body is released.
    """

    def __init__(
        self,
        chunks: AsyncIterator[bytes],
        *,
        total_size: int,
        start: int = 0,
        end: int | None = None,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._chunks = chunks
        self.total_size = total_size
        self.start = start
        self.end = total_size - 1 if end is None else end
        self._on_close = on_close
        self._closed = False

    @property
    def content_length(self) -> int:
        return max(0, self.end - self.start + 1)

    def __aiter__(self) -> ByteStream:
        return self

    async def __anext__(self) -> bytes:
        try:
            return await self._chunks.__anext__()
        except StopAsyncIteration:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        """Release the underlying file or response body; idempotent."""
        if self._closed:
            return
        self._closed = True
        aclose = getattr(self._chunks, "aclose", None)
        try:
            if aclose is not None:
                await aclose()
        finally:
            if self._on_close is not None:
                await self._on_close()

    async def read_all(self) -> bytes:
        """Collect the remaining bytes; only for callers that need a buffer."""
        parts: list[bytes] = []
        try:
            async for chunk in self:
                parts.append(chunk)
        finally:
            await self.aclose()
        return b"".join(parts)


class StreamHasher:
    """Incremental size and SHA-256 of a streamed write."""

    def __init__(self) -> None:
        self._digest = hashlib.sha256()
        self.size = 0

    def update(self, chunk: bytes) -> None:
        self._digest.update(chunk)
        self.size += len(chunk)

    def hexdigest(self) -> str:
        return self._digest.hexdigest()

    def result(self, key: str) -> SavedObject:
        return SavedObject(key=key, size=self.size, sha256=self.hexdigest())


async def iterate_bytes(
    data: bytes,
    chunk_bytes: int = STREAM_CHUNK_BYTES,
) -> AsyncIterator[bytes]:
    """Present an in-memory buffer as a chunk stream."""
    view = memoryview(data)
    for offset in range(0, len(data), chunk_bytes):
        yield bytes(view[offset : offset + chunk_bytes])


def resolve_range(total: int, start: int | None, end: int | None) -> tuple[int, int]:
    """Clamp an inclusive byte range to an object of ``total`` bytes.

    ``None`` bounds mean "from the first byte" / "to the last byte". A range
    that starts past the object, or ends before it starts, is rejected.
    """
    first = 0 if start is None else start
    last = total - 1 if end is None else min(end, total - 1)
    if first < 0 or (total > 0 and first >= total) or (start is not None and last < first):
        raise ValueError("Requested byte range is outside the stored object.")
    return first, last


class StreamLimitExceeded(Exception):
    """Raised by ``limit_stream`` when a stream passes its byte budget."""

    def __init__(self, seen: int, limit: int) -> None:
        super().__init__(f"Stream exceeded the {limit}-byte limit.")
        self.seen = seen
        self.limit = limit


async def limit_stream(chunks: AsyncIterator[bytes], limit: int) -> AsyncIterator[bytes]:
    """Yield ``chunks`` unchanged, failing as soon as more than ``limit`` bytes pass.

    The chunk that crosses the limit is never yielded, so a storage writer
    consuming this stream aborts before it can persist an oversized object.
    """
    seen = 0
    async for chunk in chunks:
        seen += len(chunk)
        if seen > limit:
            raise StreamLimitExceeded(seen, limit)
        yield chunk
