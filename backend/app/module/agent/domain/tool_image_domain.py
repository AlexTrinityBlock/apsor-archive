"""Pure rules for images that a ``read_file`` result shows the model.

A ``read_file`` result on an image file is stored like every other tool result: its
provider-facing ``model`` message is plain text, and its UI ``data`` carries an
``image_ref``. The ref names the archive file, which rendition was shown, and
the hash of the source bytes; it never contains image bytes. At provider-call
time the agent re-renders the same rendition from the same immutable source
(a file version's original, or its stored thumbnail), so the tool message
becomes ``[text, image]`` with identical bytes on every later step and turn.
That keeps the provider context append-only for the KV cache, keeps archive
bytes out of the transcript, and lets a deleted file degrade to a text note
instead of a broken history.
"""

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from app.module.agent.domain.agent_domain import KIND_TOOL_RESULT, TranscriptEntry

# Archive files read_file can show as images: the image types ingestion accepts.
IMAGE_FILE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
# read_image=true: long edge and encoded-size cap of the JPEG the model receives.
READ_IMAGE_MAX_EDGE = 1568
READ_IMAGE_MAX_BYTES = 1_200_000
# read_image=false on an image file: a small thumbnail beside the text.
IMAGE_THUMBNAIL_MAX_EDGE = 256
IMAGE_THUMBNAIL_MAX_BYTES = 64_000
# An image uploaded with a chat message, shown to a model that can see images:
# the long edge the retired temporary chat images were downscaled to, and the
# same encoded-size cap as a ``read_file`` image.
CHAT_UPLOAD_IMAGE_MAX_EDGE = 2048
CHAT_UPLOAD_IMAGE_MAX_BYTES = READ_IMAGE_MAX_BYTES
# Originals larger than this are not decoded for the agent.
IMAGE_MAX_SOURCE_BYTES = 40 * 1024 * 1024
# Bump when the renderer's output bytes change, so cached renditions miss.
TOOL_IMAGE_RENDER_VERSION = 1
TOOL_IMAGE_MIME_TYPE = "image/jpeg"
TOOL_IMAGE_DATA_KEY = "image_ref"

# SVG drawings (read_file with read_image=true) are rendered by the knowledge
# slice's sandboxed resvg child to PNG; see app.shared.svg_render.
SVG_RENDER_MIME_TYPE = "image/png"
# Rendered drawings are cached in the shared Valkey cache (memory fallback) for
# an hour; a render larger than this is not cached and is drawn again on use.
SVG_RENDER_CACHE_TTL_SECONDS = 3600
SVG_RENDER_CACHE_MAX_BYTES = 1_500_000
# A failed render (parse error, render error, timeout, too large) is
# remembered briefly, so a pathological file does not cost a render per read.
SVG_RENDER_FAILURE_TTL_SECONDS = 600
# What a replayed drawing showed (its bytes, by rendition hash) and which
# results fell back to the placeholder, so a replay never flips between them.
SVG_REPLAY_TTL_SECONDS = 24 * 3600
SVG_REPLAY_PLACEHOLDER_TTL_SECONDS = 7 * 24 * 3600
# A rendered PNG over this is re-encoded as JPEG within the same budget, so
# every attached drawing fits the cache cap and the raster read budget.
SVG_RENDER_MAX_PNG_BYTES = READ_IMAGE_MAX_BYTES

ImageVariant = Literal["full", "thumbnail", "svg", "upload"]
ImageSource = Literal["original", "stored_thumbnail"]

# Notes that replace the image part when it cannot be shown at replay. They are
# fixed English so the provider prefix stays deterministic.
TOOL_IMAGE_UNAVAILABLE_TEXT = (
    "[The image this result attached can no longer be loaded; rely on the text "
    "above.]"
)
TOOL_IMAGE_NO_VISION_TEXT = (
    "[The image this result attached is not shown because the current model "
    "cannot see images; rely on the text above.]"
)


@dataclass(frozen=True)
class ToolImageRef:
    """Where one shown image comes from, persisted in tool-result ``data``."""

    file_id: int
    variant: ImageVariant
    source: ImageSource
    source_sha256: str
    mime_type: str
    width: int
    height: int
    size_bytes: int
    sha256: str
    render_version: int = TOOL_IMAGE_RENDER_VERSION

    def to_data(self) -> dict[str, Any]:
        """Return the JSON copy stored under ``data.image_ref``."""
        return {
            "file_id": self.file_id,
            "variant": self.variant,
            "source": self.source,
            "source_sha256": self.source_sha256,
            "mime_type": self.mime_type,
            "width": self.width,
            "height": self.height,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "render_version": self.render_version,
        }

    @classmethod
    def from_data(cls, raw: object) -> "ToolImageRef | None":
        """Parse a stored ref; anything malformed is ``None`` (no image)."""
        if not isinstance(raw, Mapping):
            return None
        file_id = raw.get("file_id")
        variant = raw.get("variant")
        source = raw.get("source")
        source_sha256 = raw.get("source_sha256")
        mime_type = raw.get("mime_type")
        sha256 = raw.get("sha256")
        render_version = raw.get("render_version")
        numbers = [raw.get(key) for key in ("width", "height", "size_bytes")]
        if not (isinstance(file_id, int) and file_id > 0):
            return None
        if variant not in ("full", "thumbnail", "svg", "upload") or source not in (
            "original",
            "stored_thumbnail",
        ):
            return None
        texts = (source_sha256, mime_type, sha256)
        if not all(isinstance(value, str) and value for value in texts):
            return None
        if not all(isinstance(value, int) and value > 0 for value in numbers):
            return None
        if not isinstance(render_version, int):
            return None
        width, height, size_bytes = cast(list[int], numbers)
        return cls(
            file_id=file_id,
            variant=cast(ImageVariant, variant),
            source=cast(ImageSource, source),
            source_sha256=cast(str, source_sha256),
            mime_type=cast(str, mime_type),
            width=width,
            height=height,
            size_bytes=size_bytes,
            sha256=cast(str, sha256),
            render_version=render_version,
        )


