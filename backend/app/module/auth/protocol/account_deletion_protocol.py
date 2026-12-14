"""Persistence and storage contracts for deleting an account."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from app.module.auth.model.auth_model import AppUserModel


class AccountDeletionRepositoryProtocol(Protocol):
    """One account's rows, read and removed in that account's own session."""

    async def has_running_work(self) -> bool: ...

    async def stored_objects(self) -> set[tuple[str, str | None]]: ...

    async def delete_disabled_account(self) -> bool: ...


class AccountDeletionStorageProtocol(Protocol):
    """The storage router's delete, by object key and backend."""

    async def delete(self, key: str, *, backend: str | None = None) -> None: ...


class AccountLookupProtocol(Protocol):
    async def get_by_id(self, user_id: int) -> AppUserModel | None: ...


DeletionScope = Callable[[int], AbstractAsyncContextManager[AccountDeletionRepositoryProtocol]]
"""Open the target account's own RLS session and yield its deletion repository."""

RootPasswordCheck = Callable[[str], Awaitable[None]]
"""Re-verify the signed-in root's password; raises when it is wrong."""
