"""Read-only lookup of account identities for sharing.

The auth slice owns ``app_user``; the knowledge slice only needs to confirm a
recipient is an active account and to show the other party's name. The
composition root wires the auth-side adapter.
"""

from collections.abc import Sequence
from typing import Protocol

from app.module.knowledge.domain.share_domain import AccountRef


class AccountDirectoryProtocol(Protocol):
    async def get_active(self, user_id: int) -> AccountRef | None: ...

    async def get_many(self, user_ids: Sequence[int]) -> dict[int, AccountRef]: ...
