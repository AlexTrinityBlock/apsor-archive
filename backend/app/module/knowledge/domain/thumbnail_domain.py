"""Pure rules for tiny WebP file thumbnails.

Thumbnails are a fixed-cost preview: the long edge is at most
``THUMBNAIL_MAX_EDGE`` pixels and the encoded WebP aims for
``THUMBNAIL_TARGET_BYTES``. Every ingestible format has one: images, PDF page
one, embedded Office/OpenDocument previews, and SVG drawings (rasterized in
a sandboxed child process, see ``svg_rasterizer``) are decoded, while text,
Markdown, CSV, spreadsheets, and Office files without a usable embedded preview
get a rendered snapshot of their first lines, cells, or slide.

Bump ``GENERATOR_VERSION`` whenever the renderer output changes so the backfill
regenerates older rows. When a bump only adds pictures for files that had none,
leave ``MIN_READY_GENERATOR_VERSION`` alone: ready rows at or above it are kept
and only ``none``/``failed`` rows from older generators are rendered again.
"""

import io
import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass

from dotenv import dotenv_values

from app.shared.svg_render import SVG_RENDER_TIMEOUT, SVG_SOURCE_MAX_BYTES

# 3: text, Markdown, CSV, spreadsheet, DOCX, and PPTX snapshots.
# 4: snapshots draw with WenQuanYi Micro Hei, which covers Latin, digits,
#    punctuation, and CJK; version 3 snapshots showed boxes for Latin text.
# 5: SVG files are rasterized instead of drawn as their first lines of text.
# 6: ``.env`` snapshots mask multi-line values (python-dotenv parsing); older
#    ones could show the continuation lines of a quoted value such as a PEM key.
# 7: text, Markdown, and CSV heads decode with the ingestion rule
#    (``text_decode_domain``): UTF-16 files get a snapshot instead of a
#    failure, GBK/Shift-JIS text is no longer garbled, and ``.env`` snapshots
#    mask commented-out assignments too.
GENERATOR_VERSION = 7
MIN_READY_GENERATOR_VERSION = 2
# Ready snapshot-format rows below this are redrawn; other formats keep
# ``MIN_READY_GENERATOR_VERSION`` so photos and PDFs are not re-read.
MIN_READY_SNAPSHOT_VERSION = 4
# Ready SVG rows below this are text snapshots and are rasterized again.
MIN_READY_SVG_VERSION = 5
# Ready rows of formats whose snapshot is a decoded text head (text, ``.env``,
# Markdown, CSV) below this are redrawn: their picture may be garbled or, for
# ``.env``, show a secret. Which files were affected cannot be told in SQL.
MIN_READY_TEXT_HEAD_VERSION = 7
THUMBNAIL_MAX_EDGE = 320
THUMBNAIL_FALLBACK_EDGE = 224
THUMBNAIL_TARGET_BYTES = 12 * 1024
THUMBNAIL_HARD_LIMIT_BYTES = 32 * 1024
THUMBNAIL_QUALITY_STEPS = (60, 50, 40)
MAX_SOURCE_PIXELS = 40_000_000
MAX_EMBEDDED_PREVIEW_BYTES = 4 * 1024 * 1024
MAX_THUMBNAIL_ATTEMPTS = 3
THUMBNAIL_VERSION_LENGTH = 16

