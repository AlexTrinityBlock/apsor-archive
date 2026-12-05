"""Contracts for the account's Librarian access switches."""

from typing import Protocol

from app.module.agent.domain.librarian_access_domain import LibrarianAccess


class LibrarianAccessRepositoryProtocol(Protocol):
    """One account's switches on one transaction."""

    async def get(self) -> LibrarianAccess: ...

    async def save(self, access: LibrarianAccess) -> LibrarianAccess: ...


class LibrarianAccessReaderProtocol(Protocol):
    """Reads the account's current switches in its own short owner-scoped session.

    The tool registry asks it when a file-changing call is about to run, so a
    change made in Settings applies to the next call, even mid-reply.
    """

    async def current(self) -> LibrarianAccess: ...
