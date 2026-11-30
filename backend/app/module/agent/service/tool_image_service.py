"""Render and re-materialize the images that ``read_file`` shows the model.

Rendering is deterministic: the same source bytes and rendition always give
the same JPEG bytes, so a tool result replayed on a later step or turn sends
the provider exactly the bytes it saw first (the append-only KV-cache rule).
A small process-wide LRU keeps recent renditions so a multi-step run does not
re-read and re-encode an original on every step; a miss simply renders again.

Image bytes, data URLs, storage keys, and file names are never logged.
"""

import asyncio
import hashlib
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from app.module.agent.domain.agent_domain import TranscriptEntry
from app.module.agent.domain.tool_image_domain import (
    IMAGE_MAX_SOURCE_BYTES,
    RENDITIONS,
    TOOL_IMAGE_MIME_TYPE,
    TOOL_IMAGE_RENDER_VERSION,
    ImageSource,
    ImageVariant,
    RenditionSpec,
    ToolImageRef,
    apply_tool_images,
    tool_image_ref,
)
from app.module.agent.protocol.tool_image_protocol import (
    ToolImageReaderProtocol,
    ToolImageReaderScopeProtocol,
)
from app.shared.spooled_file import BinarySource, seekable_input, source_size

logger = logging.getLogger(__name__)

_MAX_SOURCE_PIXELS = 40_000_000
_JPEG_QUALITY_STEPS = (85, 75, 65, 55, 45)
_DOWNSCALE_STEP = 0.75
_MIN_EDGE = 64
_ACCEPTED_FORMATS = frozenset({"JPEG", "PNG", "WEBP", "MPO"})
# Process-wide rendition cache budget. Entries are owner-keyed.
DEFAULT_CACHE_BYTES = 64 * 1024 * 1024


class ToolImageRenderError(Exception):
    """Source bytes could not be turned into a rendition."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RenderedToolImage:
    """One encoded rendition and its identity."""

    data: bytes
    mime_type: str
    width: int
    height: int
    sha256: str


def render_tool_image(source: BinarySource, spec: RenditionSpec) -> RenderedToolImage:
    """Decode, orient, flatten, downscale, and re-encode one image as JPEG.

    The output is always baseline JPEG, which every chat provider accepts, and
    re-encoding drops EXIF and other metadata. Quality steps down, then the
    image shrinks, until the encoded bytes fit ``spec.max_bytes``.
    """
    if source_size(source) == 0:
        raise ToolImageRenderError("empty_source")
    try:
        with Image.open(seekable_input(source)) as opened:
            if (opened.format or "").upper() not in _ACCEPTED_FORMATS:
                raise ToolImageRenderError("unsupported_format")
            width, height = opened.size
            if width * height > _MAX_SOURCE_PIXELS:
                raise ToolImageRenderError("too_many_pixels")
            opened.load()
            oriented = ImageOps.exif_transpose(opened)
            flattened = _flatten(oriented)
    except ToolImageRenderError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as exc:
        raise ToolImageRenderError("undecodable") from exc

    edge = spec.max_edge
    while True:
        candidate = flattened.copy()
        candidate.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        for quality in _JPEG_QUALITY_STEPS:
            output = BytesIO()
            candidate.save(output, format="JPEG", quality=quality, optimize=True)
            data = output.getvalue()
            if len(data) <= spec.max_bytes:
                return RenderedToolImage(
                    data=data,
                    mime_type=TOOL_IMAGE_MIME_TYPE,
                    width=candidate.width,
                    height=candidate.height,
                    sha256=hashlib.sha256(data).hexdigest(),
                )
        next_edge = int(max(candidate.size) * _DOWNSCALE_STEP)
        if next_edge < _MIN_EDGE:
            raise ToolImageRenderError("too_large")
        edge = next_edge


def _flatten(image: Image.Image) -> Image.Image:
    """Return an RGB image, compositing any transparency over white."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    return image.convert("RGB")


_CacheKey = tuple[int, int, str, str, str, int]


class ToolImageCache:
    """A bounded LRU of renditions keyed by owner, file, rendition, and source."""

    def __init__(self, max_bytes: int = DEFAULT_CACHE_BYTES) -> None:
        self.max_bytes = max_bytes
        self._items: OrderedDict[_CacheKey, RenderedToolImage] = OrderedDict()
        self._bytes = 0

    def get(self, key: _CacheKey) -> RenderedToolImage | None:
        item = self._items.get(key)
        if item is not None:
            self._items.move_to_end(key)
        return item

    def put(self, key: _CacheKey, item: RenderedToolImage) -> None:
        if len(item.data) > self.max_bytes:
            return
        previous = self._items.pop(key, None)
        if previous is not None:
            self._bytes -= len(previous.data)
        self._items[key] = item
        self._bytes += len(item.data)
        while self._bytes > self.max_bytes and self._items:
            _key, evicted = self._items.popitem(last=False)
            self._bytes -= len(evicted.data)

    def clear(self) -> None:
        self._items.clear()
        self._bytes = 0


SHARED_TOOL_IMAGE_CACHE = ToolImageCache()


