"""Read and change the signed-in account's Librarian access switches."""

from app.module.agent.domain.librarian_access_domain import LibrarianAccess
from app.module.agent.protocol.librarian_access_protocol import (
    LibrarianAccessRepositoryProtocol,
)
from app.module.agent.schema.librarian_access_schema import LibrarianAccessSchema


class LibrarianAccessService:
    """One account's own switches on the request transaction."""

    def __init__(self, repository: LibrarianAccessRepositoryProtocol) -> None:
        self.repository = repository

    async def get(self) -> LibrarianAccessSchema:
        return _schema(await self.repository.get())

    async def update(self, payload: LibrarianAccessSchema) -> LibrarianAccessSchema:
        saved = await self.repository.save(
            LibrarianAccess(
                ask_before_write=payload.ask_before_write,
                ask_before_move=payload.ask_before_move,
                ask_before_trash=payload.ask_before_trash,
            )
        )
        return _schema(saved)


def _schema(access: LibrarianAccess) -> LibrarianAccessSchema:
    return LibrarianAccessSchema(
        ask_before_write=access.ask_before_write,
        ask_before_move=access.ask_before_move,
        ask_before_trash=access.ask_before_trash,
    )
