"""Approximate provider token cost of inline images, without a tokenizer.

Provider requests carry images as ``data:<mime>;base64,...`` URLs. Counting the
base64 characters as text would charge a 300 KB JPEG like 130,000 tokens; the
providers really charge by pixel area. This module reads only the image header
(PNG, JPEG, WebP, GIF) from a short base64 prefix and applies the common
"about one token per 750 pixels after fitting the long edge" rule. An image
whose size cannot be read is charged a fixed conservative amount.

Everything here is deterministic and offline: identical inputs always give
identical estimates.
"""

import base64
import binascii
import math

# Providers downscale larger images to about this long edge before charging.
IMAGE_TOKEN_MAX_EDGE = 1568
IMAGE_PIXELS_PER_TOKEN = 750
MIN_IMAGE_TOKENS = 85
# Charged when the header cannot be read: a full-size image at the cap.
UNKNOWN_IMAGE_TOKENS = 1_600
# Base64 characters decoded to find the header (a multiple of 4: 48 KiB).
_HEADER_PREFIX_CHARS = 65_536
_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)
_JPEG_STANDALONE_MARKERS = frozenset({0x01, *range(0xD0, 0xDA)})


def estimate_image_tokens(width: int, height: int) -> int:
    """Return the approximate input tokens of one ``width`` x ``height`` image."""
    if width <= 0 or height <= 0:
        return UNKNOWN_IMAGE_TOKENS
    longest = max(width, height)
    if longest > IMAGE_TOKEN_MAX_EDGE:
        scale = IMAGE_TOKEN_MAX_EDGE / longest
        width = max(1, round(width * scale))
        height = max(1, round(height * scale))
    return max(MIN_IMAGE_TOKENS, math.ceil(width * height / IMAGE_PIXELS_PER_TOKEN))


def data_url_image_tokens(url: str) -> int:
    """Return the approximate tokens of one inline image data URL."""
    size = data_url_image_size(url)
    if size is None:
        return UNKNOWN_IMAGE_TOKENS
    return estimate_image_tokens(*size)


def data_url_image_size(url: str) -> tuple[int, int] | None:
    """Read ``(width, height)`` from a base64 image data URL's header bytes."""
    if not url.startswith("data:"):
        return None
    header, separator, payload = url.partition(",")
    if not separator or ";base64" not in header:
        return None
    prefix = payload[:_HEADER_PREFIX_CHARS]
    prefix = prefix[: len(prefix) - len(prefix) % 4]
    try:
        head = base64.b64decode(prefix, validate=False)
    except (binascii.Error, ValueError):
        return None
    return image_size(head)


def image_size(data: bytes) -> tuple[int, int] | None:
    """Return ``(width, height)`` from the first bytes of a PNG/JPEG/WebP/GIF."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return _positive(
            int.from_bytes(data[16:20], "big"),
            int.from_bytes(data[20:24], "big"),
        )
    if data.startswith(b"\xff\xd8"):
        return _jpeg_size(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp_size(data)
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return _positive(
            int.from_bytes(data[6:8], "little"),
            int.from_bytes(data[8:10], "little"),
        )
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    index = 2
    length = len(data)
    while index + 1 < length:
        if data[index] != 0xFF:
            return None
        marker = data[index + 1]
        if marker == 0xFF:
            index += 1
            continue
        if marker in _JPEG_STANDALONE_MARKERS:
            index += 2
            continue
        if index + 4 > length:
            return None
        segment = int.from_bytes(data[index + 2 : index + 4], "big")
        if marker in _JPEG_SOF_MARKERS:
            if index + 9 > length:
                return None
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return _positive(width, height)
        if segment < 2:
            return None
        index += 2 + segment
    return None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8 " and len(data) >= 30:
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return _positive(width, height)
    if chunk == b"VP8L" and len(data) >= 25:
        b0, b1, b2, b3 = data[21], data[22], data[23], data[24]
        width = 1 + (((b1 & 0x3F) << 8) | b0)
        height = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
        return _positive(width, height)
    if chunk == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return _positive(width, height)
    return None


def _positive(width: int, height: int) -> tuple[int, int] | None:
    if width <= 0 or height <= 0:
        return None
    return width, height


__all__ = [
    "IMAGE_PIXELS_PER_TOKEN",
    "IMAGE_TOKEN_MAX_EDGE",
    "MIN_IMAGE_TOKENS",
    "UNKNOWN_IMAGE_TOKENS",
    "data_url_image_size",
    "data_url_image_tokens",
    "estimate_image_tokens",
    "image_size",
]