IMAGE_THUMBNAIL_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
PDF_THUMBNAIL_EXTENSIONS = frozenset({".pdf"})
OFFICE_THUMBNAIL_EXTENSIONS = frozenset({".pptx", ".docx", ".xlsx", ".xlsm"})
OPENDOCUMENT_THUMBNAIL_EXTENSIONS = frozenset({".ods"})
# SVG is rasterized by resvg in an isolated, resource-limited child process
# with every external reference removed. An original over
# ``SVG_MAX_SOURCE_BYTES`` is drawn as its first lines of text instead.
SVG_THUMBNAIL_EXTENSIONS = frozenset({".svg"})
SVG_MAX_SOURCE_BYTES = SVG_SOURCE_MAX_BYTES
SVG_RENDER_TIMEOUT_SECONDS = SVG_RENDER_TIMEOUT
# Render at twice the thumbnail edge, then downsample like PDF pages.
SVG_RENDER_EDGE = THUMBNAIL_MAX_EDGE * 2
# Formats rendered as a snapshot (after any embedded preview is tried). Markup
# and source files (HTML, XML, CSS, JS, YAML) are drawn as their first lines of
# text, never rendered.
TEXT_SNAPSHOT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".json",
        ".jsonl",
        ".toml",
        ".ini",
        ".env",
        ".log",
        ".html",
        ".htm",
        ".xml",
        ".css",
        ".js",
        ".yaml",
        ".yml",
    }
)
MARKDOWN_SNAPSHOT_EXTENSIONS = frozenset({".md", ".markdown"})
CSV_SNAPSHOT_EXTENSIONS = frozenset({".csv"})
SPREADSHEET_SNAPSHOT_EXTENSIONS = frozenset({".xlsx", ".xlsm", ".xls", ".ods"})
DOCX_SNAPSHOT_EXTENSIONS = frozenset({".docx"})
PPTX_SNAPSHOT_EXTENSIONS = frozenset({".pptx"})
# Snapshot formats drawn from the decoded first bytes of the original.
TEXT_HEAD_SNAPSHOT_EXTENSIONS = (
    TEXT_SNAPSHOT_EXTENSIONS | MARKDOWN_SNAPSHOT_EXTENSIONS | CSV_SNAPSHOT_EXTENSIONS
)
SNAPSHOT_EXTENSIONS = (
    TEXT_SNAPSHOT_EXTENSIONS
    | MARKDOWN_SNAPSHOT_EXTENSIONS
    | CSV_SNAPSHOT_EXTENSIONS
    | SPREADSHEET_SNAPSHOT_EXTENSIONS
    | DOCX_SNAPSHOT_EXTENSIONS
    | PPTX_SNAPSHOT_EXTENSIONS
)
THUMBNAIL_EXTENSIONS = (
    IMAGE_THUMBNAIL_EXTENSIONS
    | PDF_THUMBNAIL_EXTENSIONS
    | OFFICE_THUMBNAIL_EXTENSIONS
    | OPENDOCUMENT_THUMBNAIL_EXTENSIONS
    | SVG_THUMBNAIL_EXTENSIONS
    | SNAPSHOT_EXTENSIONS
)

# Snapshot inputs stay small: only the head of a text file is decoded, and only
# the visible window of a table, document, or slide is read.
SNAPSHOT_TEXT_HEAD_BYTES = 16 * 1024
SNAPSHOT_MAX_LINES = 40
SNAPSHOT_MAX_LINE_CHARS = 400
SNAPSHOT_TABLE_ROWS = 16
SNAPSHOT_TABLE_COLUMNS = 6
SNAPSHOT_TABLE_CELL_CHARS = 60
SNAPSHOT_DOCUMENT_PARAGRAPHS = 40

# Fonts tried in order for snapshots; the first readable one wins. Each must
# carry Latin, digits, punctuation, and CJK glyphs in one face, because Pillow
# does not fall back between fonts. The image installs WenQuanYi Micro Hei.
# Droid Sans Fallback is deliberately absent: it has CJK but no Latin glyphs.
# Pillow's bundled font is the last resort and draws Latin text only.
SNAPSHOT_FONT_PATHS = (
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)

# Package parts where Office and OpenDocument writers store their own preview.
OFFICE_PREVIEW_PARTS = (
    "docProps/thumbnail.jpeg",
    "docProps/thumbnail.jpg",
    "docProps/thumbnail.png",
)
OPENDOCUMENT_PREVIEW_PARTS = ("Thumbnails/thumbnail.png",)


@dataclass(frozen=True)
class RenderedThumbnail:
    """Encoded WebP bytes and their pixel size."""

    data: bytes
    width: int
    height: int


