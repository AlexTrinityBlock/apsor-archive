"""Local filesystem storage for original uploads."""

import asyncio
import contextlib
import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO

from app.infrastructure.files.storage_errors import StorageRangeNotSatisfiableError
from app.shared.byte_stream import (
    STREAM_CHUNK_BYTES,
    ByteStream,
    SavedObject,
    StreamHasher,
    iterate_bytes,
    resolve_range,
)

# Match what a plain ``write_bytes`` produced under the usual 022 umask;
# ``mkstemp`` would otherwise leave the original owner-only (0600).
_FILE_MODE = 0o644


class LocalFileStorage:
    """Store bytes under a data directory using opaque relative keys.

    Every write goes to a temporary file in the destination directory and is
    renamed into place only after the last chunk, so a reader never sees a
    partial original and a failed or cancelled upload leaves nothing behind.
    """

    def __init__(self, root: Path, *, chunk_bytes: int = STREAM_CHUNK_BYTES) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._chunk_bytes = chunk_bytes

    def _resolve(self, key: str) -> Path:
        candidate = (self.root / key).resolve()
        if not candidate.is_relative_to(self.root):
            raise ValueError("Storage key escapes the data directory.")
        return candidate

    async def save(self, key: str, data: bytes) -> str:
        saved = await self.save_stream(key, iterate_bytes(data, self._chunk_bytes))
        return saved.key

    async def save_stream(self, key: str, chunks: AsyncIterator[bytes]) -> SavedObject:
        """Write chunks to a same-directory temp file, then rename atomically."""
        path = self._resolve(key)
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        handle, temp_name = await asyncio.to_thread(_open_temp, path)
        hasher = StreamHasher()
        try:
            async for chunk in chunks:
                if not chunk:
                    continue
                hasher.update(chunk)
                await asyncio.to_thread(handle.write, chunk)
            await asyncio.to_thread(_finish, handle)
            await asyncio.to_thread(os.replace, temp_name, path)
        except BaseException:
            # Includes cancellation (client disconnect) and size-limit errors.
            await asyncio.to_thread(_discard, handle, temp_name)
            raise
        return hasher.result(key)

    async def read(self, key: str) -> bytes:
        path = self._resolve(key)
        return await asyncio.to_thread(path.read_bytes)

    async def size(self, key: str) -> int:
        path = self._resolve(key)
        stat = await asyncio.to_thread(path.stat)
        return stat.st_size

    async def open_stream(
        self,
        key: str,
        *,
        start: int | None = None,
        end: int | None = None,
    ) -> ByteStream:
        """Open the file now (a missing key fails here) and read it lazily."""
        path = self._resolve(key)
        handle = await asyncio.to_thread(path.open, "rb")
        try:
            total = (await asyncio.to_thread(os.fstat, handle.fileno())).st_size
            try:
                first, last = resolve_range(total, start, end)
            except ValueError:
                raise StorageRangeNotSatisfiableError(total) from None
        except BaseException:
            await asyncio.to_thread(handle.close)
            raise
        return ByteStream(
            self._read_chunks(handle, first, last),
            total_size=total,
            start=first,
            end=last,
        )

    async def _read_chunks(self, handle: BinaryIO, first: int, last: int) -> AsyncIterator[bytes]:
        try:
            if first:
                await asyncio.to_thread(handle.seek, first)
            remaining = last - first + 1
            while remaining > 0:
                chunk = await asyncio.to_thread(handle.read, min(self._chunk_bytes, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            await asyncio.to_thread(handle.close)

    async def delete(self, key: str) -> None:
        path = self._resolve(key)
        if path.exists():
            await asyncio.to_thread(path.unlink)


def _open_temp(path: Path) -> tuple[BinaryIO, str]:
    descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".part",
    )
    # ``os.chmod`` (not ``fchmod``) keeps the Windows API launcher working.
    os.chmod(temp_name, _FILE_MODE)
    return os.fdopen(descriptor, "wb"), temp_name


def _finish(handle: BinaryIO) -> None:
    handle.flush()
    os.fsync(handle.fileno())
    handle.close()


def _discard(handle: BinaryIO, temp_name: str) -> None:
    with contextlib.suppress(OSError):
        handle.close()
    with contextlib.suppress(FileNotFoundError):
        os.unlink(temp_name)
