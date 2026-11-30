"""Stream a ZIP archive without holding the whole archive in memory.

``zipfile`` writes to an unseekable sink with data descriptors, so each member
is compressed (in a worker thread) and its bytes are yielded as soon as they
are produced. Only one original is held in memory at a time.
"""

import asyncio
import io
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class ZipEntry:
    """One archive member: a directory (``load is None``) or a file."""

    name: str
    modified: datetime
    load: Callable[[], Awaitable[bytes]] | None = None


class _Sink(io.RawIOBase):
    """A write-only, unseekable buffer that is drained after every member."""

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
            if entry.load is None:
                info = zipfile.ZipInfo(f"{entry.name.rstrip('/')}/", _zip_time(entry.modified))
                info.external_attr = 0o40755 << 16
                archive.writestr(info, b"")
            else:
                data = await entry.load()
                info = zipfile.ZipInfo(entry.name, _zip_time(entry.modified))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                await asyncio.to_thread(archive.writestr, info, data)
            chunk = sink.drain()
            if chunk:
                yield chunk
    finally:
        archive.close()
    tail = sink.drain()
    if tail:
        yield tail
