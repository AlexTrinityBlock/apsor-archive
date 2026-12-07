"""Render and re-materialize the images that ``read_file`` shows the model.

Rendering is deterministic: the same source bytes and rendition always give
the same JPEG bytes, so a tool result replayed on a later step or turn sends
the provider exactly the bytes it saw first (the append-only KV-cache rule).
A small process-wide LRU keeps recent renditions so a multi-step run does not
re-read and re-encode an original on every step; a miss simply renders again.

SVG drawings (``read_file`` with ``read_image=true`` on an ``.svg``) are
rendered by the knowledge slice's sandboxed resvg child, injected as
``SvgRendererProtocol``. Their renders are cached in the shared JSON cache
(Valkey, falling back to process memory) for an hour under a key with the
renderer version, the owner, the file id, the size tier, and the content hash.
The owner's file is always resolved first (``original_hash``, inside the
owner's RLS session), so a cache entry is never reached for a file the caller
cannot read. Caching saves render time only: an image attached again still
adds its tokens to the context.

Image bytes, data URLs, storage keys, and file names are never logged.
"""

import asyncio
import base64
import binascii
import hashlib
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from io import BytesIO
from typing import Any, cast

from PIL import Image, ImageOps, UnidentifiedImageError

from app.module.agent.domain.agent_domain import TranscriptEntry
from app.module.agent.domain.tool_image_domain import (
    IMAGE_MAX_SOURCE_BYTES,
    RENDITIONS,
    SVG_RENDER_CACHE_MAX_BYTES,
    SVG_RENDER_CACHE_TTL_SECONDS,
    SVG_RENDER_FAILURE_TTL_SECONDS,
    SVG_RENDER_MAX_PNG_BYTES,
    SVG_RENDER_MIME_TYPE,
    SVG_REPLAY_PLACEHOLDER_TTL_SECONDS,
    SVG_REPLAY_TTL_SECONDS,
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
    RenderCacheProtocol,
    RenderCacheValue,
    SvgRendererProtocol,
    ToolImageReaderProtocol,
    ToolImageReaderScopeProtocol,
)
from app.shared.spooled_file import BinarySource, seekable_input, source_size
from app.shared.svg_render import SVG_READ_TIER, SVG_SOURCE_MAX_BYTES, SvgRenderReport

logger = logging.getLogger(__name__)

_MAX_SOURCE_PIXELS = 40_000_000
_JPEG_QUALITY_STEPS = (85, 75, 65, 55, 45)
_DOWNSCALE_STEP = 0.75
_MIN_EDGE = 64
_ACCEPTED_FORMATS = frozenset({"JPEG", "PNG", "WEBP", "MPO"})
# Process-wide rendition cache budget. Entries are owner-keyed.
DEFAULT_CACHE_BYTES = 64 * 1024 * 1024
# SVG renders (and their PNG checks) run on their own two threads, never on the
# default executor, so a queue of drawings cannot starve other blocking work.
_SVG_RENDER_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="apsor-svg-render")
# The value that pins a replayed drawing result to the fixed note.
_PLACEHOLDER = "placeholder"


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


@dataclass(frozen=True)
class SvgReadOutcome:
    """One SVG read: the stored ref (``None`` without a picture) and the report."""

    ref: ToolImageRef | None
    report: SvgRenderReport
    cached: bool


@dataclass(frozen=True)
class _SvgRender:
    image: RenderedToolImage | None
    report: SvgRenderReport
    source_sha256: str


