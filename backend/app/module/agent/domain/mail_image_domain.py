"""Inline images in the agent's HTML mail (archive-tools-v48): placeholders and compression.

The model never writes image bytes or Content-IDs. In an HTML body of
``gmail_send`` or ``gmail_draft`` it writes one of three placeholders as an
``<img>`` source:

- ``archive:file/<file_id>``: an image file of the person's own File Library;
- ``archive:avatar``: the portrait of whoever speaks in the run (the speaking
  librarian's own portrait, or the archive's default avatar for the plain
  assistant);
- ``archive:user-avatar`` (archive-tools-v49): the person's own profile
  picture, the account's avatar. An account without one gets its name as
  bold text instead (``replace_image_elements`` with ``name_fallback``): no image is attached.

``find_placeholders`` checks the body and lists the distinct images in order
of first use; ``rewrite_sources`` replaces each placeholder with its
``cid:`` reference. ``compress_image`` is the always-on, blocking re-encode
(callers run it in a worker thread): EXIF orientation applied, every piece of
metadata dropped, the long edge at most ``MAX_EDGE`` pixels (never
upscaled), JPEG unless the picture has real transparency, then PNG.
``compress_avatar`` is the smaller encode for both avatars: at most
``AVATAR_EDGE`` pixels, a full-colour RGBA PNG when transparent (never a
palette PNG), so a signature-sized portrait stays about 30 KB.
"""

import html as html_lib
import re
import struct
import uuid
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
from typing import Final

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from app.shared.spooled_file import BinarySource, seekable_input

PLACEHOLDER_PREFIX = "archive:"
AVATAR_PLACEHOLDER = "archive:avatar"
USER_AVATAR_PLACEHOLDER = "archive:user-avatar"
FILE_PLACEHOLDER_PREFIX = "archive:file/"
MAX_INLINE_IMAGES = 10
MAX_IMAGE_BYTES = 1_500_000
MAX_TOTAL_BYTES = 5_000_000
# The largest original read for one inline image.
MAX_SOURCE_BYTES = 40 * 1024 * 1024
MAX_SOURCE_PIXELS = 40_000_000
MAX_EDGE = 1600
JPEG_QUALITY = 82
# The portrait is shown signature-sized; this keeps it sharp at twice that.
AVATAR_EDGE = 128

# The one smaller try when the first encode is over MAX_IMAGE_BYTES.
RETRY_EDGE = 1200
RETRY_JPEG_QUALITY = 70
# Content-IDs are random and carry a fixed suffix that is not a host name.
CID_SUFFIX = "@apsor"

# One img start tag, with quoted attribute values that may hold ">".
_IMG_TAG = re.compile(r"""<img\b(?:[^>"']|"[^"]*"|'[^']*')*>""", re.IGNORECASE)
NAME_FALLBACK_STYLE = "font-weight:600"
_FILE_PLACEHOLDER = re.compile(r"^archive:file/([1-9][0-9]{0,17})$")
_ACCEPTED_FORMATS = frozenset({"JPEG", "MPO", "PNG", "WEBP", "GIF", "AVIF", "BMP"})
_SRGB = ImageCms.createProfile("sRGB")


class MailImageError(ValueError):
    """A placeholder or an image the message cannot carry; the text says why."""


@dataclass(frozen=True)
class ImageRef:
    """One distinct placeholder: ``file`` (with ``file_id``), ``avatar``, or ``user_avatar``."""

    kind: str
    file_id: int | None = None

    @property
    def placeholder(self) -> str:
        if self.kind == "avatar":
            return AVATAR_PLACEHOLDER
        if self.kind == "user_avatar":
            return USER_AVATAR_PLACEHOLDER
        return f"{FILE_PLACEHOLDER_PREFIX}{self.file_id}"

    @property
    def is_avatar(self) -> bool:
        """Either avatar: compressed small with ``compress_avatar``."""
        return self.kind in {"avatar", "user_avatar"}


