"""Pure rules for the live preview a chat file card paints.

When the agent shows a file to the reader (``read_file`` with
``show_user_file``), the chat card of a text or tabular file renders live text
or a small HTML table instead of the drawn WebP snapshot, and the File Library
grid paints the first lines of a text file the same way. This module bounds
that UI-only payload: the first lines of a text file (cut on a line boundary,
with a ``truncated`` flag), or the top-left cells of a CSV or worksheet. Every
other format keeps its image thumbnail.

The payload never enters the model context, so nothing here is part of the
frozen tool contract; the bounds only keep each stored card small.
"""

import csv
import io
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.module.knowledge.domain.spreadsheet_domain import SPREADSHEET_EXTENSIONS

# Text files shown as live text. ``.env`` values are masked exactly like its
# snapshot thumbnail, so a preview never shows a secret.
CARD_TEXT_EXTENSIONS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".json",
        ".jsonl",
        ".toml",
        ".ini",
        ".log",
        ".env",
        # Markup and source files preview as their source text, never rendered.
        ".html",
        ".htm",
        ".svg",
        ".xml",
        ".css",
        ".js",
        ".yaml",
        ".yml",
    }
)
CARD_MARKDOWN_EXTENSIONS = frozenset({".md", ".markdown"})
CARD_DELIMITED_EXTENSIONS: dict[str, str] = {".csv": ",", ".tsv": "\t"}
CARD_SPREADSHEET_EXTENSIONS = SPREADSHEET_EXTENSIONS

CARD_TEXT_MAX_LINES = 40
CARD_TEXT_MAX_CHARS = 1_600
# The File Library tile is a miniature page: a shorter excerpt.
LIBRARY_TEXT_MAX_LINES = 24
LIBRARY_TEXT_MAX_CHARS = 600
CARD_TABLE_ROWS = 6
CARD_TABLE_COLUMNS = 5
CARD_TABLE_CELL_CHARS = 40
# A workbook larger than this keeps its image thumbnail: the card preview must
# stay cheap, and calamine reads a whole worksheet.
CARD_SPREADSHEET_MAX_BYTES = 16 * 1024 * 1024

_ELLIPSIS = "…"

CardPreviewKind = Literal["text", "delimited", "spreadsheet"]


@dataclass(frozen=True)
class TablePreview:
    """The top-left cells of a table, bounded for the chat card."""

    sheet: str | None
    rows: tuple[tuple[str, ...], ...]
    truncated_rows: bool
    truncated_cols: bool


def card_preview_kind(extension: str) -> CardPreviewKind | None:
    """Which live preview a file extension gets, or ``None`` for an image card."""
    ext = extension.lower()
    if ext in CARD_TEXT_EXTENSIONS:
        return "text"
    if ext in CARD_DELIMITED_EXTENSIONS:
        return "delimited"
    if ext in CARD_SPREADSHEET_EXTENSIONS:
        return "spreadsheet"
    return None


def _skip_front_matter(lines: list[str]) -> list[str]:
    """Drop a leading YAML front-matter block; it is metadata, not the page."""
    if not lines or lines[0].strip() != "---":
        return lines
    for index, raw in enumerate(lines[1:], start=1):
        if raw.strip() in ("---", "..."):
            return lines[index + 1 :]
    return lines


# Marks that must never start a cut piece: they belong to the character
# before them (combining marks, variation selectors, emoji modifiers, and the
# zero-width joiner of an emoji sequence).
_JOINERS = frozenset({"\u200d", "\ufe0e", "\ufe0f"})


def _joins_previous(char: str) -> bool:
    return (
        char in _JOINERS or unicodedata.combining(char) != 0 or "\U0001f3fb" <= char <= "\U0001f3ff"
    )


def _is_regional_indicator(char: str) -> bool:
    return "\U0001f1e6" <= char <= "\U0001f1ff"


def safe_cut(text: str, limit: int) -> str:
    """At most ``limit`` code points of ``text``, never splitting a character.

    The cut prefers the last whitespace in the second half of the window, so
    a long line ends between words; text without breaks (CJK, URLs) is cut by
    code point. A combining mark, emoji modifier, or joined emoji sequence is
    never separated from its base, and a flag's two regional indicators stay
    together.
    """
    if len(text) <= limit:
        return text
    cut = limit
    space = max(text.rfind(" ", 0, cut + 1), text.rfind("\t", 0, cut + 1))
    if space > limit // 2:
        cut = space
    while cut > 0 and (_joins_previous(text[cut]) or text[cut - 1] == "\u200d"):
        cut -= 1
    # Keep flag pairs whole: count the regional indicators before the cut.
    run = 0
    while run < cut and _is_regional_indicator(text[cut - 1 - run]):
        run += 1
    if run % 2 == 1 and _is_regional_indicator(text[cut]):
        cut -= 1
    return text[:cut].rstrip()