class ThumbnailRenderError(Exception):
    """A candidate file could not be turned into a thumbnail."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def is_thumbnail_candidate(extension: str) -> bool:
    """Whether a file extension can ever produce a visual thumbnail."""
    return extension.lower() in THUMBNAIL_EXTENSIONS


def is_snapshot_format(extension: str) -> bool:
    """Whether a file extension is rendered as a text, table, or slide snapshot."""
    return extension.lower() in SNAPSHOT_EXTENSIONS


ENV_MASK = "\u2022" * 6
# The start of a ``[export ]KEY=`` line; the key must be the next parsed key.
_ENV_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([^\s=#]+)\s*=")


# python-dotenv logs "could not parse statement starting at line N" on its
# ``dotenv.main`` logger. The record holds only a line number, never file
# content, but a preview of a broken file (and the span probing below, which
# parses partial slices on purpose) would log it on every render. A
# ``logging.Filter`` (https://docs.python.org/3/library/logging.html#filter-objects)
# drops exactly those records while this module is parsing, in this context
# only; the settings loader's own .env warnings are untouched.
_PREVIEW_PARSE = ContextVar("env_preview_parse", default=False)


class _PreviewParseFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _PREVIEW_PARSE.get()


logging.getLogger("dotenv.main").addFilter(_PreviewParseFilter())


def _parse_env(text: str) -> dict[str, str | None]:
    """Parse ``.env`` text with python-dotenv's documented ``dotenv_values``."""
    token = _PREVIEW_PARSE.set(True)
    try:
        return dict(dotenv_values(stream=io.StringIO(text), interpolate=False))
    finally:
        _PREVIEW_PARSE.reset(token)


def _env_value_span(lines: list[str], start: int, key: str, value: str) -> int | None:
    """How many lines the assignment of ``key`` starting at ``start`` covers.

    A value without a newline sits on its own line. A value with ``n``
    newlines covers one to ``n + 1`` lines (a quoted multi-line value spans
    them, an escaped ``\\n`` does not); the span is the longest slice that
    python-dotenv parses back to exactly this one assignment. ``None`` when
    no slice does.
    """
    newlines = value.count("\n")
    if newlines == 0:
        return 1
    for size in range(min(newlines + 1, len(lines) - start), 0, -1):
        if _parse_env("\n".join(lines[start : start + size])) == {key: value}:
            return size
    return None


# The comment marker of a line: indentation and one or more ``#``, optionally
# spaced (``##`` or ``# #`` from an editor's toggle-comment on a comment).
_COMMENT_PREFIX = re.compile(r"^\s*#(?:\s*#)*")


def _comment_prefix_end(line: str) -> int:
    match = _COMMENT_PREFIX.match(line)
    return 0 if match is None else match.end()


def _commented_line(line: str, masked_body: str) -> str:
    """``line``'s whole comment marker followed by ``masked_body``."""
    return line[: _comment_prefix_end(line)] + masked_body


def _mask_comment_run(run: list[str]) -> list[str]:
    """Mask the commented-out assignments of consecutive ``#`` lines.

    The whole comment marker (``#``, ``##``, ``# #``) is stripped from each
    line and the bodies are read as
    ``.env`` text. A body with the ``[export ]KEY=`` shape is an assignment:
    its span is the shortest slice of bodies, from that line on, that
    python-dotenv parses to exactly that one key (one line, or up to the
    line that closes a quote it opened). The assignment keeps ``KEY=`` and
    every continuation line is masked; an assignment no slice closes masks
    itself and the rest of the run. Every other body (prose) stays.
    """
    bodies = [line[_comment_prefix_end(line) :] for line in run]
    out: list[str] = []
    index = 0
    while index < len(run):
        line, body = run[index], bodies[index]
        match = _ENV_ASSIGNMENT.match(body)
        if match is None:
            out.append(line)
            index += 1
            continue
        key = match.group(1)
        span = None
        for end in range(index + 1, len(run) + 1):
            parsed = _parse_env("\n".join(bodies[index:end]))
            if list(parsed) == [key] and parsed[key] is not None:
                span = end - index
                value = parsed[key] or ""
                break
        if span is None:
            out.extend(_commented_line(rest, " " + ENV_MASK) for rest in run[index:])
            break
        prefix = body.partition("=")[0]
        out.append(_commented_line(line, prefix + "=" + (ENV_MASK if value.strip() else "")))
        out.extend(_commented_line(rest, " " + ENV_MASK) for rest in run[index + 1 : index + span])
        index += span
    return out