def svg_tool_image(png: bytes) -> RenderedToolImage:
    """The attached copy of a rendered drawing: the PNG itself, or JPEG if huge.

    resvg's PNG is kept byte for byte (sharp lines and text). Only a PNG over
    ``SVG_RENDER_MAX_PNG_BYTES`` (a photo-like drawing) is re-encoded through
    the ordinary JPEG rendition.
    """
    if len(png) <= SVG_RENDER_MAX_PNG_BYTES:
        with Image.open(BytesIO(png)) as opened:
            width, height = opened.size
        return RenderedToolImage(
            data=png,
            mime_type=SVG_RENDER_MIME_TYPE,
            width=width,
            height=height,
            sha256=hashlib.sha256(png).hexdigest(),
        )
    return render_tool_image(png, RENDITIONS["full"])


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
        svg_renderer: SvgRendererProtocol | None = None,
        render_cache: RenderCacheProtocol | None = None,
        svg_cache_max_bytes: int = SVG_RENDER_CACHE_MAX_BYTES,
        svg_cache_ttl_seconds: int = SVG_RENDER_CACHE_TTL_SECONDS,
        svg_failure_ttl_seconds: int = SVG_RENDER_FAILURE_TTL_SECONDS,
    ) -> None:
        self.user_id = user_id
        self.reader_scope = reader_scope
        self.cache = cache if cache is not None else SHARED_TOOL_IMAGE_CACHE
        self.svg_renderer = svg_renderer
        self.render_cache = render_cache
        self.svg_cache_max_bytes = svg_cache_max_bytes
        self.svg_cache_ttl_seconds = svg_cache_ttl_seconds
        self.svg_failure_ttl_seconds = svg_failure_ttl_seconds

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

        Raster cache hits need no database session; raster misses open one
        owner-scoped reader session for the batch. A drawing is replayed by
        ``_replay_svg``, which re-checks the owner in its own short session and
        renders outside any session. A file that is gone, an unavailable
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
        drawings: list[tuple[int, ToolImageRef]] = []
        for entry_id, ref in refs.items():
            if ref.variant == "svg":
                drawings.append((entry_id, ref))
                continue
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
        for entry_id, ref in drawings:
            images[entry_id] = await self._replay_svg(entry_id, ref)
        return apply_tool_images(entries, images, vision_enabled=True)

    async def render_upload(self, file_id: int) -> ToolImageRef:
        """Render the image a chat message shows the model, in a short owner session.

        A reserved upload the worker has not ingested yet is read from its
        stored payload, the same bytes the published version keeps.
        """
        if self.reader_scope is None:
            raise ToolImageRenderError("reader_unavailable")
        async with self.reader_scope() as reader:
            return await self.render_new(
                reader,
                file_id=file_id,
                variant="upload",
                source="original",
            )

    async def replay_refs(
        self,
        refs: Sequence[ToolImageRef],
    ) -> dict[ToolImageRef, bytes | None]:
        """The bytes of each raster ref (``None`` when it cannot be loaded).

        Cache hits need no session; the misses share one owner session.
        """
        images: dict[ToolImageRef, bytes | None] = {}
        misses: list[ToolImageRef] = []
        for ref in dict.fromkeys(refs):
            cached = self.cache.get(self._ref_key(ref))
            if cached is not None:
                images[ref] = cached.data
            else:
                misses.append(ref)
        if misses:
            if self.reader_scope is None:
                images.update({ref: None for ref in misses})
            else:
                async with self.reader_scope() as reader:
                    for ref in misses:
                        images[ref] = await self._replay(reader, ref)
        return images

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

    # -- SVG drawings ---------------------------------------------------------

    async def render_svg(self, *, file_id: int) -> SvgReadOutcome:
        """Render (or reuse the cached render of) one SVG original.

        The owner's file is resolved in a short owner session before the
        cache is consulted, so a not-found error propagates exactly like
        ``read_file``. The bytes are read in another short session that is
        closed before rendering: no database connection is held while a
        render waits for the renderer slot or runs. A drawing that does not
        render is a report without a ref, never an exception.
        """
        renderer, scope = self._svg_parts()
        content_hash = await self._authorize(scope, file_id)
        render, cached = await self._svg_render(scope, renderer, file_id, content_hash)
        ref = None
        if render.image is not None:
            ref = ToolImageRef(
                file_id=file_id,
                variant="svg",
                source="original",
                source_sha256=render.source_sha256,
                mime_type=render.image.mime_type,
                width=render.image.width,
                height=render.image.height,
                size_bytes=len(render.image.data),
                sha256=render.image.sha256,
            )
            self.cache.put(self._ref_key(ref), render.image)
            await self._remember_bytes(ref, render.image)
        return SvgReadOutcome(ref=ref, report=render.report, cached=cached)

    async def _replay_svg(self, entry_id: int, ref: ToolImageRef) -> bytes | None:
        """The bytes a drawing result showed, or ``None`` for the fixed note.

        The owner is checked first, every time. Then the result keeps what it
        showed: a result that once fell back to the note keeps the note, and
        otherwise the last good bytes (process cache, then the shared cache)
        are reused before anything is rendered again. Only when no copy is
        left is it rendered; a failure then pins the note for that result.
        """
        try:
            renderer, scope = self._svg_parts()
            content_hash = await self._authorize(scope, ref.file_id)
        except Exception as exc:
            logger.warning(
                "agent tool drawing unavailable file_id=%s reason=%s",
                ref.file_id,
                type(exc).__name__,
            )
            return None
        if await self._is_placeholder(entry_id):
            return None
        process_copy = self.cache.get(self._ref_key(ref))
        if process_copy is not None:
            return process_copy.data
        remembered = await self._remembered_bytes(ref)
        if remembered is not None:
            self.cache.put(self._ref_key(ref), remembered)
            return remembered.data
        try:
            render, _cached = await self._svg_render(scope, renderer, ref.file_id, content_hash)
        except Exception as exc:
            logger.warning(
                "agent tool drawing render failed file_id=%s reason=%s",
                ref.file_id,
                type(exc).__name__,
            )
            render = None
        if render is None or render.image is None:
            await self._pin_placeholder(entry_id)
            return None
        if render.image.sha256 != ref.sha256:
            logger.info(
                "agent tool drawing differs from the first render file_id=%s",
                ref.file_id,
            )
        self.cache.put(self._ref_key(ref), render.image)
        await self._remember_bytes(ref, render.image)
        return render.image.data

    def _svg_parts(self) -> tuple[SvgRendererProtocol, ToolImageReaderScopeProtocol]:
        if self.svg_renderer is None or self.reader_scope is None:
            raise ToolImageRenderError("svg_renderer_unavailable")
        return self.svg_renderer, self.reader_scope

    @staticmethod
    async def _authorize(scope: ToolImageReaderScopeProtocol, file_id: int) -> str:
        """Resolve the owner's file in a short session; raises for any other file."""
        async with scope() as reader:
            return await reader.original_hash(file_id)

    async def _svg_render(
        self,
        scope: ToolImageReaderScopeProtocol,
        renderer: SvgRendererProtocol,
        file_id: int,
        content_hash: str,
    ) -> tuple[_SvgRender, bool]:
        """A cached render, or a fresh one; call only after ``_authorize``."""
        key = (
            f"apsor:agent:svg-render:{TOOL_IMAGE_RENDER_VERSION}:{renderer.version}:"
            f"u{self.user_id}:f{file_id}:{SVG_READ_TIER}:{content_hash}"
        )
        hit = await self._svg_cache_get(key)
        if hit is not None:
            return hit, True
        data, source_sha256 = await self._fetch_svg(scope, file_id)
        loop = asyncio.get_running_loop()
        rendering = await loop.run_in_executor(_SVG_RENDER_POOL, renderer.render, data)
        image = None
        if rendering.png is not None and rendering.report.status == "ok":
            image = await loop.run_in_executor(_SVG_RENDER_POOL, svg_tool_image, rendering.png)
        render = _SvgRender(image, rendering.report, source_sha256)
        await self._svg_cache_put(key, render)
        return render, False

    @staticmethod
    async def _fetch_svg(
        scope: ToolImageReaderScopeProtocol,
        file_id: int,
    ) -> tuple[bytes | None, str]:
        """Read the original and its hash in a short session (``None`` if too large)."""
        async with scope() as reader:
            try:
                async with reader.spool_original(
                    file_id, max_bytes=SVG_SOURCE_MAX_BYTES
                ) as spooled:
                    data = await asyncio.to_thread(spooled.path.read_bytes)
                    return data, spooled.sha256
            except ToolImageRenderError as exc:
                if exc.code != "source_too_large":
                    raise
                return None, ""

    async def _svg_cache_get(self, key: str) -> _SvgRender | None:
        raw = await self._cache_read(key)
        return _decode_svg_render(raw)

    async def _svg_cache_put(self, key: str, render: _SvgRender) -> None:
        """Cache a render: an hour when it rendered, briefly when it failed.

        ``busy`` (no renderer slot) is never cached, and a picture over the
        cap is not cached at all.
        """
        status = render.report.status
        if status == "busy":
            return
        if render.image is not None and len(render.image.data) > self.svg_cache_max_bytes:
            return
        ttl = self.svg_cache_ttl_seconds if status == "ok" else self.svg_failure_ttl_seconds
        await self._cache_write(key, _encode_svg_render(render), ttl)

    def _replay_bytes_key(self, ref: ToolImageRef) -> str:
        return f"apsor:agent:svg-shown:u{self.user_id}:f{ref.file_id}:{ref.sha256}"

    def _placeholder_key(self, entry_id: int) -> str:
        return f"apsor:agent:svg-placeholder:u{self.user_id}:e{entry_id}"

    async def _remember_bytes(self, ref: ToolImageRef, image: RenderedToolImage) -> None:
        if len(image.data) > self.svg_cache_max_bytes:
            return
        await self._cache_write(
            self._replay_bytes_key(ref),
            _encode_image(image),
            SVG_REPLAY_TTL_SECONDS,
        )

    async def _remembered_bytes(self, ref: ToolImageRef) -> RenderedToolImage | None:
        return _decode_image(await self._cache_read(self._replay_bytes_key(ref)))

    async def _is_placeholder(self, entry_id: int) -> bool:
        return await self._cache_read(self._placeholder_key(entry_id)) == _PLACEHOLDER

    async def _pin_placeholder(self, entry_id: int) -> None:
        await self._cache_write(
            self._placeholder_key(entry_id),
            _PLACEHOLDER,
            SVG_REPLAY_PLACEHOLDER_TTL_SECONDS,
        )

    async def _cache_read(self, key: str) -> object:
        if self.render_cache is None:
            return None
        try:
            return await self.render_cache.get_json(key)
        except Exception as exc:  # a cache failure is a miss
            logger.warning("agent drawing cache read failed (%s)", type(exc).__name__)
            return None

    async def _cache_write(self, key: str, value: RenderCacheValue, ttl: int) -> None:
        if self.render_cache is None:
            return
        try:
            await self.render_cache.set_json(key, value, ttl)
        except Exception as exc:  # caching is an optimization only
            logger.warning("agent drawing cache write failed (%s)", type(exc).__name__)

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


