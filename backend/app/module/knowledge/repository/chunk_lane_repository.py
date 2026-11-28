"""Owner-scoped extra chunk sessions for concurrent search lanes."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from app.infrastructure.database.session import Database
from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol
from app.module.knowledge.repository.chunk_repository import ChunkRepository


class ChunkRepositoryLanes:
    """Open extra ``user_session`` scopes, each with one owner's ChunkRepository.

    Every lane goes through ``Database.user_session``, the same helper as the
    request and agent-tool paths: ``SET LOCAL ROLE apsor_app`` plus
    transaction-local ``app.user_id`` and ``app.user_role``. A lane is
    read-only, never sees another account's rows, and commits (a no-op) when
    the lane closes. ``limiter`` is a process-wide budget of extra connections.
    When it cannot cover a request without waiting, ``lanes`` yields ``None``
    and the search runs serially on its own session instead.
    """

    def __init__(
        self,
        database: Database,
        *,
        user_id: int,
        role: str,
        limiter: asyncio.Semaphore,
    ) -> None:
        self._database = database
        self._user_id = user_id
        self._role = role
        self._limiter = limiter

    @asynccontextmanager
    async def lanes(self, count: int) -> AsyncIterator[list[ChunkRepositoryProtocol] | None]:
        # Reserve the whole budget without awaiting, so the check and the
        # reservation cannot interleave with another search.
        reserved = 0
        while reserved < count and not self._limiter.locked():
            await self._limiter.acquire()  # never waits: the limiter is not locked
            reserved += 1
        try:
            if reserved < count:
                yield None
                return
            async with AsyncExitStack() as stack:
                repositories: list[ChunkRepositoryProtocol] = []
                for _ in range(count):
                    session = await stack.enter_async_context(
                        self._database.user_session(self._user_id, self._role)
                    )
                    repositories.append(ChunkRepository(session, self._user_id))
                yield repositories
        finally:
            for _ in range(reserved):
                self._limiter.release()