class ToolImageService:
    """Render one account's archive images for ``read_file`` and replay them.

    The service captures ``user_id``; every read goes through an owner-scoped
    reader, and every cache key carries the owner, so a rendition can never be
    served to another account.
    """

    def __init__(
        self,
        *,
        user_id: int,
        reader_scope: ToolImageReaderScopeProtocol | None = None,
        cache: ToolImageCache | None = None,
    ) -> None:
        self.user_id = user_id
        self.reader_scope = reader_scope
        self.cache = cache if cache is not None else SHARED_TOOL_IMAGE_CACHE

    def _key(
        self,
        *,
        file_id: int,
        variant: ImageVariant,
        source: ImageSource,
        source_sha256: str,
    ) -> _CacheKey:
        return (
            self.user_id,
            file_id,
            variant,
            source,
            source_sha256,
            TOOL_IMAGE_RENDER_VERSION,
        )

    async def render_new(
        self,
        reader: ToolImageReaderProtocol,
        *,
        file_id: int,
        variant: ImageVariant,
        source: ImageSource,
    ) -> ToolImageRef:
        """Render a rendition for a new tool result and return its stored ref.

        Errors propagate: the tool turns a missing file into its not-found
        result and a load or render failure into a text-only result.
        """
        async with self._load(reader, file_id=file_id, source=source) as loaded:
            source_data, source_sha256 = loaded
            key = self._key(
                file_id=file_id,
                variant=variant,
                source=source,
                source_sha256=source_sha256,
            )
            rendered = self.cache.get(key)
            if rendered is None:
                rendered = await asyncio.to_thread(
                    render_tool_image,
                    source_data,
                    RENDITIONS[variant],
                )
                self.cache.put(key, rendered)
        return ToolImageRef(
            file_id=file_id,
            variant=variant,
            source=source,
            source_sha256=source_sha256,
            mime_type=rendered.mime_type,
            width=rendered.width,
            height=rendered.height,
            size_bytes=len(rendered.data),
            sha256=rendered.sha256,
        )

    async def enrich_transcript(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        vision_enabled: bool,
    ) -> list[TranscriptEntry]:
        """Attach each image tool result's rendition for one provider request.

        Cache hits need no database session. Misses open one owner-scoped
        reader session for the whole batch. A file that is gone, an unavailable
        storage backend, or a render failure becomes the fixed "can no longer
        be loaded" note for that result only; the turn always continues.
        """
        refs = {
            entry.id: ref
            for entry in entries
            if (ref := tool_image_ref(entry)) is not None
        }
        if not refs:
            return list(entries)
        if not vision_enabled:
            return apply_tool_images(entries, {}, vision_enabled=False)
        images: dict[int, bytes | None] = {}
        misses: list[tuple[int, ToolImageRef]] = []
        for entry_id, ref in refs.items():
            cached = self.cache.get(self._ref_key(ref))
            if cached is not None:
                images[entry_id] = cached.data
            else:
                misses.append((entry_id, ref))
        if misses:
            if self.reader_scope is None:
                images.update({entry_id: None for entry_id, _ref in misses})
            else:
                async with self.reader_scope() as reader:
                    for entry_id, ref in misses:
                        images[entry_id] = await self._replay(reader, ref)
        return apply_tool_images(entries, images, vision_enabled=True)

    def _ref_key(self, ref: ToolImageRef) -> _CacheKey:
        return self._key(
            file_id=ref.file_id,
            variant=ref.variant,
            source=ref.source,
            source_sha256=ref.source_sha256,
        )

    async def _replay(
        self,
        reader: ToolImageReaderProtocol,
        ref: ToolImageRef,
    ) -> bytes | None:
        if ref.render_version != TOOL_IMAGE_RENDER_VERSION:
            logger.info(
                "agent tool image renderer changed file_id=%s stored_version=%s",
                ref.file_id,
                ref.render_version,
            )
        try:
            async with self._load(reader, file_id=ref.file_id, source=ref.source) as loaded:
                rendered = await asyncio.to_thread(
                    render_tool_image,
                    loaded[0],
                    RENDITIONS[ref.variant],
                )
        except Exception as exc:
            logger.warning(
                "agent tool image unavailable file_id=%s reason=%s",
                ref.file_id,
                type(exc).__name__,
            )
            return None
        if rendered.sha256 != ref.sha256:
            logger.info(
                "agent tool image rendition differs from the first render file_id=%s",
                ref.file_id,
            )
        self.cache.put(self._ref_key(ref), rendered)
        return rendered.data

    @staticmethod
    @asynccontextmanager
    async def _load(
        reader: ToolImageReaderProtocol,
        *,
        file_id: int,
        source: ImageSource,
    ) -> AsyncIterator[tuple[BinarySource, str]]:
        """Yield the source and its hash: thumbnail bytes or a spooled original.

        An original streams into a temporary file (removed on exit) and is
        handed to Pillow by path, so it is never held in memory as a whole.
        """
        if source == "stored_thumbnail":
            thumbnail = await reader.read_thumbnail(file_id)
            if thumbnail is None:
                raise ToolImageRenderError("thumbnail_missing")
            yield thumbnail.data, thumbnail.sha256
            return
        async with reader.spool_original(file_id, max_bytes=IMAGE_MAX_SOURCE_BYTES) as spooled:
            yield spooled.path, spooled.sha256


__all__ = [
    "DEFAULT_CACHE_BYTES",
    "SHARED_TOOL_IMAGE_CACHE",
    "RenderedToolImage",
    "ToolImageCache",
    "ToolImageRenderError",
    "ToolImageService",
    "render_tool_image",
]
