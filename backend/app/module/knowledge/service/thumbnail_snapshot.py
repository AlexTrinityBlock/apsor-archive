"""Draw text, table, and slide snapshots for formats without a picture.

Every function is synchronous and CPU-bound; the thumbnail renderer calls them
on the bounded extraction executor. Snapshots are drawn at twice the final size
and downsampled, so small text stays legible after WebP compression.
"""

import os
from collections.abc import Sequence
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from app.module.knowledge.domain.thumbnail_domain import (
    SNAPSHOT_FONT_PATHS,
    SNAPSHOT_TABLE_CELL_CHARS,
    THUMBNAIL_MAX_EDGE,
    SnapshotLine,
)

_SCALE = 2
_PAGE_SIZE = (round(THUMBNAIL_MAX_EDGE * 3 / 4), THUMBNAIL_MAX_EDGE)  # 240x320
_TABLE_SIZE = (THUMBNAIL_MAX_EDGE, round(THUMBNAIL_MAX_EDGE * 3 / 4))  # 320x240

_PAPER = (252, 251, 247)
_CODE_PAPER = (246, 245, 241)
_INK = (38, 38, 36)
_MUTED = (110, 108, 102)
_RULE = (214, 211, 203)
_ACCENT = (120, 98, 60)
_HEADER_FILL = (234, 230, 220)
_GRID = (205, 201, 192)

# Font size in final pixels, extra leading, and colour per snapshot style.
_STYLE_SIZES = {
    "title": 17,
    "heading": 14,
    "subheading": 12,
    "body": 10,
    "quote": 10,
    "code": 9,
    "rule": 10,
}
_STYLE_COLORS = {
    "title": _INK,
    "heading": _INK,
    "subheading": _ACCENT,
    "body": _INK,
    "quote": _MUTED,
    "code": _INK,
    "rule": _RULE,
}

Font = ImageFont.FreeTypeFont | ImageFont.ImageFont


@lru_cache(maxsize=1)
def _font_path() -> str | None:
    for path in SNAPSHOT_FONT_PATHS:
        if os.path.isfile(path):
            return path
    return None


@lru_cache(maxsize=32)
def _font(size: int) -> Font:
    """The first installed snapshot font at ``size`` device pixels."""
    path = _font_path()
    if path is not None:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _text_width(font: Font, text: str) -> float:
    return float(font.getlength(text))


def _wrap(text: str, font: Font, width: float, max_rows: int) -> list[str]:
    """Greedy character wrap; CJK has no spaces, so words are not preserved."""
    rows: list[str] = []
    current = ""
    for character in text:
        candidate = current + character
        if current and _text_width(font, candidate) > width:
            rows.append(current.rstrip())
            if len(rows) >= max_rows:
                return rows
            current = character.lstrip()
        else:
            current = candidate
    if current or not rows:
        rows.append(current)
    return rows[:max_rows]


def _fit(text: str, font: Font, width: float) -> str:
    """Clip one line to ``width`` with an ellipsis."""
    if _text_width(font, text) <= width:
        return text
    ellipsis = "…"
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _text_width(font, text[:middle] + ellipsis) <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + ellipsis


def _downsample(canvas: Image.Image, size: tuple[int, int]) -> Image.Image:
    return canvas.resize(size, Image.Resampling.LANCZOS)


