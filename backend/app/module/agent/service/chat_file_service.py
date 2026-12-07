"""The archive files a person sends with a chat message: send time and replay.

At send time ``prepare`` checks that every id is one of the account's readable
files (a published version or an upload still being indexed) and, when the
model can see images, renders each image once with the ``read_file`` image
renderer; the rendition's ref is stored with the entry. On every provider
call ``enrich_transcript`` rebuilds the files' text and images from the stored
items, which files are still available, and the current model's vision.
Image bytes, data URLs, and file names are never logged.
"""

import logging
from collections.abc import Sequence

from app.module.agent.domain.agent_domain import TranscriptEntry
from app.module.agent.domain.chat_file_domain import (
    ChatFile,
    apply_chat_files,
    chat_file_ids,
    chat_image_refs,
)
from app.module.agent.domain.tool_image_domain import ToolImageRef, is_image_file
from app.module.agent.exception.domain_error import (
    AgentChatFileInvalidError,
    AgentChatFileLimitError,
)
from app.module.agent.protocol.chat_file_protocol import ChatFileCatalogProtocol
from app.module.agent.protocol.tool_image_protocol import ToolImageServiceProtocol

logger = logging.getLogger(__name__)


def _extension(file_name: str) -> str:
    _stem, dot, suffix = file_name.rpartition(".")
    return f".{suffix.lower()}" if dot else ""


class ChatFileService:
    """One account's chat files; it holds no database session of its own."""

    def __init__(
        self,
        *,
        catalog: ChatFileCatalogProtocol,
        tool_images: ToolImageServiceProtocol | None,
        max_per_message: int,
    ) -> None:
        self.catalog = catalog
        self.tool_images = tool_images
        self.max_per_message = max_per_message

    async def prepare(
        self,
        file_ids: Sequence[int],
        *,
        vision_enabled: bool,
    ) -> list[ChatFile]:
        """Validate the ids of one new message and render its images once."""
        if not file_ids:
            return []
        if len(file_ids) > self.max_per_message:
            raise AgentChatFileLimitError(self.max_per_message)
        if len(set(file_ids)) != len(file_ids):
            raise AgentChatFileInvalidError()
        infos = await self.catalog.describe(file_ids)
        missing = tuple(file_id for file_id in file_ids if file_id not in infos)
        if missing:
            raise AgentChatFileInvalidError(missing)
        files: list[ChatFile] = []
        for file_id in file_ids:
            info = infos[file_id]
            ref: ToolImageRef | None = None
            if vision_enabled and is_image_file(_extension(info.file_name)):
                ref = await self._render(file_id)
            files.append(
                ChatFile(
                    file_id=file_id,
                    file_name=info.file_name,
                    mime_type=info.mime_type,
                    size_bytes=info.size_bytes,
                    image_ref=ref,
                )
            )
        return files

    async def _render(self, file_id: int) -> ToolImageRef | None:
        """The rendition a vision model sees; ``None`` (text only) when it fails."""
        if self.tool_images is None:
            return None
        try:
            return await self.tool_images.render_upload(file_id)
        except Exception as exc:
            logger.warning(
                "chat file image could not be rendered file_id=%s reason=%s",
                file_id,
                type(exc).__name__,
            )
            return None

    async def enrich_transcript(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        vision_enabled: bool,
    ) -> list[TranscriptEntry]:
        """Project every message's files for one provider request.

        A catalog failure marks no file unavailable: it raises, like any other
        failure to load the context, rather than silently changing the prefix.
        """
        ids = chat_file_ids(entries)
        has_items = ids or any(
            isinstance(entry.data, dict) and entry.data.get("attachments") for entry in entries
        )
        if not has_items:
            return list(entries)
        available = set((await self.catalog.describe(ids)).keys()) if ids else set()
        images: dict[ToolImageRef, bytes | None] = {}
        if vision_enabled and self.tool_images is not None:
            refs = [ref for ref in chat_image_refs(entries) if ref.file_id in available]
            if refs:
                images = await self.tool_images.replay_refs(refs)
        return apply_chat_files(
            entries,
            available=available,
            images=images,
            vision_enabled=vision_enabled,
        )


__all__ = ["ChatFileService"]