@dataclass(frozen=True)
class CompressedImage:
    data: bytes
    mime_type: str
    width: int
    height: int

    @property
    def extension(self) -> str:
        return ".png" if self.mime_type == "image/png" else ".jpg"


class _ImageSources(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sources: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            for name, value in attrs:
                if name == "src":
                    self.sources.append((value or "").strip())

    handle_startendtag = handle_starttag


def _image_sources(html: str) -> list[str]:
    parser = _ImageSources()
    parser.feed(html)
    parser.close()
    return parser.sources


def find_placeholders(body: str, *, html: bool) -> list[ImageRef]:
    """The distinct images a body embeds, in order of first use.

    Refuses a placeholder in a plain-text body or outside an ``<img>``
    source, an unknown ``archive:`` source, a ``cid:`` or ``data:`` source
    the model wrote itself, and more than ``MAX_INLINE_IMAGES`` images.
    """
    mentions = body.lower().count(PLACEHOLDER_PREFIX)
    if not html:
        if any(
            marker in body
            for marker in (FILE_PLACEHOLDER_PREFIX, AVATAR_PLACEHOLDER, USER_AVATAR_PLACEHOLDER)
        ):
            raise MailImageError(
                "Images can only be embedded in an HTML body: set html to true and put "
                "each placeholder in an img element's src."
            )
        return []
    refs: dict[ImageRef, None] = {}
    placed = 0
    for source in _image_sources(body):
        lowered = source.lower()
        if lowered.startswith(("cid:", "data:")):
            raise MailImageError(
                f"An image source of {source[:5]!r} cannot be used here. Write "
                "archive:file/<file_id> for an image from the File Library, "
                "archive:avatar for your portrait, or archive:user-avatar for the "
                "person's profile picture; the images are attached for you."
            )
        if not lowered.startswith(PLACEHOLDER_PREFIX):
            continue
        placed += lowered.count(PLACEHOLDER_PREFIX)
        if source == AVATAR_PLACEHOLDER:
            refs[ImageRef("avatar")] = None
            continue
        if source == USER_AVATAR_PLACEHOLDER:
            refs[ImageRef("user_avatar")] = None
            continue
        match = _FILE_PLACEHOLDER.fullmatch(source)
        if match is None:
            raise MailImageError(
                f"{source[:80]!r} is not an image placeholder. Use archive:file/<file_id> "
                "with a file id from the File Library, archive:avatar, or "
                "archive:user-avatar."
            )
        refs[ImageRef("file", int(match.group(1)))] = None
    if mentions > placed:
        raise MailImageError(
            "An archive: placeholder appears outside an img element's src. Placeholders "
            "work only as the src of an img element; remove the others."
        )
    # The person's avatar may turn out to be text (no profile picture), so the
    # cap is checked here without it and again on the attached images.
    check_image_count(sum(1 for ref in refs if ref.kind != "user_avatar"))
    return list(refs)


def check_image_count(count: int) -> None:
    """Refuse more than ``MAX_INLINE_IMAGES`` distinct embedded images."""
    if count > MAX_INLINE_IMAGES:
        raise MailImageError(
            f"The message embeds {count} different images; at most "
            f"{MAX_INLINE_IMAGES} can be embedded in one message."
        )


def name_fallback(name: str) -> str:
    """The HTML that stands in for a missing avatar: the name, escaped, in bold."""
    return f'<span style="{NAME_FALLBACK_STYLE}">{html_lib.escape(name, quote=True)}</span>'


def replace_image_elements(body: str, placeholder: str, replacement: str) -> str:
    """Replace every img element whose src is exactly ``placeholder`` with ``replacement``.

    The whole element goes (its alt and other attributes too); ``replacement``
    is inserted as given. Any img this does not recognise keeps its
    placeholder, and ``rewrite_sources`` then refuses the body rather than
    send it.
    """

    def swap(match: re.Match[str]) -> str:
        sources = _image_sources(match.group(0))
        return replacement if sources == [placeholder] else match.group(0)

    return _IMG_TAG.sub(swap, body)


def new_content_id() -> str:
    """A random Content-ID (without the angle brackets)."""
    return f"{uuid.uuid4().hex}{CID_SUFFIX}"


def _source_pattern(placeholder: str) -> re.Pattern[str]:
    """An attribute value that is exactly ``placeholder``: quoted or unquoted."""
    escaped = re.escape(placeholder)
    return re.compile(
        r"""(?P<quote>["'])\s*""" + escaped + r"""\s*(?P=quote)"""
        r"|(?P<equals>=\s*)" + escaped + r"(?=[\s/>])"
    )


def count_sources(body: str, placeholder: str) -> int:
    """How many attribute values in ``body`` are exactly ``placeholder``."""
    return sum(1 for _ in _source_pattern(placeholder).finditer(body))


def rewrite_sources(body: str, content_ids: Mapping[str, Sequence[str]]) -> str:
    """Replace each placeholder source with ``cid:`` and a Content-ID of its own.

    ``content_ids`` gives, per placeholder, one Content-ID for each of its uses
    in document order (``count_sources``): an image used twice is attached
    twice, because the Gmail app leaves the second reference to one inline
    part as a broken image until the message is reopened. Only an attribute
    value that is exactly a placeholder (quoted with ``"`` or ``'``, or
    unquoted) is replaced; ``find_placeholders`` already refused any other
    mention, so none may be left afterwards.
    """
    for placeholder, ids in content_ids.items():
        remaining = iter(ids)
        last = ids[-1] if ids else ""

        def swap(
            match: re.Match[str], remaining: Iterator[str] = remaining, last: str = last
        ) -> str:
            content_id = next(remaining, last)
            if match.group("quote") is not None:
                quote = match.group("quote")
                return f"{quote}cid:{content_id}{quote}"
            return f'{match.group("equals")}"cid:{content_id}"'

        body = _source_pattern(placeholder).sub(swap, body)
    if PLACEHOLDER_PREFIX in body.lower():
        raise MailImageError(
            "A placeholder could not be replaced; write each img src as "
            'src="archive:file/<file_id>", src="archive:avatar", or '
            'src="archive:user-avatar".'
        )
    return body


def _has_transparency(image: Image.Image) -> bool:
    if image.mode == "P" and "transparency" in image.info:
        image = image.convert("RGBA")
    if image.mode in {"RGBA", "LA", "PA"}:
        low = image.getchannel("A").getextrema()[0]
        return isinstance(low, int | float) and low < 255
    return False


def _to_srgb(image: Image.Image) -> Image.Image:
    """Convert pixels with an embedded colour profile to sRGB (the profile is then dropped)."""
    profile = image.info.get("icc_profile")
    if not profile or image.mode not in {"RGB", "RGBA", "CMYK"}:
        return image
    try:
        source = ImageCms.ImageCmsProfile(BytesIO(profile))
        output_mode = "RGBA" if image.mode == "RGBA" else "RGB"
        converted = ImageCms.profileToProfile(image, source, _SRGB, outputMode=output_mode)
    except (ImageCms.PyCMSError, OSError, ValueError):
        return image
    return converted if converted is not None else image


def _decode(source: BinarySource) -> tuple[Image.Image, bool]:
    """The oriented picture in RGB or RGBA and whether it keeps transparency."""
    try:
        with Image.open(seekable_input(source)) as opened:
            if (opened.format or "").upper() not in _ACCEPTED_FORMATS:
                raise MailImageError(
                    "This picture's format cannot be embedded; use a JPEG, PNG, WebP, "
                    "GIF, AVIF, or BMP image."
                )
            width, height = opened.size
            if width * height > MAX_SOURCE_PIXELS:
                raise MailImageError("This picture has too many pixels to embed.")
            opened.seek(0)
            opened.load()
            oriented = ImageOps.exif_transpose(opened)
            oriented = _to_srgb(oriented)
            transparent = _has_transparency(oriented)
            picture = oriented.convert("RGBA" if transparent else "RGB")
    except MailImageError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as exc:
        raise MailImageError("This file could not be read as a picture.") from exc
    return picture, transparent


def _encode(picture: Image.Image, transparent: bool, edge: int, quality: int) -> CompressedImage:
    candidate = picture.copy()
    candidate.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    output = BytesIO()
    if transparent:
        candidate.save(output, format="PNG", optimize=True)
        mime_type = "image/png"
    else:
        candidate.save(output, format="JPEG", quality=quality, optimize=True, progressive=True)
        mime_type = "image/jpeg"
    return CompressedImage(
        data=output.getvalue(),
        mime_type=mime_type,
        width=candidate.width,
        height=candidate.height,
    )


def compress_image(source: BinarySource) -> CompressedImage:
    """Re-encode one picture for a mail; blocking (run it in a worker thread).

    Saving a new image carries no EXIF, GPS, ICC, XMP, or comment: only the
    pixels, converted to sRGB first when a profile came with them. One
    smaller, lower-quality encode is tried when the first is over
    ``MAX_IMAGE_BYTES``; a picture still too large is refused.
    """
    picture, transparent = _decode(source)
    compressed = _encode(picture, transparent, MAX_EDGE, JPEG_QUALITY)
    if len(compressed.data) > MAX_IMAGE_BYTES:
        compressed = _encode(picture, transparent, RETRY_EDGE, RETRY_JPEG_QUALITY)
    if len(compressed.data) > MAX_IMAGE_BYTES:
        raise MailImageError(
            f"This picture is still {len(compressed.data):,} bytes after compression; "
            f"one embedded image may be at most {MAX_IMAGE_BYTES:,} bytes."
        )
    return compressed


# A mid-tone parchment (#d9cfbf): opaque, and far from white.
AVATAR_BACKGROUND: Final = (0xD9, 0xCF, 0xBF)


def compress_avatar(source: BinarySource) -> CompressedImage:
    """Re-encode an avatar small; blocking (run it in a worker thread).

    The long edge is at most ``AVATAR_EDGE`` pixels and the result is always
    an opaque JPEG: a transparent portrait is flattened onto
    ``AVATAR_BACKGROUND`` first. Mobile mail clients mishandle a transparent
    PNG, and the Gmail app's dark mode inverts a picture that is mostly white
    (it reads as an icon), so the backdrop is a mid-tone parchment, like the
    background of a photograph.
    """
    picture, transparent = _decode(source)
    if transparent:
        flattened = Image.new("RGB", picture.size, AVATAR_BACKGROUND)
        flattened.paste(picture, mask=picture.getchannel("A"))
        picture = flattened
    return _encode(picture, False, AVATAR_EDGE, JPEG_QUALITY)


LIGHT_COLOR_SCHEME = (
    '<meta name="color-scheme" content="light only">'
    '<meta name="supported-color-schemes" content="light only">'
    "<style>:root { color-scheme: light only; }</style>"
)
LIGHT_FRAME_START = '<div style="background-color:#ffffff;color:#222222;">'
LIGHT_FRAME_END = "</div>"
_HEAD_START = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_HTML_START = re.compile(r"<html\b[^>]*>", re.IGNORECASE)
_BODY_START = re.compile(r"<body\b[^>]*>", re.IGNORECASE)
_BODY_END = re.compile(r"</body\s*>", re.IGNORECASE)


def _declared(body: str) -> str:
    """``color-scheme: light only`` at the start of ``<head>`` (or a new one)."""
    if "color-scheme" in body.lower():
        return body
    head = _HEAD_START.search(body)
    if head is not None:
        return body[: head.end()] + LIGHT_COLOR_SCHEME + body[head.end() :]
    root = _HTML_START.search(body)
    if root is not None:
        return body[: root.end()] + f"<head>{LIGHT_COLOR_SCHEME}</head>" + body[root.end() :]
    return LIGHT_COLOR_SCHEME + body


def _framed(body: str) -> str:
    """The content inside an explicit white frame unless ``<body>`` sets a background."""
    opening = _BODY_START.search(body)
    if opening is None:
        if _HTML_START.search(body) is not None:
            return body
        return LIGHT_FRAME_START + body + LIGHT_FRAME_END
    tag = opening.group(0).lower()
    if "background" in tag or "bgcolor" in tag:
        return body
    closings = list(_BODY_END.finditer(body))
    close_at = closings[-1].start() if closings else len(body)
    if close_at < opening.end():
        return body
    return (
        body[: opening.end()]
        + LIGHT_FRAME_START
        + body[opening.end() : close_at]
        + LIGHT_FRAME_END
        + body[close_at:]
    )


def light_color_scheme(body: str) -> str:
    """The HTML mail body kept light, so dark-mode clients keep its colours.

    Two parts. ``color-scheme: light only`` goes at the start of ``<head>``,
    in a new ``<head>`` right after ``<html>``, or before a fragment, unless
    the body already says anything about ``color-scheme``. And the content is
    wrapped in an explicit white background with dark text unless ``<body>``
    sets its own background: the Gmail app ignores the declaration and turns
    a mail with no background colour dark, inverting a mostly white picture
    such as a librarian's portrait with it.
    """
    return _framed(_declared(body))


def attachment_name(file_name: str, extension: str, copy: int = 0) -> str:
    """The inline part's file name: the original's stem with the sent extension.

    A later copy of a picture used more than once gets ``-2``, ``-3``, ... so
    no two parts of one message share a name.
    """
    stem = file_name.rsplit("/", 1)[-1].rsplit(".", 1)[0].strip() or "image"
    stem = "".join(char for char in stem if char.isprintable() and char not in '\r\n"\\')
    suffix = f"-{copy + 1}" if copy else ""
    return f"{stem[:80] or 'image'}{suffix}{extension}"


def distinct_copy(data: bytes, mime_type: str, copy: int) -> bytes:
    """The picture's bytes for its ``copy``-th use, never equal to another copy's.

    The Gmail app shows a later inline part whose bytes equal an earlier one
    as a broken image until the mail is reopened, so each later copy carries
    a short comment (``apsor copy N``; a JPEG COM segment after SOI, a PNG
    tEXt chunk after IHDR). The pixels are untouched; copy 0 is ``data``.
    """
    if copy == 0:
        return data
    note = f"apsor copy {copy + 1}".encode("ascii")
    if mime_type == "image/jpeg" and data[:2] == b"\xff\xd8":
        return data[:2] + b"\xff\xfe" + struct.pack(">H", len(note) + 2) + note + data[2:]
    if mime_type == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n":
        body = b"tEXt" + b"Comment\x00" + note
        chunk = struct.pack(">I", len(body) - 4) + body + struct.pack(">I", zlib.crc32(body))
        return data[:33] + chunk + data[33:]
    return data


__all__ = [
    "AVATAR_BACKGROUND",
    "AVATAR_EDGE",
    "AVATAR_PLACEHOLDER",
    "FILE_PLACEHOLDER_PREFIX",
    "JPEG_QUALITY",
    "LIGHT_COLOR_SCHEME",
    "LIGHT_FRAME_END",
    "LIGHT_FRAME_START",
    "MAX_EDGE",
    "MAX_IMAGE_BYTES",
    "MAX_INLINE_IMAGES",
    "MAX_SOURCE_BYTES",
    "MAX_TOTAL_BYTES",
    "USER_AVATAR_PLACEHOLDER",
    "CompressedImage",
    "ImageRef",
    "MailImageError",
    "attachment_name",
    "check_image_count",
    "compress_avatar",
    "compress_image",
    "count_sources",
    "distinct_copy",
    "find_placeholders",
    "light_color_scheme",
    "name_fallback",
    "new_content_id",
    "replace_image_elements",
    "rewrite_sources",
]
