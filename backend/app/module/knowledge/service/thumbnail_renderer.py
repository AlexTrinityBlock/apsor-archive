"""Render one original into a tiny WebP thumbnail.

Every function here is synchronous and CPU-bound; callers run it on the
bounded extraction executor. Images, PDF page one, and embedded Office or
OpenDocument previews are decoded, and SVG drawings are rasterized in a
sandboxed child process (``svg_rasterizer``); text, Markdown, CSV, spreadsheets, and
Office files without a usable embedded preview are drawn as a snapshot of their
first lines, cells, or slide. A file with nothing to show returns ``None``; a
candidate that cannot be decoded raises ``ThumbnailRenderError`` with a stable
code. Re-encoding through Pillow also drops EXIF and other metadata.
"""

import csv
import warnings
import zipfile
from collections.abc import Callable, Iterable
from io import BytesIO
from typing import Any

import pypdfium2 as pdfium
from docx import Document
from PIL import Image, ImageOps, UnidentifiedImageError
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.shapes.group import GroupShape

from app.module.knowledge.domain.thumbnail_domain import (
    CSV_SNAPSHOT_EXTENSIONS,
    DOCX_SNAPSHOT_EXTENSIONS,
    IMAGE_THUMBNAIL_EXTENSIONS,
    MARKDOWN_SNAPSHOT_EXTENSIONS,
    MAX_EMBEDDED_PREVIEW_BYTES,
    MAX_SOURCE_PIXELS,
    OFFICE_PREVIEW_PARTS,
    OFFICE_THUMBNAIL_EXTENSIONS,
    OPENDOCUMENT_PREVIEW_PARTS,
    OPENDOCUMENT_THUMBNAIL_EXTENSIONS,
    PDF_THUMBNAIL_EXTENSIONS,
    PPTX_SNAPSHOT_EXTENSIONS,
    SNAPSHOT_DOCUMENT_PARAGRAPHS,
    SNAPSHOT_MAX_LINE_CHARS,
    SNAPSHOT_MAX_LINES,
    SNAPSHOT_TABLE_COLUMNS,
    SNAPSHOT_TABLE_ROWS,
    SNAPSHOT_TEXT_HEAD_BYTES,
    SPREADSHEET_SNAPSHOT_EXTENSIONS,
    SVG_THUMBNAIL_EXTENSIONS,
    TEXT_SNAPSHOT_EXTENSIONS,
    THUMBNAIL_FALLBACK_EDGE,
    THUMBNAIL_HARD_LIMIT_BYTES,
    THUMBNAIL_MAX_EDGE,
    THUMBNAIL_QUALITY_STEPS,
    THUMBNAIL_TARGET_BYTES,
    RenderedThumbnail,
    SnapshotLine,
    ThumbnailRenderError,
    has_snapshot_text,
    markdown_snapshot_lines,
    plain_snapshot_lines,
    pretty_json_text,
)
from app.module.knowledge.exception.domain_error import KnowledgeError
from app.module.knowledge.service.pdfium_lock import PDFIUM_RENDER_LOCK
from app.module.knowledge.service.spreadsheet_extractor import extract_spreadsheet_preview
from app.module.knowledge.service.svg_rasterizer import rasterize_svg, read_svg_source
from app.module.knowledge.service.thumbnail_snapshot import draw_page, draw_slide, draw_table
from app.shared.spooled_file import BinarySource, native_source, open_binary, seekable_input

ThumbnailRenderer = Callable[[BinarySource, str], RenderedThumbnail | None]

# Render PDF pages a little larger than the thumbnail, then downsample with
# LANCZOS for a sharper result than rendering straight at the target size.
_PDF_RENDER_EDGE = THUMBNAIL_MAX_EDGE * 2
# Embedded previews whose grey levels span no more than this are placeholders.
BLANK_PREVIEW_RANGE = 6


