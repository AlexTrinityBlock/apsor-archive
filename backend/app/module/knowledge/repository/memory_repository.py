"""SQLAlchemy persistence for memories.

Each repository instance belongs to one owner and one pool:

- ``user``: the person's archive memories (``subject = 'user'`` owner rows);
- ``agent``: the agent's own memories as the agent sees them: the account's
  ``subject = 'agent'`` rows plus the global ``subject = 'story'`` rows in the
  account's ``story_locale``, and, while a librarian speaks, the account's
  ``subject = 'life_story'`` rows she wrote whose story is published.

Every read, neighbour, supersession lookup, and count applies the pool's
predicate in SQL before ordering or limits, so the pools never mix. Writes
always create owner rows of the pool's own subject; story rows are written
only by :class:`StoryMemoryRepository` (root), and life stories only by
:class:`LifeStoryMemoryRepository` (the companion pipeline, in the owner's
session).
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, any_, column, func, or_, select, table, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement, Select

from app.module.knowledge.model.memory_model import (
    LIFE_STORY_WRITER,
    MEMORY_ACTIVE,
    MEMORY_DEPRECATED,
    MEMORY_SUBJECT_AGENT,
    MEMORY_SUBJECT_LIFE_STORY,
    MEMORY_SUBJECT_STORY,
    MEMORY_SUBJECT_USER,
    MemoryModel,
)
from app.module.knowledge.model.summary_model import MemorySummaryModel
from app.shared.time import utcnow

# A fixed 64-bit key for pg_advisory_xact_lock around the story seed
# ("APSRSTRY"); distinct from the companion seeder's key.
STORY_SEED_LOCK_KEY = 0x41505352_53545259

# ``app_user`` belongs to the auth slice and has no RLS; only its story
# language is read here, so a lightweight table clause avoids a model import.
_APP_USER = table("app_user", column("id"), column("story_locale"))
# A life story's metadata lives in the companion slice's table; only the
# columns that say who wrote it and whether it is published are read here.
_LIFE_STORY = table(
    "companion_generated_story",
    column("memory_id"),
    column("user_id"),
    column("companion_ref"),
    column("status"),
)


def story_locale_of(user_id: int) -> Any:
    """Return a scalar subquery: the account's story language."""
    return select(_APP_USER.c.story_locale).where(_APP_USER.c.id == user_id).scalar_subquery()


def life_story_predicate(user_id: int, companion_ref: str) -> ColumnElement[bool]:
    """Life stories of ``user_id`` that ``companion_ref`` wrote and published."""
    return and_(
        MemoryModel.subject == MEMORY_SUBJECT_LIFE_STORY,
        MemoryModel.user_id == user_id,
        MemoryModel.deleted_at.is_(None),
        select(_LIFE_STORY.c.memory_id)
        .where(
            _LIFE_STORY.c.memory_id == MemoryModel.id,
            _LIFE_STORY.c.user_id == user_id,
            _LIFE_STORY.c.companion_ref == companion_ref,
            _LIFE_STORY.c.status == "published",
        )
        .exists(),
    )


def agent_pool_predicate(
    user_id: int,
    life_story_companion: str | None = None,
) -> ColumnElement[bool]:
    """Rows the agent of ``user_id`` may read: its own and its story memories.

    With ``life_story_companion`` (the librarian who speaks) the pool also
    holds the life stories she wrote for this account.
    """
    clauses: list[ColumnElement[bool]] = [
        and_(MemoryModel.subject == MEMORY_SUBJECT_AGENT, MemoryModel.user_id == user_id),
        and_(
            MemoryModel.subject == MEMORY_SUBJECT_STORY,
            MemoryModel.user_id.is_(None),
            MemoryModel.locale == story_locale_of(user_id),
        ),
    ]
    if life_story_companion:
        clauses.append(life_story_predicate(user_id, life_story_companion))
    return or_(*clauses)