def mask_env_text(text: str) -> str:
    """Hide every value of a ``.env`` file so a preview never shows secrets.

    python-dotenv (``dotenv_values``) parses the file; it has no documented
    API that keeps line positions, so the lines are walked in step with the
    parsed keys, in file order. Blank lines and prose comments stay; a
    ``[export ]KEY=value`` line whose key is the next parsed key becomes
    ``KEY=••••••`` and every continuation line of a multi-line value (a PEM
    key, say) becomes ``••••••``. Any other line (a bare word, a statement
    python-dotenv could not parse, a duplicate key) loses the step, so it and
    every line after it are masked whole. A run of consecutive comment lines
    is masked the same way as commented-out ``.env`` text
    (:func:`_mask_comment_run`), so ``# KEY=value`` keeps only its key and a
    commented-out multi-line value is masked to its closing quote. The line
    count never changes.
    """
    lines = text.splitlines()
    keys = list(_parse_env("\n".join(lines)).items())
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            out.append(line)
            index += 1
            continue
        if stripped.startswith("#"):
            end = index
            while end < len(lines) and lines[end].strip().startswith("#"):
                end += 1
            out.extend(_mask_comment_run(lines[index:end]))
            index = end
            continue
        match = _ENV_ASSIGNMENT.match(line)
        if match is None or not keys:
            break
        key, value = keys[0]
        if match.group(1) != key or value is None:
            break
        keys.pop(0)
        span = _env_value_span(lines, index, key, value)
        if span is None:
            break
        out.append(line.partition("=")[0] + "=" + (ENV_MASK if value.strip() else ""))
        out.extend(ENV_MASK for _ in range(span - 1))
        index += span
    out.extend(ENV_MASK if line.strip() else line for line in lines[index:])
    return "\n".join(out)


def thumbnail_version(sha256: str) -> str:
    """Short cache-busting token derived from the thumbnail hash."""
    return sha256[:THUMBNAIL_VERSION_LENGTH]


