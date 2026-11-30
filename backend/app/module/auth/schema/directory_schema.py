"""Schemas for the account directory used by the share recipient picker."""

from pydantic import BaseModel, ConfigDict


class DirectoryAccountSchema(BaseModel):
    """The minimal identity another account may see: no role, dates, or usage."""

    model_config = ConfigDict(frozen=True)

    user_id: int
    username: str
    display_name: str | None


class DirectorySearchSchema(BaseModel):
    """One page of matching accounts."""

    model_config = ConfigDict(frozen=True)

    total_results: int
    offset: int
    limit: int
    accounts: list[DirectoryAccountSchema]