class MemoryRepository:
    """Queries over one owner's linear memory timeline for one pool."""

    def __init__(
        self,
        session: AsyncSession,
        user_id: int,
        *,
        subject: str = MEMORY_SUBJECT_USER,
        life_story_companion: str | None = None,
    ) -> None:
        if subject not in (MEMORY_SUBJECT_USER, MEMORY_SUBJECT_AGENT):
            raise ValueError(f"Unsupported memory subject: {subject!r}")
        self.session = session
        self.user_id = user_id
        self.subject = subject
        # Only the agent pool reads life stories, and only its librarian's.
        self.life_story_companion = (
            life_story_companion if subject == MEMORY_SUBJECT_AGENT else None
        )

    def _visible(self) -> ColumnElement[bool]:
        if self.subject == MEMORY_SUBJECT_AGENT:
            return agent_pool_predicate(self.user_id, self.life_story_companion)
        return and_(
            MemoryModel.user_id == self.user_id,
            MemoryModel.subject == MEMORY_SUBJECT_USER,
        )

    async def _many(self, statement: Select[Any]) -> list[MemoryModel]:
        return list((await self.session.execute(statement)).scalars().all())

    async def add(self, memory: MemoryModel) -> MemoryModel:
        memory.user_id = self.user_id
        memory.subject = self.subject
        memory.locale = None
        self.session.add(memory)
        await self.session.flush()
        return memory

    async def get_by_id(self, memory_id: int) -> MemoryModel | None:
        statement = select(MemoryModel).where(MemoryModel.id == memory_id, self._visible())
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def save(self, memory: MemoryModel) -> MemoryModel:
        """Flush an edited memory and stamp its update time."""
        memory.updated_at = utcnow()
        await self.session.flush()
        return memory

    async def list_by_ids(self, memory_ids: Sequence[int]) -> list[MemoryModel]:
        if not memory_ids:
            return []
        statement = select(MemoryModel).where(self._visible(), MemoryModel.id.in_(memory_ids))
        return await self._many(statement)

    async def deprecate(
        self,
        memory: MemoryModel,
        successor_id: int | None = None,
        *,
        reason: str | None = None,
    ) -> None:
        """Retire a memory, with or without a successor.

        Both paths stamp ``deprecated_at`` so the ledger records when the record
        left the active tip; only a replacement sets ``superseded_by_id``.
        """
        now = utcnow()
        memory.status = MEMORY_DEPRECATED
        if successor_id is not None:
            memory.superseded_by_id = successor_id
        memory.deprecated_at = now
        memory.deprecated_reason = reason
        memory.updated_at = now
        await self.session.flush()

    async def list_neighbors(
        self,
        target: MemoryModel,
        *,
        before: int,
        after: int,
    ) -> tuple[list[MemoryModel], list[MemoryModel]]:
        previous_statement = (
            select(MemoryModel)
            .where(
                self._visible(),
                MemoryModel.deleted_at.is_(None),
                or_(
                    MemoryModel.memory_time < target.memory_time,
                    and_(
                        MemoryModel.memory_time == target.memory_time,
                        MemoryModel.id < target.id,
                    ),
                ),
            )
            .order_by(MemoryModel.memory_time.desc(), MemoryModel.id.desc())
            .limit(before)
        )
        next_statement = (
            select(MemoryModel)
            .where(
                self._visible(),
                MemoryModel.deleted_at.is_(None),
                or_(
                    MemoryModel.memory_time > target.memory_time,
                    and_(
                        MemoryModel.memory_time == target.memory_time,
                        MemoryModel.id > target.id,
                    ),
                ),
            )
            .order_by(MemoryModel.memory_time, MemoryModel.id)
            .limit(after)
        )
        previous = await self._many(previous_statement)
        previous.reverse()
        following = await self._many(next_statement)
        return previous, following

    async def list_recent(
        self,
        *,
        limit: int,
        offset: int,
        active_only: bool = False,
        oldest_first: bool = False,
    ) -> list[MemoryModel]:
        statement = select(MemoryModel).where(self._visible(), MemoryModel.deleted_at.is_(None))
        if active_only:
            statement = statement.where(MemoryModel.status == MEMORY_ACTIVE)
        if oldest_first:
            statement = statement.order_by(MemoryModel.memory_time, MemoryModel.id)
        else:
            statement = statement.order_by(MemoryModel.memory_time.desc(), MemoryModel.id.desc())
        return await self._many(statement.offset(offset).limit(limit))

    async def list_in_range(
        self,
        start: datetime,
        end: datetime,
        *,
        include_deprecated: bool,
    ) -> list[MemoryModel]:
        statement = select(MemoryModel).where(
            self._visible(),
            MemoryModel.deleted_at.is_(None),
            MemoryModel.memory_time >= start,
            MemoryModel.memory_time < end,
        )
        if not include_deprecated:
            statement = statement.where(MemoryModel.status == MEMORY_ACTIVE)
        statement = statement.order_by(MemoryModel.memory_time, MemoryModel.id)
        return await self._many(statement)

    async def list_unsummarized(
        self,
        start: datetime,
        end: datetime,
    ) -> list[MemoryModel]:
        covered = (
            select(MemorySummaryModel.id)
            .where(
                MemorySummaryModel.user_id == self.user_id,
                MemoryModel.id == any_(MemorySummaryModel.source_memory_ids),
            )
            .exists()
        )
        statement = (
            select(MemoryModel)
            .where(
                self._visible(),
                MemoryModel.deleted_at.is_(None),
                MemoryModel.status == MEMORY_ACTIVE,
                MemoryModel.memory_time >= start,
                MemoryModel.memory_time < end,
                ~covered,
            )
            .order_by(MemoryModel.memory_time, MemoryModel.id)
        )
        return await self._many(statement)

    async def list_all_ids(self) -> list[int]:
        statement = select(MemoryModel.id).where(self._visible(), MemoryModel.deleted_at.is_(None))
        return [int(row[0]) for row in (await self.session.execute(statement)).all()]

    async def count_active(self) -> int:
        statement = select(func.count(MemoryModel.id)).where(
            self._visible(),
            MemoryModel.deleted_at.is_(None),
            MemoryModel.status == MEMORY_ACTIVE,
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def count_all(self) -> int:
        statement = select(func.count(MemoryModel.id)).where(
            self._visible(),
            MemoryModel.deleted_at.is_(None),
        )
        return int((await self.session.execute(statement)).scalar_one())


class StoryMemoryRepository:
    """Root's reads and writes of the global story memories of one locale set.

    Story rows have no owner; RLS lets only a root transaction write them
    (``memory_story_root_write``), and every account reads them.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list(
        self,
        *,
        locale: str,
        title_prefix: str | None = None,
        include_retired: bool = False,
    ) -> list[MemoryModel]:
        statement = select(MemoryModel).where(
            MemoryModel.subject == MEMORY_SUBJECT_STORY,
            MemoryModel.user_id.is_(None),
            MemoryModel.locale == locale,
            MemoryModel.deleted_at.is_(None),
        )
        if not include_retired:
            statement = statement.where(MemoryModel.status == MEMORY_ACTIVE)
        if title_prefix:
            statement = statement.where(MemoryModel.title.startswith(title_prefix, autoescape=True))
        statement = statement.order_by(MemoryModel.memory_time, MemoryModel.id)
        return list((await self.session.execute(statement)).scalars().all())

    async def get(self, memory_id: int) -> MemoryModel | None:
        statement = select(MemoryModel).where(
            MemoryModel.id == memory_id,
            MemoryModel.subject == MEMORY_SUBJECT_STORY,
            MemoryModel.user_id.is_(None),
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def find_title(self, locale: str, title: str) -> MemoryModel | None:
        """Return the live story memory with this title in this locale, if any."""
        statement = select(MemoryModel).where(
            MemoryModel.subject == MEMORY_SUBJECT_STORY,
            MemoryModel.user_id.is_(None),
            MemoryModel.locale == locale,
            MemoryModel.title == title,
            MemoryModel.deleted_at.is_(None),
        )
        return (await self.session.execute(statement)).scalars().first()

    async def lock_seed(self) -> None:
        """Serialize the fresh-install story seed across processes (this transaction)."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": STORY_SEED_LOCK_KEY},
        )

    async def count(self, locale: str | None = None) -> int:
        statement = select(func.count(MemoryModel.id)).where(
            MemoryModel.subject == MEMORY_SUBJECT_STORY,
            MemoryModel.user_id.is_(None),
            MemoryModel.deleted_at.is_(None),
        )
        if locale is not None:
            statement = statement.where(MemoryModel.locale == locale)
        return int((await self.session.execute(statement)).scalar_one())

    async def last_time(self, locale: str) -> datetime | None:
        statement = select(func.max(MemoryModel.memory_time)).where(
            MemoryModel.subject == MEMORY_SUBJECT_STORY,
            MemoryModel.user_id.is_(None),
            MemoryModel.locale == locale,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def add(self, memory: MemoryModel, *, locale: str) -> MemoryModel:
        memory.user_id = None
        memory.subject = MEMORY_SUBJECT_STORY
        memory.locale = locale
        self.session.add(memory)
        await self.session.flush()
        return memory

    async def save(self, memory: MemoryModel) -> MemoryModel:
        memory.updated_at = utcnow()
        await self.session.flush()
        return memory


class LifeStoryMemoryRepository:
    """One owner's life story rows (``subject = 'life_story'``), for the companion pipeline.

    Runs in the owner's own session; RLS (``memory_owner``) repeats the
    boundary. The app writes life story rows here and nowhere else (root's
    companion administration edits their text through its own scope). The
    database guard ``memory_life_story_guard`` refuses every other write: each
    write here first sets the transaction-local ``app.life_story_writer``.
    """

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def _as_writer(self) -> None:
        """Mark this transaction as the life story writer (transaction-local)."""
        await self.session.execute(
            text("SELECT set_config('app.life_story_writer', :writer, true)"),
            {"writer": LIFE_STORY_WRITER},
        )

    async def add(self, memory: MemoryModel, *, locale: str) -> MemoryModel:
        await self._as_writer()
        memory.user_id = self.user_id
        memory.subject = MEMORY_SUBJECT_LIFE_STORY
        memory.locale = locale
        self.session.add(memory)
        await self.session.flush()
        return memory

    async def list_all(self) -> list[MemoryModel]:
        """Every life story row of the owner, deleted ones included, oldest first."""
        statement = (
            select(MemoryModel)
            .where(
                MemoryModel.user_id == self.user_id,
                MemoryModel.subject == MEMORY_SUBJECT_LIFE_STORY,
            )
            .order_by(MemoryModel.id)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def delete(self, memory: MemoryModel) -> None:
        await self._as_writer()
        await self.session.delete(memory)
        await self.session.flush()