def draw_page(lines: Sequence[SnapshotLine], *, code: bool = False) -> Image.Image:
    """A portrait paper page with the first lines of a document."""
    width, height = (edge * _SCALE for edge in _PAGE_SIZE)
    canvas = Image.new("RGB", (width, height), _CODE_PAPER if code else _PAPER)
    draw = ImageDraw.Draw(canvas)
    margin = 16 * _SCALE
    bottom = height - margin
    y = float(margin)
    for line in lines:
        size = _STYLE_SIZES.get(line.style, _STYLE_SIZES["body"]) * _SCALE
        font = _font(size)
        leading = size * (1.25 if line.style in ("title", "heading") else 1.4)
        if line.style == "rule":
            middle = y + leading / 2
            draw.line((margin, middle, width - margin, middle), fill=_RULE, width=_SCALE)
            y += leading
            continue
        if not line.text.strip():
            y += leading * 0.5
            continue
        indent = margin + line.indent * 7 * _SCALE
        if line.style == "quote":
            indent += 6 * _SCALE
        available = width - margin - indent
        remaining = max(1, int((bottom - y) // leading))
        max_rows = 1 if line.style == "code" else min(3, remaining)
        rows = (
            [_fit(line.text, font, available)]
            if line.style == "code"
            else _wrap(line.text, font, available, max_rows)
        )
        start = y
        if line.style in ("title", "heading"):
            y += size * 0.2
        for row in rows:
            if y + size > bottom:
                return _downsample(canvas, _PAGE_SIZE)
            color = _STYLE_COLORS.get(line.style, _INK)
            # A faint second stroke gives headings weight with a regular font.
            stroke = 1 if line.style in ("title", "heading") else 0
            draw.text(
                (indent, y), row, font=font, fill=color, stroke_width=stroke, stroke_fill=color
            )
            y += leading
        if line.style == "quote":
            draw.line(
                (margin + 2 * _SCALE, start, margin + 2 * _SCALE, y - leading * 0.3),
                fill=_RULE,
                width=2 * _SCALE,
            )
        if line.style == "title":
            y += size * 0.3
        if y >= bottom:
            break
    return _downsample(canvas, _PAGE_SIZE)


def draw_table(rows: Sequence[Sequence[str]]) -> Image.Image:
    """A landscape grid of the top-left cells; the first row is the header."""
    width, height = (edge * _SCALE for edge in _TABLE_SIZE)
    canvas = Image.new("RGB", (width, height), _PAPER)
    draw = ImageDraw.Draw(canvas)
    font = _font(9 * _SCALE)
    row_height = 15 * _SCALE
    padding = 4 * _SCALE
    cells = [[cell[:SNAPSHOT_TABLE_CELL_CHARS] for cell in row] for row in rows]
    columns = max((len(row) for row in cells), default=0)
    if columns == 0:
        return _downsample(canvas, _TABLE_SIZE)
    # Columns get space in proportion to their widest visible text, with a floor.
    natural = [
        max(
            (_text_width(font, row[index]) for row in cells if index < len(row)),
            default=0.0,
        )
        + 2 * padding
        for index in range(columns)
    ]
    floor = 28.0 * _SCALE
    natural = [max(floor, value) for value in natural]
    total = sum(natural)
    scale = width / total if total > width else 1.0
    widths = [value * scale for value in natural]
    if total < width:
        widths[-1] += width - total
    edges = [0.0]
    for column_width in widths:
        edges.append(edges[-1] + column_width)
    draw.rectangle((0, 0, width, row_height), fill=_HEADER_FILL)
    y = 0
    for row_index, row in enumerate(cells):
        if y >= height:
            break
        for index in range(columns):
            value = row[index] if index < len(row) else ""
            left = edges[index] + padding
            available = widths[index] - 2 * padding
            if not value or available <= 0:
                continue
            header = row_index == 0
            draw.text(
                (left, y + (row_height - 9 * _SCALE) / 2 - _SCALE),
                _fit(value, font, available),
                font=font,
                fill=_INK if header else _MUTED,
                stroke_width=1 if header else 0,
                stroke_fill=_INK,
            )
        y += row_height
        draw.line((0, y, width, y), fill=_GRID, width=1)
    for edge in edges[1:-1]:
        draw.line((edge, 0, edge, min(y, height)), fill=_GRID, width=1)
    return _downsample(canvas, _TABLE_SIZE)


def draw_slide(
    title: str,
    lines: Sequence[str],
    *,
    aspect: float,
) -> Image.Image:
    """A landscape slide: the title large, then the body text as bullets."""
    aspect = min(max(aspect, 1.0), 2.4)
    size = (THUMBNAIL_MAX_EDGE, max(1, round(THUMBNAIL_MAX_EDGE / aspect)))
    width, height = (edge * _SCALE for edge in size)
    canvas = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    margin = 18 * _SCALE
    draw.rectangle((0, 0, 6 * _SCALE, height), fill=_ACCENT)
    y = float(margin)
    bottom = height - margin * 0.6
    if title:
        title_font = _font(18 * _SCALE)
        for row in _wrap(title, title_font, width - 2 * margin, 2):
            draw.text(
                (margin, y), row, font=title_font, fill=_INK, stroke_width=1, stroke_fill=_INK
            )
            y += 18 * _SCALE * 1.25
        y += 6 * _SCALE
    body_font = _font(10 * _SCALE)
    leading = 10 * _SCALE * 1.45
    for line in lines:
        if y + leading > bottom:
            break
        text = line if not title else "• " + line
        for row in _wrap(text, body_font, width - 2 * margin, 2):
            if y + leading > bottom:
                break
            draw.text((margin, y), row, font=body_font, fill=_MUTED if title else _INK)
            y += leading
    return _downsample(canvas, size)
