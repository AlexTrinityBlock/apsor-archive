"""Consumer-owned ports for the image bytes that ``read_file`` shows the model."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from app.module.agent.domain.agent_domain import TranscriptEntry
from app.module.agent.domain.tool_image_domain import ToolImageRef
from app.shared.spooled_file import SpooledFile
from app.shared.svg_render import SvgRendering

# JSON values the render cache stores (the shared cache's value type).
type RenderCacheValue = dict[str, object] | list[object] | str | int | float | bool | None


@dataclass(frozen=True)
class StoredThumbnail:
    """A file's ready stored thumbnail and the hash of its bytes."""

    data: bytes
    sha256: str


class ToolImageReaderProtocol(Protocol):
    """Read one account's own archive image bytes inside its RLS session.

    Originals are never read into one buffer: they stream through the
    storage API into a spooled temporary file that the renderer opens by
    path. Implementations resolve the file through the owner-scoped file repository,
    so another account's file, a shared-with-me file, or an unknown id raises
    the knowledge slice's not-found error exactly like ``read_file``.
    """

    def spool_original(
        self,
        file_id: int,
        *,
        max_bytes: int,
    ) -> AbstractAsyncContextManager[SpooledFile]:
        """Stream the original into a private temp file, removed on exit."""
        ...

    async def read_thumbnail(self, file_id: int) -> StoredThumbnail | None: ...

    async def original_hash(self, file_id: int) -> str:
        """Resolve the owner's file and return its content hash, reading no bytes.

        This is the authorization step before any rendered-drawing cache
        lookup: another account's file raises the not-found error here.
        """
        ...


class SvgRendererProtocol(Protocol):
    """The knowledge slice's sandboxed SVG renderer, at the agent's size tier."""

    @property
    def version(self) -> str:
        """Renderer name and version; part of every cache key."""
        ...

    def render(self, data: bytes | None) -> SvgRendering:
        """Render SVG bytes (``None`` when over the size limit); blocking."""
        ...


class RenderCacheProtocol(Protocol):
    """The shared JSON cache (Valkey, falling back to process memory)."""

    async def get_json(self, key: str) -> RenderCacheValue | None: ...

    async def set_json(self, key: str, value: RenderCacheValue, ttl_seconds: int) -> None: ...


class ToolImageReaderScopeProtocol(Protocol):
    """Open a short owner-scoped session and its image reader."""

    def __call__(self) -> AbstractAsyncContextManager[ToolImageReaderProtocol]: ...


class ToolImageServiceProtocol(Protocol):
    """Materialize the images that earlier image ``read_file`` results showed.

    Chat uploads use the same renderer: ``render_upload`` at send time and
    ``replay_refs`` on every later provider call.
    """

    async def render_upload(self, file_id: int) -> ToolImageRef: ...

    async def replay_refs(
        self,
        refs: Sequence[ToolImageRef],
    ) -> dict[ToolImageRef, bytes | None]: ...

    async def enrich_transcript(
        self,
        entries: Sequence[TranscriptEntry],
        *,
        vision_enabled: bool,
    ) -> list[TranscriptEntry]: ...


__all__ = [
    "RenderCacheProtocol",
    "RenderCacheValue",
    "StoredThumbnail",
    "SvgRendererProtocol",
    "ToolImageReaderProtocol",
    "ToolImageReaderScopeProtocol",
    "ToolImageServiceProtocol",
]
