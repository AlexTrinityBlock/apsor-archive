"""Decode, sanitize, crop, and re-encode one uploaded avatar as a small WebP.

The function is synchronous and CPU-bound; the service runs it in a worker
thread. The format is identified from the bytes, never from the file name or
the client's content type. EXIF orientation is applied to the pixels, and the
re-encode drops EXIF, ICC, XMP, and every other metadata block. An animated
GIF or WebP keeps only its first frame.

This mirrors the knowledge slice's thumbnail encoder (pixel-count check before
decoding, quality steps under a byte budget, WebP ``method=6``) but lives in
the auth slice because slices may not import each other's services.
"""

import warnings
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from app.module.auth.domain.avatar_domain import (
    AVATAR_ACCEPTED_FORMATS,
    AVATAR_EDGE,
    AVATAR_FALLBACK_EDGE,
    AVATAR_HARD_LIMIT_BYTES,
    AVATAR_MAX_SOURCE_PIXELS,
    AVATAR_QUALITY_STEPS,
    AVATAR_TARGET_BYTES,
)
from app.module.auth.exception.domain_error import AvatarUnsupportedError
from app.shared.spooled_file import BinarySource, seekable_input


@dataclass(frozen=True)
class EncodedAvatar:
    """One sanitized square WebP ready for storage."""

    data: bytes
    edge: int


def encode_avatar(source: BinarySource) -> EncodedAvatar:
    """Return a center-cropped square WebP within the avatar byte budget."""
    image = _decode(source)
    best: EncodedAvatar | None = None
    for edge in (AVATAR_EDGE, AVATAR_FALLBACK_EDGE):
        square = ImageOps.fit(image, (edge, edge), Image.Resampling.LANCZOS)
        for quality in AVATAR_QUALITY_STEPS:
            encoded = _encode_webp(square, quality)
            if best is None or len(encoded) < len(best.data):
                best = EncodedAvatar(data=encoded, edge=edge)
            if len(encoded) <= AVATAR_TARGET_BYTES:
                return EncodedAvatar(data=encoded, edge=edge)
    if best is None or len(best.data) > AVATAR_HARD_LIMIT_BYTES:
        raise AvatarUnsupportedError()
    return best


def _decode(source: BinarySource) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(seekable_input(source)) as opened:
                if (opened.format or "").upper() not in AVATAR_ACCEPTED_FORMATS:
                    raise AvatarUnsupportedError()
                width, height = opened.size
                if width <= 0 or height <= 0 or width * height > AVATAR_MAX_SOURCE_PIXELS:
                    raise AvatarUnsupportedError()
                # JPEG draft decoding skips most of the work for large photos.
                opened.draft("RGB", (AVATAR_EDGE * 2, AVATAR_EDGE * 2))
                opened.seek(0)
                opened.load()
                oriented = ImageOps.exif_transpose(opened)
                has_alpha = oriented.mode in {"RGBA", "LA", "PA"} or (
                    oriented.mode == "P" and "transparency" in oriented.info
                )
                return oriented.convert("RGBA" if has_alpha else "RGB")
    except AvatarUnsupportedError:
        raise
    except (
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
    ) as exc:
        raise AvatarUnsupportedError() from exc


def _encode_webp(image: Image.Image, quality: int) -> bytes:
    output = BytesIO()
    image.save(output, format="WEBP", quality=quality, method=6)
    return output.getvalue()


__all__ = ["EncodedAvatar", "encode_avatar"]
