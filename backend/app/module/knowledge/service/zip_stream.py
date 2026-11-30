"""Stream a ZIP archive without holding the archive or any member in memory.

``zipfile`` writes to an unseekable sink with data descriptors. Each member is
opened as a storage stream and fed to the compressor one chunk at a time (the
compression runs in a worker thread); the compressed bytes are yielded as soon
as they are produced. At most one storage chunk plus the compressor's window is
held in memory, regardless of member size.
"""

import asyncio
import io
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from app.shared.byte_stream import ByteStream


@dataclass(frozen=True)
class ZipEntry:
    """One archive member: a directory (``open is None``) or a file.

    ``size`` is the expected byte count; it only decides whether the member
    needs ZIP64 headers up front, since a streamed member's size is not known
    until its last chunk.
    """

    name: str
    modified: datetime
    open: Callable[[], Awaitable[ByteStream]] | None = None
    size: int = 0


class _Sink(io.RawIOBase):
    """A write-only, unseekable buffer that is drained after every write."""

    def __init__(self) -> None:
        super().__init__()
        self._buffer = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, data: bytes | bytearray | memoryview) -> int:  # type: ignore[override]
        self._buffer.extend(data)
        return len(data)

    def drain(self) -> bytes:
        data = bytes(self._buffer)
        self._buffer.clear()
        return data


def _zip_time(value: datetime) -> tuple[int, int, int, int, int, int]:
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    moment = moment.astimezone(UTC)
    # The ZIP format cannot represent dates before 1980.
    year = max(moment.year, 1980)
    return (year, moment.month, moment.day, moment.hour, moment.minute, moment.second)


async def stream_zip(entries: Sequence[ZipEntry]) -> AsyncIterator[bytes]:
    """Yield the bytes of a ZIP archive containing ``entries`` in order."""
    sink = _Sink()
    archive = zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_DEFLATED, allowZip64=True)
    try:
        for entry in entries:
            if entry.open is None:
                info = zipfile.ZipInfo(f"{entry.name.rstrip('/')}/", _zip_time(entry.modified))
                info.external_attr = 0o40755 << 16
                archive.writestr(info, b"")
            else:
                info = zipfile.ZipInfo(entry.name, _zip_time(entry.modified))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                # zipfile uses the declared size to choose ZIP64 headers.
                info.file_size = max(0, entry.size)
                stream = await entry.open()
                try:
                    writer = await asyncio.to_thread(archive.open, info, "w")
                    try:
                        async for chunk in stream:
                            await asyncio.to_thread(writer.write, chunk)
                            compressed = sink.drain()
                            if compressed:
                                yield compressed
                    finally:
                        await asyncio.to_thread(writer.close)
                finally:
                    await stream.aclose()
            chunk = sink.drain()
            if chunk:
                yield chunk
    finally:
        archive.close()
    tail = sink.drain()
    if tail:
        yield tail
