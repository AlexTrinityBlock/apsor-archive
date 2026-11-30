"""Account directory search for choosing a share recipient.

Any signed-in account may search, because sharing needs a recipient. The
result is deliberately minimal (id, username, display name): no role, no
activity, no usage. The caller and disabled accounts are never returned, a
query needs at least ``MIN_QUERY_LENGTH`` characters, and pages are small.
"""

from collections.abc import Sequence
from typing import Protocol

from app.module.auth.exception.domain_error import InvalidDirectoryQueryError
from app.module.auth.model.auth_model import AppUserModel
from app.module.auth.schema.directory_schema import (
    DirectoryAccountSchema,
    DirectorySearchSchema,
)

MIN_QUERY_LENGTH = 2
MAX_QUERY_LENGTH = 64
MAX_PAGE_SIZE = 20


class DirectoryRepositoryProtocol(Protocol):
    async def search_active(
        self,
        query: str,
        *,
        exclude_user_id: int,
        limit: int,
        offset: int,
    ) -> tuple[list[AppUserModel], int]: ...

    async def list_active_by_ids(self, user_ids: Sequence[int]) -> list[AppUserModel]: ...


class UserDirectoryService:
    """Search active accounts other than the caller."""

    def __init__(self, *, user_id: int, repository: DirectoryRepositoryProtocol) -> None:
        self.user_id = user_id
        self.repository = repository

    @staticmethod
    def _entry(user: AppUserModel) -> DirectoryAccountSchema:
        return DirectoryAccountSchema(
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
        )

    async def search(self, query: str, *, limit: int, offset: int) -> DirectorySearchSchema:
        value = query.strip()
        if len(value) < MIN_QUERY_LENGTH or len(value) > MAX_QUERY_LENGTH:
            raise InvalidDirectoryQueryError(MIN_QUERY_LENGTH, MAX_QUERY_LENGTH)
        page = max(1, min(limit, MAX_PAGE_SIZE))
        users, total = await self.repository.search_active(
            value,
            exclude_user_id=self.user_id,
            limit=page,
            offset=max(0, offset),
        )
        return DirectorySearchSchema(
            total_results=total,
            offset=max(0, offset),
            limit=page,
            accounts=[self._entry(user) for user in users],
        )