@dataclass(frozen=True)
class TextPreview:
    """The first lines of a text file and whether the file continues."""

    text: str
    truncated: bool


def bound_preview_text(
    text: str,
    *,
    markdown: bool = False,
    more: bool = False,
    max_chars: int = CARD_TEXT_MAX_CHARS,
    max_lines: int = CARD_TEXT_MAX_LINES,
) -> TextPreview | None:
    """The first lines of a text file, cut on a line boundary.

    Whole lines are kept while they fit ``max_lines`` and ``max_chars``; only a
    first line longer than the budget is cut inside (``safe_cut``). ``more``
    says the source itself was only a head of the file. ``truncated`` is true
    whenever anything visible was left out. Returns ``None`` when blank.
    """
    lines = text.splitlines()
    if markdown:
        lines = _skip_front_matter(lines)
    kept: list[str] = []
    used = 0
    cut = False
    for index, raw in enumerate(lines):
        line = raw.expandtabs(4).rstrip()
        cost = len(line) + (1 if kept else 0)
        if len(kept) >= max_lines or used + cost > max_chars:
            if not any(item.strip() for item in kept):
                kept.append(safe_cut(line.lstrip(), max_chars))
                cut = True
            else:
                cut = any(rest.strip() for rest in lines[index:])
            break
        kept.append(line)
        used += cost
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()
    if not kept:
        return None
    return TextPreview(text="\n".join(kept), truncated=cut or more)


def _clip_cell(value: str) -> str:
    text = " ".join(value.split())
    if len(text) <= CARD_TABLE_CELL_CHARS:
        return text
    return text[: CARD_TABLE_CELL_CHARS - 1].rstrip() + _ELLIPSIS


def bound_table(
    rows: Sequence[Sequence[str]],
    *,
    sheet: str | None = None,
    more_rows: bool = False,
) -> TablePreview | None:
    """Clip a table to the card window and record what was cut.

    Callers pass at least one row and one column past the window when they
    have them, so the truncation flags are exact; ``more_rows`` says the source
    itself stopped early (a text head cut before the end of the file).
    Returns ``None`` when no cell has visible text.
    """
    truncated_rows = more_rows or len(rows) > CARD_TABLE_ROWS
    truncated_cols = any(len(row) > CARD_TABLE_COLUMNS for row in rows)
    window = [list(row[:CARD_TABLE_COLUMNS]) for row in rows[:CARD_TABLE_ROWS]]
    width = max((len(row) for row in window), default=0)
    if not any(cell.strip() for row in window for cell in row):
        return None
    bounded = tuple(
        tuple(_clip_cell(cell) for cell in row + [""] * (width - len(row))) for row in window
    )
    return TablePreview(
        sheet=_clip_cell(sheet) if sheet else None,
        rows=bounded,
        truncated_rows=truncated_rows,
        truncated_cols=truncated_cols,
    )


def delimited_table(text: str, *, delimiter: str, more_rows: bool = False) -> TablePreview | None:
    """Parse the head of a CSV/TSV file into a bounded card table.

    Leading blank lines are skipped; a malformed file yields ``None`` so the
    card keeps its image thumbnail.
    """
    rows: list[list[str]] = []
    try:
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter):
            if not rows and not any(cell.strip() for cell in row):
                continue
            rows.append([cell.strip() for cell in row[: CARD_TABLE_COLUMNS + 1]])
            if len(rows) > CARD_TABLE_ROWS:
                break
    except csv.Error:
        return None
    return bound_table(rows, more_rows=more_rows)


__all__ = [
    "CARD_DELIMITED_EXTENSIONS",
    "CARD_MARKDOWN_EXTENSIONS",
    "CARD_SPREADSHEET_EXTENSIONS",
    "CARD_SPREADSHEET_MAX_BYTES",
    "CARD_TABLE_CELL_CHARS",
    "CARD_TABLE_COLUMNS",
    "CARD_TABLE_ROWS",
    "CARD_TEXT_EXTENSIONS",
    "CARD_TEXT_MAX_CHARS",
    "CARD_TEXT_MAX_LINES",
    "LIBRARY_TEXT_MAX_CHARS",
    "LIBRARY_TEXT_MAX_LINES",
    "CardPreviewKind",
    "TablePreview",
    "TextPreview",
    "bound_preview_text",
    "bound_table",
    "card_preview_kind",
    "delimited_table",
    "safe_cut",
]
