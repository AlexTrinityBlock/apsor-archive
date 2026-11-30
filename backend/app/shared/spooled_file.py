"""Spool a byte stream to a private temporary file for whole-file parsers.

PDF, Office, spreadsheet, and image libraries need random access to the whole
document. Instead of collecting a stored original into one ``bytes`` buffer,
callers stream it chunk by chunk into a temporary file and hand the parser the
file path (or an open file object). Memory then holds one chunk plus whatever
the parser itself decodes, not the complete original.

``BinarySource`` is the input type for those parsers: either a path to a
spooled file or an in-memory buffer for the few callers that already hold
small bytes (direct text, embedded previews, tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

from app.shared.byte_stream import STREAM_CHUNK_BYTES, StreamHasher, limit_stream

BinarySource = bytes | Path

_TEMP_PREFIX = "apsor-spool-"


@dataclass(frozen=True)
class SpooledFile:
    """A completed spool: the temporary path plus the streamed size and SHA-256."""

    path: Path
    size: int
    sha256: str


def open_binary(source: BinarySource) -> BinaryIO:
    """Open a source for reading; the caller closes the returned file."""
    if isinstance(source, bytes):
        return BytesIO(source)
    return source.open("rb")


def seekable_input(source: BinarySource) -> BytesIO | Path:
    """Return what ``zipfile``/Pillow accept directly: a buffer or a path.

    With a path the library opens (and closes) the file itself and seeks in
    it, so only the members or pixels it decodes enter memory.
    """
    if isinstance(source, bytes):
        return BytesIO(source)
    return source


def read_binary(source: BinarySource) -> bytes:
    """Materialize a source for the parsers that genuinely require ``bytes``."""
    if isinstance(source, bytes):
        return source
    return source.read_bytes()


def source_size(source: BinarySource) -> int:
    """Size in bytes without reading a spooled file."""
    if isinstance(source, bytes):
        return len(source)
    return source.stat().st_size


def native_source(source: BinarySource) -> bytes | str:
    """Return a value native libraries (PDFium) open directly: bytes or a path."""
    if isinstance(source, bytes):
        return source
    return str(source)


@asynccontextmanager
async def spool_stream(
    chunks: AsyncIterator[bytes],
    *,
    suffix: str = "",
    limit: int | None = None,
) -> AsyncIterator[SpooledFile]:
    """Write ``chunks`` to an owner-only temporary file and yield it.

    Writes run in a worker thread one chunk at a time. With ``limit``, the
    write fails with ``StreamLimitExceeded`` as soon as the stream passes the
    budget. The file is removed when the context exits, including on any
    error or cancellation, so a parser failure never leaves bytes on disk.
    ``suffix`` keeps the original extension for libraries that sniff it.
    """
    source = limit_stream(chunks, limit) if limit is not None else chunks
    descriptor, name = await asyncio.to_thread(
        tempfile.mkstemp,
        prefix=_TEMP_PREFIX,
        suffix=suffix,
    )
    path = Path(name)
    try:
        hasher = StreamHasher()
        handle = os.fdopen(descriptor, "wb")
        try:
            async for chunk in source:
                if not chunk:
                    continue
                hasher.update(chunk)
                await asyncio.to_thread(handle.write, chunk)
        finally:
            await asyncio.to_thread(handle.close)
        yield SpooledFile(path=path, size=hasher.size, sha256=hasher.hexdigest())
    finally:
        with contextlib.suppress(FileNotFoundError):
            await asyncio.to_thread(path.unlink)


async def file_chunks(path: Path, chunk_bytes: int = STREAM_CHUNK_BYTES) -> AsyncIterator[bytes]:
    """Read a local file lazily as a chunk stream (for ``save_stream``)."""
    handle = await asyncio.to_thread(path.open, "rb")
    try:
        while True:
            chunk = await asyncio.to_thread(handle.read, chunk_bytes)
            if not chunk:
                return
            yield chunk
    finally:
        await asyncio.to_thread(handle.close)


async def bounded_chunks(
    read: Callable[[int], Awaitable[bytes]],
    limit: int,
    chunk_bytes: int = STREAM_CHUNK_BYTES,
) -> AsyncIterator[bytes]:
    """Read an upload in bounded chunks, never past ``limit + 1`` bytes.

    Reading one byte past the limit lets the consumer tell "exactly at the
    limit" from "too large" without buffering the body; an oversized upload
    therefore reports ``limit + 1`` as its size.
    """
    remaining = limit + 1
    while remaining > 0:
        chunk = await read(min(chunk_bytes, remaining))
        if not chunk:
            return
        remaining -= len(chunk)
        yield chunk


__all__ = [
    "BinarySource",
    "SpooledFile",
    "bounded_chunks",
    "file_chunks",
    "native_source",
    "open_binary",
    "read_binary",
    "seekable_input",
    "source_size",
    "spool_stream",
]
