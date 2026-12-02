"""Delivery contract for the first-run root password."""

from pathlib import Path
from typing import Protocol


class InitialRootPasswordStoreProtocol(Protocol):
    """Hand the auto-generated root password to the host operator.

    The store holds at most one secret. Implementations must never log the
    password and must restrict the stored copy to the service account.
    """

    @property
    def location(self) -> Path: ...

    async def write(self, password: str) -> Path: ...

    async def read(self) -> str | None: ...

    async def discard(self) -> bool: ...
