"""Consumer-owned port for the archive files a chat message names."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.module.agent.domain.agent_domain import TranscriptEntry
from app.module.agent.domain.chat_file_domain import ChatFile


@dataclass(frozen=True)
class ChatFileInfo:
    """One readable file of the account: a published version or a reserved upload."""

    file_id: int
    file_name: str
    mime_type: str
    size_bytes: int


class ChatFileCatalogProtocol(Protocol):
    """Resolve file ids in the owner's own RLS session (one short session per call)."""

    async def describe(self, file_ids: Sequence[int]) -> dict[int, ChatFileInfo]:
        """The readable ids among ``file_ids``; a deleted or unknown id is absent."""
        ...


class ChatFilesProtocol(Protocol):
    """What the agent service needs: send-time checks and call-time projection."""

    async def prepare(
        self,
        file_ids: Sequence[int],
        *,
        vision_enabled: bool,
    ) -> list[ChatFile]: ...

    async def enrich_transcript(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        vision_enabled: bool,
    ) -> list[TranscriptEntry]: ...


__all__ = ["ChatFileCatalogProtocol", "ChatFileInfo", "ChatFilesProtocol"]
