"""Resolve the inline-image placeholders of the agent's HTML mail (archive-tools-v48, v49).

``prepare`` lists the placeholders of a body (``mail_image_domain``), reads
each distinct picture once through ``MailImageSourceProtocol`` (short owner
sessions, closed before any CPU work), rasterizes an SVG drawing with the
knowledge slice's sandboxed renderer, compresses every picture in a worker
thread, enforces the per-message caps, and rewrites the placeholders to
``cid:`` references with fresh Content-IDs. The approval card gets only the
metadata of each picture (``cards``), never its bytes. An account without a
profile picture gets its name as bold, escaped text in place of the
``archive:user-avatar`` img (archive-tools-v49): nothing is attached for it,
and it does not count toward the image caps.
"""

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.mail_image_domain import (
    MAX_TOTAL_BYTES,
    ImageRef,
    MailImageError,
    attachment_name,
    check_image_count,
    compress_avatar,
    compress_image,
    count_sources,
    distinct_copy,
    find_placeholders,
    name_fallback,
    new_content_id,
    replace_image_elements,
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
        content_ids: dict[str, list[str]] = {}
        names: dict[str, str] = {}
        total = 0
        for ref in refs:
            source = await self._read(ref, conversation_id)
            if source.fallback_name is not None:
                # A marker with no "archive:" in it, swapped for the escaped
                # name only after every placeholder has been checked.
                marker = f"<!--{uuid.uuid4().hex}-->"
                body = replace_image_elements(body, ref.placeholder, marker)
                names[marker] = name_fallback(source.fallback_name)
                cards.append(
                    {
                        **source.card,
                        "placeholder": ref.placeholder,
                        "fallback": "name",
                        "name": source.fallback_name,
                    }
                )
                continue
            data = await self._rasterized(source) if source.svg else source.data
            compress = compress_avatar if ref.is_avatar else compress_image
            compressed = await asyncio.to_thread(compress, data)
            # One inline part per use: the Gmail app shows a second reference
            # to the same part as a broken image until the mail is reopened.
            uses = max(1, count_sources(body, ref.placeholder))
            total += len(compressed.data) * uses
            if total > MAX_TOTAL_BYTES:
                raise MailImageError(
                    f"The embedded images add up to more than {MAX_TOTAL_BYTES:,} bytes "
                    "after compression; embed fewer or smaller images."
                )
            ids = [new_content_id() for _ in range(uses)]
            content_ids[ref.placeholder] = ids
            # Each copy differs in bytes and name too: the Gmail app shows a
            # later part identical to an earlier one as a broken image.
            images.extend(
                GmailInlineImage(
                    content_id=content_id,
                    data=distinct_copy(compressed.data, compressed.mime_type, copy),
                    mime_type=compressed.mime_type,
                    filename=attachment_name(source.file_name, compressed.extension, copy),
                )
                for copy, content_id in enumerate(ids)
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
        check_image_count(len(content_ids))
        body = rewrite_sources(body, content_ids)
        for marker, text in names.items():
            body = body.replace(marker, text)
        return PreparedMail(
            body=body,
            images=tuple(images),
            cards=tuple(cards),
        )

    async def _read(self, ref: ImageRef, conversation_id: int | None) -> MailImageSource:
        if ref.kind == "user_avatar":
            return await self.source.user_avatar()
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