def _encode_image(image: RenderedToolImage) -> dict[str, object]:
    return {
        "data": base64.b64encode(image.data).decode("ascii"),
        "mime_type": image.mime_type,
        "width": image.width,
        "height": image.height,
        "sha256": image.sha256,
    }


def _decode_image(raw: object) -> RenderedToolImage | None:
    """A cached picture whose bytes still match their hash, else ``None``."""
    if not isinstance(raw, dict):
        return None
    try:
        data = base64.b64decode(str(raw["data"]), validate=True)
        image = RenderedToolImage(
            data=data,
            mime_type=str(raw["mime_type"]),
            width=int(raw["width"]),
            height=int(raw["height"]),
            sha256=str(raw["sha256"]),
        )
    except (KeyError, TypeError, ValueError, binascii.Error):
        return None
    if hashlib.sha256(data).hexdigest() != image.sha256:
        return None
    return image


def _encode_svg_render(render: _SvgRender) -> dict[str, object]:
    return {
        "report": asdict(render.report),
        "source_sha256": render.source_sha256,
        "image": None if render.image is None else _encode_image(render.image),
    }


def _decode_svg_render(raw: object) -> _SvgRender | None:
    """A cached render, or ``None`` (a miss) for anything malformed."""
    if not isinstance(raw, dict):
        return None
    try:
        report = SvgRenderReport(**cast(dict[str, Any], raw["report"]))
        source_sha256 = str(raw["source_sha256"])
    except (KeyError, TypeError, ValueError):
        return None
    image = None
    if raw.get("image") is not None:
        image = _decode_image(raw["image"])
        if image is None:
            return None
    if report.status == "ok" and image is None:
        return None
    return _SvgRender(image, report, source_sha256)


__all__ = [
    "DEFAULT_CACHE_BYTES",
    "SHARED_TOOL_IMAGE_CACHE",
    "RenderedToolImage",
    "SvgReadOutcome",
    "ToolImageCache",
    "ToolImageRenderError",
    "ToolImageService",
    "render_tool_image",
    "svg_tool_image",
]