def render_thumbnail(source: BinarySource, extension: str) -> RenderedThumbnail | None:
    """Return a WebP thumbnail for ``source`` or ``None`` when it has no visual.

    ``source`` is usually the path of a spooled original, so Pillow, PDFium,
    and ``zipfile`` read only what they decode instead of a whole buffer.
    """
    ext = extension.lower()
    if ext in IMAGE_THUMBNAIL_EXTENSIONS:
        return _encode(_open_image(source))
    if ext in PDF_THUMBNAIL_EXTENSIONS:
        return _encode(_render_pdf_first_page(source))
    if ext in SVG_THUMBNAIL_EXTENSIONS:
        return _render_svg(source)
    embedded: RenderedThumbnail | None = None
    if ext in OFFICE_THUMBNAIL_EXTENSIONS:
        embedded = _encode_embedded(_embedded_preview(source, OFFICE_PREVIEW_PARTS))
    elif ext in OPENDOCUMENT_THUMBNAIL_EXTENSIONS:
        embedded = _encode_embedded(_embedded_preview(source, OPENDOCUMENT_PREVIEW_PARTS))
    if embedded is not None:
        return embedded
    snapshot = _render_snapshot(source, ext)
    return None if snapshot is None else _encode(snapshot)


def _render_svg(source: BinarySource) -> RenderedThumbnail | None:
    """Rasterize an SVG; an original over the size limit gets a text snapshot."""
    data = read_svg_source(source)
    if data is None:
        snapshot = _page_or_none(plain_snapshot_lines(text_head(source)), code=True)
        return None if snapshot is None else _encode(snapshot)
    return _encode(rasterize_svg(data))


def _render_snapshot(source: BinarySource, ext: str) -> Image.Image | None:
    """Draw a text, table, document, or slide snapshot, or ``None``."""
    if ext in MARKDOWN_SNAPSHOT_EXTENSIONS:
        return _page_or_none(markdown_snapshot_lines(text_head(source)))
    if ext in TEXT_SNAPSHOT_EXTENSIONS:
        return _page_or_none(_structured_text_lines(text_head(source), ext), code=True)
    if ext in CSV_SNAPSHOT_EXTENSIONS:
        return _table_or_none(_csv_rows(text_head(source)))
    if ext in SPREADSHEET_SNAPSHOT_EXTENSIONS:
        return _table_or_none(_spreadsheet_rows(source, ext))
    if ext in DOCX_SNAPSHOT_EXTENSIONS:
        return _page_or_none(_docx_lines(source))
    if ext in PPTX_SNAPSHOT_EXTENSIONS:
        return _pptx_slide(source)
    return None


def _page_or_none(lines: list[SnapshotLine], *, code: bool = False) -> Image.Image | None:
    return draw_page(lines, code=code) if has_snapshot_text(lines) else None


def _table_or_none(rows: list[list[str]]) -> Image.Image | None:
    if not any(cell.strip() for row in rows for cell in row):
        return None
    return draw_table(rows)


def text_head(source: BinarySource) -> str:
    """Decode the first bytes of a text original, like text extraction does."""
    try:
        with open_binary(source) as stream:
            head = stream.read(SNAPSHOT_TEXT_HEAD_BYTES + 1)
    except OSError as exc:
        raise ThumbnailRenderError("text_unreadable") from exc
    truncated = len(head) > SNAPSHOT_TEXT_HEAD_BYTES
    head = head[:SNAPSHOT_TEXT_HEAD_BYTES]
    if b"\x00" in head[:8192]:
        raise ThumbnailRenderError("text_binary")
    text: str | None = None
    for encoding in ("utf-8-sig", "big5"):
        try:
            text = head.decode(encoding)
            break
        except UnicodeDecodeError as exc:
            # A multi-byte character cut by the head limit is not an error.
            if truncated and exc.start >= len(head) - 3:
                text = head[: exc.start].decode(encoding, errors="replace")
                break
    if text is None:
        text = head.decode("latin-1")
    if truncated and "\n" in text:
        # Drop the partial last line.
        text = text.rsplit("\n", 1)[0]
    return text


def _structured_text_lines(text: str, ext: str) -> list[SnapshotLine]:
    """Pretty-print a small JSON document; mask ``.env`` values."""
    if ext == ".json":
        text = pretty_json_text(text)
    return plain_snapshot_lines(text, mask_values=ext == ".env")


