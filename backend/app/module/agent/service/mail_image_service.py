"""Resolve the inline-image placeholders of the agent's HTML mail (archive-tools-v48).

``prepare`` lists the placeholders of a body (``mail_image_domain``), reads
each distinct picture once through ``MailImageSourceProtocol`` (short owner
sessions, closed before any CPU work), rasterizes an SVG drawing with the
knowledge slice's sandboxed renderer, compresses every picture in a worker
thread, enforces the per-message caps, and rewrites the placeholders to
``cid:`` references with fresh Content-IDs. The approval card gets only the
metadata of each picture (``cards``), never its bytes.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.mail_image_domain import (
    MAX_TOTAL_BYTES,
    ImageRef,
    MailImageError,
    attachment_name,
    compress_avatar,
    compress_image,
    find_placeholders,
    new_content_id,
    rewrite_sources,
)
from app.module.agent.protocol.mail_image_protocol import (
    MailImageSource,
    MailImageSourceProtocol,
)
from app.module.agent.protocol.tool_image_protocol import SvgRendererProtocol
from app.module.connector.schema.google_agent_schema import GmailInlineImage


@dataclass(frozen=True)
class PreparedMail:
    """The body to send, its inline images, and one card entry per image."""

    body: str
    images: tuple[GmailInlineImage, ...] = ()
    cards: tuple[Mapping[str, Any], ...] = ()

    @property
    def total_bytes(self) -> int:
        return sum(len(image.data) for image in self.images)


class MailImageService:
    """Embed one account's pictures in its own outgoing mail."""

    def __init__(
        self,
        source: MailImageSourceProtocol,
        *,
        svg_renderer: SvgRendererProtocol | None = None,
    ) -> None:
        self.source = source
        self.svg_renderer = svg_renderer

    async def prepare(self, body: str, *, html: bool, conversation_id: int | None) -> PreparedMail:
        """The body with ``cid:`` sources and its images; raises ``MailImageError``."""
        refs = find_placeholders(body, html=html)
        if not refs:
            return PreparedMail(body=body)
        images: list[GmailInlineImage] = []
        cards: list[Mapping[str, Any]] = []
        content_ids: dict[str, str] = {}
        total = 0
        for ref in refs:
            source = await self._read(ref, conversation_id)
            data = await self._rasterized(source) if source.svg else source.data
            compress = compress_avatar if ref.kind == "avatar" else compress_image
            compressed = await asyncio.to_thread(compress, data)
            total += len(compressed.data)
            if total > MAX_TOTAL_BYTES:
                raise MailImageError(
                    f"The embedded images add up to more than {MAX_TOTAL_BYTES:,} bytes "
                    "after compression; embed fewer or smaller images."
                )
            content_id = new_content_id()
            content_ids[ref.placeholder] = content_id
            images.append(
                GmailInlineImage(
                    content_id=content_id,
                    data=compressed.data,
                    mime_type=compressed.mime_type,
                    filename=attachment_name(source.file_name, compressed.extension),
                )
            )
            cards.append(
                {
                    **source.card,
                    "placeholder": ref.placeholder,
                    "mime_type": compressed.mime_type,
                    "width": compressed.width,
                    "height": compressed.height,
                    "size_bytes": len(compressed.data),
                }
            )
        return PreparedMail(
            body=rewrite_sources(body, content_ids),
            images=tuple(images),
            cards=tuple(cards),
        )

    async def _read(self, ref: ImageRef, conversation_id: int | None) -> MailImageSource:
        if ref.kind == "avatar" or ref.file_id is None:
            return await self.source.avatar(conversation_id)
        return await self.source.library_image(ref.file_id)

    async def _rasterized(self, source: MailImageSource) -> bytes:
        if self.svg_renderer is None:
            raise MailImageError("SVG drawings cannot be embedded here; use a raster image.")
        rendering = await asyncio.to_thread(self.svg_renderer.render, source.data)
        if rendering.png is None or rendering.report.status != "ok":
            raise MailImageError(
                f"The drawing {source.file_name!r} could not be rendered as a picture."
            )
        return rendering.png


__all__ = ["MailImageService", "PreparedMail"]
