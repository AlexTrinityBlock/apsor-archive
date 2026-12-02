"""Owner-only file that carries the first-run root password to the operator."""

import asyncio
import contextlib
import os
import tempfile
from pathlib import Path

INITIAL_ROOT_PASSWORD_FILENAME = "initial-root-password"  # nosec B105 - a file name
_FILE_MODE = 0o600


class InitialRootPasswordFile:
    """Write, read, and remove ``<data_dir>/initial-root-password``.

    The password is written to a ``0600`` temporary file in the same directory
    and atomically renamed into place, so a reader never sees a partial or
    group/world-readable copy. Every filesystem call runs in a worker thread.
    """

    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / INITIAL_ROOT_PASSWORD_FILENAME

    @property
    def location(self) -> Path:
        return self._path

    async def write(self, password: str) -> Path:
        await asyncio.to_thread(self._write_sync, password)
        return self._path

    async def read(self) -> str | None:
        return await asyncio.to_thread(self._read_sync)

    async def discard(self) -> bool:
        return await asyncio.to_thread(self._discard_sync)

    def _write_sync(self, password: str) -> None:
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True)
        # mkstemp creates the file with mode 0600 already; chmod again so a
        # permissive umask or platform default can never widen it.
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{INITIAL_ROOT_PASSWORD_FILENAME}.",
            dir=directory,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                os.chmod(temporary, _FILE_MODE)
                handle.write(password + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            raise

    def _read_sync(self) -> str | None:
        try:
            content = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        password = content.strip()
        return password or None

    def _discard_sync(self) -> bool:
        try:
            self._path.unlink()
        except FileNotFoundError:
            return False
        return True