@dataclass(frozen=True)
class RenditionSpec:
    """The size limits of one rendition."""

    max_edge: int
    max_bytes: int


RENDITIONS: dict[ImageVariant, RenditionSpec] = {
    "full": RenditionSpec(READ_IMAGE_MAX_EDGE, READ_IMAGE_MAX_BYTES),
    "thumbnail": RenditionSpec(IMAGE_THUMBNAIL_MAX_EDGE, IMAGE_THUMBNAIL_MAX_BYTES),
    "upload": RenditionSpec(CHAT_UPLOAD_IMAGE_MAX_EDGE, CHAT_UPLOAD_IMAGE_MAX_BYTES),
}


def is_image_file(extension: str) -> bool:
    """Whether ``read_file`` can show a file with this extension as an image."""
    return extension.lower() in IMAGE_FILE_EXTENSIONS


def tool_image_ref(entry: TranscriptEntry) -> ToolImageRef | None:
    """Return the image ref of one tool-result entry, if it shows an image."""
    if entry.kind != KIND_TOOL_RESULT or not isinstance(entry.data, dict):
        return None
    return ToolImageRef.from_data(entry.data.get(TOOL_IMAGE_DATA_KEY))


def image_data_url(mime_type: str, data: bytes) -> str:
    """Encode bytes as the inline data URL every provider adapter accepts."""
    return f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}"


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"


def image_mime_type(data: bytes, fallback: str) -> str:
    """The MIME type of the bytes actually sent, from their signature.

    A replay may return a different encoding than the stored ref recorded
    (for example a drawing re-encoded as JPEG), so the data URL always names
    what the bytes are; ``fallback`` covers any other format.
    """
    if data.startswith(_PNG_SIGNATURE):
        return "image/png"
    if data.startswith(_JPEG_SIGNATURE):
        return "image/jpeg"
    return fallback


def apply_tool_images(
    entries: Sequence[TranscriptEntry],
    images: Mapping[int, bytes | None],
    *,
    vision_enabled: bool,
) -> list[TranscriptEntry]:
    """Return entries whose image tool results carry ``[text, image]`` content.

    ``images`` maps an entry id to the rendered bytes, or ``None`` when they
    could not be loaded. The stored text stays the first part byte for byte;
    only the second part differs: the image, or a fixed note when it cannot be
    loaded or the current model cannot see images. The input is not mutated.
    """
    enriched: list[TranscriptEntry] = []
    for entry in entries:
        ref = tool_image_ref(entry)
        if ref is None:
            enriched.append(entry)
            continue
        if not vision_enabled:
            extra: dict[str, Any] = {"type": "text", "text": TOOL_IMAGE_NO_VISION_TEXT}
        else:
            data = images.get(entry.id)
            if data is None:
                extra = {"type": "text", "text": TOOL_IMAGE_UNAVAILABLE_TEXT}
            else:
                mime_type = image_mime_type(data, ref.mime_type)
                extra = {
                    "type": "image_url",
                    "image_url": {"url": image_data_url(mime_type, data)},
                }
        messages = [dict(message) for message in entry.messages]
        changed = False
        for message in messages:
            content = message.get("content")
            if message.get("role") != "tool" or not isinstance(content, str):
                continue
            message["content"] = [{"type": "text", "text": content}, extra]
            changed = True
            break
        enriched.append(replace(entry, messages=tuple(messages)) if changed else entry)
    return enriched


__all__ = [
    "CHAT_UPLOAD_IMAGE_MAX_BYTES",
    "CHAT_UPLOAD_IMAGE_MAX_EDGE",
    "IMAGE_FILE_EXTENSIONS",
    "IMAGE_MAX_SOURCE_BYTES",
    "IMAGE_THUMBNAIL_MAX_BYTES",
    "IMAGE_THUMBNAIL_MAX_EDGE",
    "READ_IMAGE_MAX_BYTES",
    "READ_IMAGE_MAX_EDGE",
    "RENDITIONS",
    "SVG_RENDER_CACHE_MAX_BYTES",
    "SVG_RENDER_CACHE_TTL_SECONDS",
    "SVG_RENDER_FAILURE_TTL_SECONDS",
    "SVG_RENDER_MAX_PNG_BYTES",
    "SVG_RENDER_MIME_TYPE",
    "SVG_REPLAY_PLACEHOLDER_TTL_SECONDS",
    "SVG_REPLAY_TTL_SECONDS",
    "TOOL_IMAGE_DATA_KEY",
    "TOOL_IMAGE_MIME_TYPE",
    "TOOL_IMAGE_NO_VISION_TEXT",
    "TOOL_IMAGE_RENDER_VERSION",
    "TOOL_IMAGE_UNAVAILABLE_TEXT",
    "ImageSource",
    "ImageVariant",
    "RenditionSpec",
    "ToolImageRef",
    "apply_tool_images",
    "image_data_url",
    "image_mime_type",
    "is_image_file",
    "tool_image_ref",
]
