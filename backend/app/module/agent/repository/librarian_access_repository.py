"""Owner-scoped persistence for the account's Librarian access switches."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.module.agent.domain.librarian_access_domain import LibrarianAccess
from app.module.agent.model.librarian_access_model import LibrarianAccessModel
from app.shared.time import utcnow


class LibrarianAccessRepository:
    """One account's row; a missing row reads as every switch off."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def get(self) -> LibrarianAccess:
        row = (
            await self.session.execute(
                select(LibrarianAccessModel).where(LibrarianAccessModel.user_id == self.user_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return LibrarianAccess()
        return LibrarianAccess(
            ask_before_write=row.ask_before_write,
            ask_before_move=row.ask_before_move,
            ask_before_trash=row.ask_before_trash,
        )

    async def save(self, access: LibrarianAccess) -> LibrarianAccess:
        values = {
            "ask_before_write": access.ask_before_write,
            "ask_before_move": access.ask_before_move,
            "ask_before_trash": access.ask_before_trash,
            "updated_at": utcnow(),
        }
        statement = (
            insert(LibrarianAccessModel)
            .values(user_id=self.user_id, **values)
            .on_conflict_do_update(index_elements=[LibrarianAccessModel.user_id], set_=values)
        )
        await self.session.execute(statement)
        return access
