"""Short-lived, owner-scoped chunk repositories for concurrent retrieval lanes."""

from contextlib import AbstractAsyncContextManager
from typing import Protocol

from app.module.knowledge.protocol.chunk_repository_protocol import ChunkRepositoryProtocol


class ChunkLanesProtocol(Protocol):
    """Hands out extra chunk repositories so independent queries run in parallel.

    One database session can run only one statement at a time, so each
    concurrent retrieval lane needs its own short-lived session with the same
    owner RLS context as the request. ``lanes(count)`` yields ``count``
    repositories, or ``None`` when the process-wide lane budget is spent. The
    caller then runs every lane serially on its own repository. A lane never
    blocks waiting for a connection, so a burst of searches cannot exhaust the
    pool while each one holds its request connection.
    """

    def lanes(
        self,
        count: int,
    ) -> AbstractAsyncContextManager[list[ChunkRepositoryProtocol] | None]: ...