def _csv_rows(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    try:
        for row in csv.reader(text.splitlines()):
            rows.append([cell.strip() for cell in row[:SNAPSHOT_TABLE_COLUMNS]])
            if len(rows) >= SNAPSHOT_TABLE_ROWS:
                break
    except csv.Error as exc:
        raise ThumbnailRenderError("csv_unreadable") from exc
    return rows


def _spreadsheet_rows(source: BinarySource, ext: str) -> list[list[str]]:
    try:
        return extract_spreadsheet_preview(
            source,
            ext,
            max_rows=SNAPSHOT_TABLE_ROWS,
            max_columns=SNAPSHOT_TABLE_COLUMNS,
        )
    except KnowledgeError as exc:
        raise ThumbnailRenderError("spreadsheet_unreadable") from exc


def _docx_lines(source: BinarySource) -> list[SnapshotLine]:
    """The first paragraphs of a DOCX, with Title/Heading styles kept."""
    try:
        with open_binary(source) as stream:
            document = Document(stream)
        lines: list[SnapshotLine] = []
        for paragraph in document.paragraphs:
            text = paragraph.text.strip()[:SNAPSHOT_MAX_LINE_CHARS]
            if not text:
                continue
            lines.append(SnapshotLine(text, _docx_style(paragraph)))
            if len(lines) >= SNAPSHOT_DOCUMENT_PARAGRAPHS:
                break
        if not lines:
            for table in document.tables:
                for row in table.rows:
                    cells = [cell.text.strip() for cell in row.cells]
                    if any(cells):
                        lines.append(SnapshotLine("   ".join(cells)[:SNAPSHOT_MAX_LINE_CHARS]))
                if len(lines) >= SNAPSHOT_MAX_LINES:
                    break
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        raise ThumbnailRenderError("document_unreadable") from exc
    return lines


def _docx_style(paragraph: Any) -> str:
    name = str(getattr(getattr(paragraph, "style", None), "name", "") or "").lower()
    if name in ("title", "heading 1"):
        return "title"
    if name == "heading 2":
        return "heading"
    if name.startswith("heading"):
        return "subheading"
    if "quote" in name:
        return "quote"
    return "body"


_TITLE_PLACEHOLDERS = frozenset(
    {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE}
)


def _shape_lines(shape: Any) -> list[str]:
    """Text of one slide shape, recursing into groups and tables."""
    if isinstance(shape, GroupShape):
        return [line for child in shape.shapes for line in _shape_lines(child)]
    if getattr(shape, "has_table", False):
        rows: list[str] = []
        for row in shape.table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                rows.append("   ".join(cells))
        return rows
    if getattr(shape, "has_text_frame", False):
        return [
            paragraph.text.strip()
            for paragraph in shape.text_frame.paragraphs
            if paragraph.text.strip()
        ]
    return []


def _is_title(shape: Any) -> bool:
    if not getattr(shape, "is_placeholder", False):
        return False
    try:
        return shape.placeholder_format.type in _TITLE_PLACEHOLDERS
    except ValueError:
        return False


def _pptx_slide(source: BinarySource) -> Image.Image | None:
    """The first slide with text, drawn as a title and bullet lines."""
    try:
        with open_binary(source) as stream:
            presentation = Presentation(stream)
        width = presentation.slide_width or 16
        height = presentation.slide_height or 9
        for slide in presentation.slides:
            title = ""
            lines: list[str] = []
            for shape in slide.shapes:
                texts = _shape_lines(shape)
                if not title and texts and _is_title(shape):
                    title = " ".join(texts)[:SNAPSHOT_MAX_LINE_CHARS]
                    continue
                lines.extend(text[:SNAPSHOT_MAX_LINE_CHARS] for text in texts)
                if len(lines) >= SNAPSHOT_MAX_LINES:
                    break
            if title or lines:
                return draw_slide(title, lines, aspect=width / height)
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        raise ThumbnailRenderError("presentation_unreadable") from exc
    return None


def _encode_embedded(preview: bytes | None) -> RenderedThumbnail | None:
    """Encode an embedded preview, treating a blank placeholder as no preview.

    Many generators (python-docx/python-pptx templates, some exporters) embed a
    single-colour placeholder ``docProps/thumbnail``. A blank card is worse than
    none: returning ``None`` falls through to the text snapshot instead.
    """
    if preview is None:
        return None
    image = _open_image(preview)
    if _is_blank(image):
        return None
    return _encode(image)


def _is_blank(image: Image.Image) -> bool:
    """True when the image is a near-uniform placeholder."""
    grey = image.convert("L")
    grey.thumbnail((64, 64))
    extrema = grey.getextrema()
    if isinstance(extrema[0], tuple):  # multi-band; cannot happen after "L"
        return False
    return float(extrema[1]) - float(extrema[0]) <= BLANK_PREVIEW_RANGE


def _open_image(source: BinarySource) -> Image.Image:
    """Decode a still image after a header-only pixel-count check."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            # The file stays open only while the pixels are decoded.
            with open_binary(source) as stream:
                opened = Image.open(stream)
                width, height = opened.size
                if width * height > MAX_SOURCE_PIXELS:
                    raise ThumbnailRenderError("image_too_large")
                # JPEG draft decoding skips most of the work for large photos.
                opened.draft("RGB", (THUMBNAIL_MAX_EDGE * 2, THUMBNAIL_MAX_EDGE * 2))
                image = ImageOps.exif_transpose(opened)
                image.load()
                return image
    except ThumbnailRenderError:
        raise
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        raise ThumbnailRenderError("image_too_large") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise ThumbnailRenderError("image_unreadable") from exc


def _render_pdf_first_page(source: BinarySource) -> Image.Image:
    """Render page one under the shared PDFium lock."""
    try:
        with PDFIUM_RENDER_LOCK:
            pdf = pdfium.PdfDocument(native_source(source))
            try:
                if len(pdf) == 0:
                    raise ThumbnailRenderError("pdf_empty")
                page = pdf[0]
                try:
                    width, height = page.get_size()
                    longest = max(width, height)
                    if longest <= 0:
                        raise ThumbnailRenderError("pdf_unreadable")
                    bitmap = page.render(scale=_PDF_RENDER_EDGE / longest)
                    image: Image.Image = bitmap.to_pil()
                    image.load()
                finally:
                    page.close()
            finally:
                pdf.close()
    except ThumbnailRenderError:
        raise
    except (pdfium.PdfiumError, OSError, ValueError) as exc:
        raise ThumbnailRenderError("pdf_unreadable") from exc
    return image


def _embedded_preview(source: BinarySource, parts: Iterable[str]) -> bytes | None:
    """Return the preview image a document writer embedded, if any."""
    try:
        with zipfile.ZipFile(seekable_input(source)) as archive:
            names = set(archive.namelist())
            for part in parts:
                if part not in names:
                    continue
                info = archive.getinfo(part)
                if info.file_size > MAX_EMBEDDED_PREVIEW_BYTES:
                    raise ThumbnailRenderError("preview_too_large")
                return archive.read(part)
    except ThumbnailRenderError:
        raise
    except (zipfile.BadZipFile, OSError, KeyError, ValueError) as exc:
        raise ThumbnailRenderError("package_unreadable") from exc
    return None


def _has_transparency(image: Image.Image) -> bool:
    if image.mode in ("RGBA", "LA"):
        low = image.getchannel("A").getextrema()[0]
        return isinstance(low, int | float) and low < 255
    return image.mode == "P" and "transparency" in image.info


def _prepare(image: Image.Image, max_edge: int) -> Image.Image:
    """Shrink and normalize the color mode for WebP."""
    mode = "RGBA" if _has_transparency(image) else "RGB"
    prepared = image.convert(mode) if image.mode != mode else image.copy()
    prepared.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return prepared


def _encode(image: Image.Image) -> RenderedThumbnail:
    """Encode within the byte budget, stepping quality and then size down."""
    best: tuple[bytes, int, int] | None = None
    for edge in (THUMBNAIL_MAX_EDGE, THUMBNAIL_FALLBACK_EDGE):
        prepared = _prepare(image, edge)
        for quality in THUMBNAIL_QUALITY_STEPS:
            buffer = BytesIO()
            prepared.save(buffer, format="WEBP", quality=quality, method=6)
            encoded = buffer.getvalue()
            if best is None or len(encoded) < len(best[0]):
                best = (encoded, prepared.width, prepared.height)
            if len(encoded) <= THUMBNAIL_TARGET_BYTES:
                return RenderedThumbnail(encoded, prepared.width, prepared.height)
    if best is None or len(best[0]) > THUMBNAIL_HARD_LIMIT_BYTES:
        raise ThumbnailRenderError("thumbnail_too_large")
    return RenderedThumbnail(*best)