def fit_within(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Scale ``width``x``height`` so its long edge is at most ``max_edge``."""
    if width <= 0 or height <= 0:
        raise ValueError("dimensions must be positive")
    longest = max(width, height)
    if longest <= max_edge:
        return width, height
    scale = max_edge / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


# --- Snapshot text model -----------------------------------------------------

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_LIST = re.compile(r"^(\s*)(?:[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?")
_MD_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_EMPHASIS = re.compile(r"(\*\*|__|~~|`)")
_MD_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_MD_HTML_TAG = re.compile(r"<[^>]{1,200}>")


@dataclass(frozen=True)
class SnapshotLine:
    """One logical line of a snapshot and how it is drawn.

    ``style`` is one of ``title``, ``heading``, ``subheading``, ``body``,
    ``quote``, ``code``, or ``rule``; ``indent`` is a list nesting level.
    """

    text: str
    style: str = "body"
    indent: int = 0


def _clip_line(line: str) -> str:
    return line.expandtabs(4)[:SNAPSHOT_MAX_LINE_CHARS].rstrip()


def _inline_markdown(text: str) -> str:
    text = _MD_IMAGE.sub(lambda match: match.group(1), text)
    text = _MD_LINK.sub(lambda match: match.group(1), text)
    text = _MD_HTML_TAG.sub("", text)
    return _MD_EMPHASIS.sub("", text)


def _skip_front_matter(raw_lines: list[str]) -> list[str]:
    """Drop a leading YAML front-matter block; it is metadata, not page one."""
    if not raw_lines or raw_lines[0].strip() != "---":
        return raw_lines
    for index, raw in enumerate(raw_lines[1:], start=1):
        if raw.strip() in ("---", "..."):
            return raw_lines[index + 1 :]
    return raw_lines


def _markdown_line(line: str) -> SnapshotLine | None:
    """Classify one non-code Markdown line; ``None`` drops it."""
    heading = _MD_HEADING.match(line)
    if heading:
        level = len(heading.group(1))
        style = "title" if level == 1 else "heading" if level == 2 else "subheading"
        return SnapshotLine(_inline_markdown(heading.group(2)), style)
    if _MD_RULE.match(line):
        return SnapshotLine("", "rule")
    if _MD_TABLE_SEPARATOR.match(line):
        return None
    stripped = line.lstrip()
    if stripped.startswith(">"):
        return SnapshotLine(_inline_markdown(stripped.lstrip("> ")), "quote")
    listed = _MD_LIST.match(line)
    if listed:
        depth = min(len(listed.group(1)) // 2, 4)
        text = _inline_markdown(line[listed.end() :])
        return SnapshotLine("• " + text, "body", indent=1 + depth)
    if stripped.startswith("|"):
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        return SnapshotLine(_inline_markdown("   ".join(cells)))
    return SnapshotLine(_inline_markdown(stripped))


def markdown_snapshot_lines(source: str) -> list[SnapshotLine]:
    """Reduce Markdown to styled lines: headings, lists, quotes, code, rules."""
    lines: list[SnapshotLine] = []
    in_code = False
    for raw in _skip_front_matter(source.splitlines()):
        if len(lines) >= SNAPSHOT_MAX_LINES:
            break
        line = _clip_line(raw)
        if line.lstrip().startswith(("```", "~~~")):
            in_code = not in_code
            continue
        if in_code:
            lines.append(SnapshotLine(line, "code"))
            continue
        if not line.strip():
            # Collapse runs of blank lines into one paragraph gap.
            if lines and (lines[-1].text or lines[-1].style != "body"):
                lines.append(SnapshotLine(""))
            continue
        classified = _markdown_line(line)
        if classified is not None:
            lines.append(classified)
    while lines and not lines[-1].text and lines[-1].style == "body":
        lines.pop()
    return lines


def plain_snapshot_lines(source: str, *, mask_values: bool = False) -> list[SnapshotLine]:
    """Keep the first lines of a plain or structured text file as code lines."""
    if mask_values:
        source = mask_env_text(source)
    lines: list[SnapshotLine] = []
    for raw in source.splitlines()[:SNAPSHOT_MAX_LINES]:
        lines.append(SnapshotLine(_clip_line(raw), "code"))
    while lines and not lines[-1].text.strip():
        lines.pop()
    return lines


def pretty_json_text(text: str) -> str:
    """Indent a small JSON document; anything that does not parse stays as is."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    if isinstance(parsed, dict | list):
        return json.dumps(parsed, indent=2, ensure_ascii=False)
    return text


def has_snapshot_text(lines: list[SnapshotLine]) -> bool:
    """Whether a snapshot would show any visible text at all."""
    return any(line.text.strip() for line in lines)


def min_ready_version_for(extension: str) -> int:
    """The oldest generator whose ready thumbnail is kept for ``extension``."""
    if extension.lower() in SVG_THUMBNAIL_EXTENSIONS:
        return MIN_READY_SVG_VERSION
    if extension.lower() in TEXT_HEAD_SNAPSHOT_EXTENSIONS:
        return MIN_READY_TEXT_HEAD_VERSION
    if extension.lower() in SNAPSHOT_EXTENSIONS:
        return MIN_READY_SNAPSHOT_VERSION
    return MIN_READY_GENERATOR_VERSION
