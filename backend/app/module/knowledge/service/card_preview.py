"""Build the live chat-card preview of a text or tabular original.

Synchronous and CPU-bound; ``FileService.card_preview`` runs these on the
bounded executor. They reuse the snapshot thumbnail's text decoding and the
spreadsheet preview extraction, so the card shows the same lines and cells the
drawn snapshot did, as live text instead of pixels (``.env`` values masked the
same way). Any decoding failure yields ``None``.
"""

from app.module.knowledge.domain.card_preview_domain import (
    CARD_DELIMITED_EXTENSIONS,
    CARD_MARKDOWN_EXTENSIONS,
    CARD_TABLE_COLUMNS,
    CARD_TABLE_ROWS,
    CARD_TEXT_MAX_CHARS,
    CARD_TEXT_MAX_LINES,
    TablePreview,
    TextPreview,
    bound_preview_text,
    bound_table,
    delimited_table,
)
from app.module.knowledge.domain.thumbnail_domain import (
    ThumbnailRenderError,
    mask_env_line,
    pretty_json_text,
)
from app.module.knowledge.exception.domain_error import KnowledgeError
from app.module.knowledge.service.spreadsheet_extractor import extract_spreadsheet_sheet_preview
from app.module.knowledge.service.thumbnail_renderer import text_head
from app.shared.spooled_file import BinarySource


def text_card_preview(
    head: bytes,
    extension: str,
    *,
    more: bool = False,
    max_chars: int = CARD_TEXT_MAX_CHARS,
    max_lines: int = CARD_TEXT_MAX_LINES,
) -> TextPreview | None:
    """The first lines of a text file (``head`` is its first bytes).

    ``more`` says ``head`` stops before the end of the file.
    """
    ext = extension.lower()
    try:
        text = text_head(head)
    except ThumbnailRenderError:
        return None
    if ext == ".json":
        text = pretty_json_text(text)
    elif ext == ".env":
        text = "\n".join(mask_env_line(line) for line in text.splitlines())
    return bound_preview_text(
        text,
        markdown=ext in CARD_MARKDOWN_EXTENSIONS,
        more=more,
        max_chars=max_chars,
        max_lines=max_lines,
    )


def delimited_card_preview(head: bytes, extension: str, *, truncated: bool) -> TablePreview | None:
    """The top-left cells of a CSV/TSV file; ``truncated`` says ``head`` was cut."""
    delimiter = CARD_DELIMITED_EXTENSIONS.get(extension.lower())
    if delimiter is None:
        return None
    try:
        text = text_head(head)
    except ThumbnailRenderError:
        return None
    return delimited_table(text, delimiter=delimiter, more_rows=truncated)


def spreadsheet_card_preview(source: BinarySource, extension: str) -> TablePreview | None:
    """The top-left cells and name of the first visible worksheet with content."""
    try:
        # One row and one column past the window make the truncation flags exact.
        preview = extract_spreadsheet_sheet_preview(
            source,
            extension,
            max_rows=CARD_TABLE_ROWS + 1,
            max_columns=CARD_TABLE_COLUMNS + 1,
        )
    except KnowledgeError:
        return None
    if preview is None:
        return None
    sheet, rows = preview
    return bound_table(rows, sheet=sheet)


__all__ = ["delimited_card_preview", "spreadsheet_card_preview", "text_card_preview"]
