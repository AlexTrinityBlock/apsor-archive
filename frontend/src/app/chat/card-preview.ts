/**
 * Live previews for a shown file's chat card.
 *
 * A `read_file show_user_file` card from the current backend carries UI-only
 * preview data: `preview_text` (the first lines of a text or Markdown file) or
 * `preview_table` (the top-left cells of a CSV/TSV file or worksheet). The
 * card paints that as live text or a small table instead of the drawn WebP
 * snapshot. Older cards have neither field and keep their image thumbnail.
 *
 * Every reader here narrows untrusted JSON and re-applies the bounds, so a
 * malformed or oversized stored card can never blow up the transcript.
 */
import type { ViewerKind } from "../viewer/component/viewer-utils";

/** Bounds mirrored from the backend `card_preview_domain`. */
export const PREVIEW_TEXT_MAX_CHARS = 1_600;
export const PREVIEW_TABLE_MAX_ROWS = 6;
export const PREVIEW_TABLE_MAX_COLUMNS = 5;
export const PREVIEW_TABLE_MAX_CELL_CHARS = 40;
const SHEET_NAME_MAX_CHARS = 40;

export interface PreviewTable {
  readonly sheet: string | null;
  readonly rows: readonly (readonly string[])[];
  readonly truncatedRows: boolean;
  readonly truncatedCols: boolean;
}

/** Which live preview a file card paints, if any. */
export type LivePreview =
  | { readonly type: "markdown" | "text"; readonly text: string; readonly truncated: boolean }
  | { readonly type: "table"; readonly table: PreviewTable }
  | { readonly type: "tile" };

function clipPoints(value: string, limit: number): string {
  const points = Array.from(value);
  if (points.length <= limit) {
    return value;
  }
  return `${points.slice(0, limit - 1).join("")}…`;
}

/** Parse a stored `preview_text`, or `null` when absent or blank. */
export function readPreviewText(value: unknown): string | null {
  if (typeof value !== "string" || value.trim().length === 0) {
    return null;
  }
  return clipPoints(value, PREVIEW_TEXT_MAX_CHARS);
}

/** Parse a stored `preview_table`, or `null` when absent or malformed. */
export function readPreviewTable(value: unknown): PreviewTable | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return null;
  }
  const record = value as Record<string, unknown>;
  if (!Array.isArray(record.rows)) {
    return null;
  }
  const rows: string[][] = [];
  for (const row of record.rows.slice(0, PREVIEW_TABLE_MAX_ROWS)) {
    if (!Array.isArray(row)) {
      return null;
    }
    rows.push(
      row
        .slice(0, PREVIEW_TABLE_MAX_COLUMNS)
        .map((cell) =>
          typeof cell === "string" ? clipPoints(cell, PREVIEW_TABLE_MAX_CELL_CHARS) : "",
        ),
    );
  }
  const width = Math.max(0, ...rows.map((row) => row.length));
  if (width === 0 || !rows.some((row) => row.some((cell) => cell.trim().length > 0))) {
    return null;
  }
  const padded = rows.map((row) => [...row, ...Array<string>(width - row.length).fill("")]);
  const sheet =
    typeof record.sheet === "string" && record.sheet.trim().length > 0
      ? clipPoints(record.sheet.trim(), SHEET_NAME_MAX_CHARS)
      : null;
  return {
    sheet,
    rows: padded,
    truncatedRows: record.truncated_rows === true || record.rows.length > PREVIEW_TABLE_MAX_ROWS,
    truncatedCols:
      record.truncated_cols === true ||
      record.rows.some((row) => Array.isArray(row) && row.length > PREVIEW_TABLE_MAX_COLUMNS),
  };
}

// HTML and SVG cards show their source text; they are only ever rendered in
// the viewer's sandboxed frame.
const TEXT_KINDS: ReadonlySet<ViewerKind> = new Set(["markdown", "text", "json", "html", "svg"]);
const TABLE_KINDS: ReadonlySet<ViewerKind> = new Set(["csv", "spreadsheet"]);

export interface LivePreviewInput {
  readonly kind: ViewerKind | null;
  readonly extension: string;
  readonly previewText: string | null;
  readonly previewTextTruncated: boolean;
  readonly previewTable: PreviewTable | null;
  /** The card comes from a backend that sends live previews. */
  readonly livePreview: boolean;
}

/**
 * Choose the live preview for a file card. Text and Markdown files paint their
 * excerpt as text and tabular files a mini table. A current card for a text
 * file without an excerpt gets the type tile, never the snapshot image; only
 * an older card (no `live_preview` marker) and every non-text kind return
 * `null` and keep the image thumbnail.
 */
export function livePreviewFor(input: LivePreviewInput): LivePreview | null {
  const { kind, previewText, previewTable } = input;
  if (kind === null) {
    return null;
  }
  const ext = input.extension.toLowerCase();
  if (previewTable !== null && (TABLE_KINDS.has(kind) || ext === ".tsv")) {
    return { type: "table", table: previewTable };
  }
  if (!TEXT_KINDS.has(kind)) {
    return null;
  }
  if (previewText !== null) {
    return {
      type: kind === "markdown" ? "markdown" : "text",
      text: previewText,
      truncated: input.previewTextTruncated,
    };
  }
  return input.livePreview ? { type: "tile" } : null;
}

/**
 * The preview of a card that shows one page of a document: the text of that
 * page (the card's `excerpt`) as light Markdown, instead of the file's first
 * lines or its thumbnail. `null` for a card without a page or page text, so
 * whole-file and older cards keep their usual preview.
 */
export function pageExcerptPreview(
  page: number | null,
  excerpt: string | null,
): Extract<LivePreview, { type: "markdown" | "text" }> | null {
  if (page === null || excerpt === null || excerpt.trim().length === 0) {
    return null;
  }
  const points = Array.from(excerpt.trim());
  const truncated = points.length > PREVIEW_TEXT_MAX_CHARS;
  return {
    type: "markdown",
    text: truncated ? points.slice(0, PREVIEW_TEXT_MAX_CHARS).join("") : points.join(""),
    truncated,
  };
}

const CURRENCY_SIGNS = "$€£¥";

/** Whether a table cell reads as a number, so the card right-aligns it. */
export function isNumericCell(value: string): boolean {
  let text = value.trim();
  if (text.startsWith("-") || text.startsWith("+")) {
    text = text.slice(1);
  }
  if (text.length > 0 && CURRENCY_SIGNS.includes(text[0])) {
    text = text.slice(1).trimStart();
  }
  if (text.endsWith("%")) {
    text = text.slice(0, -1).trimEnd();
  }
  const [whole, fraction, ...rest] = text.split(".");
  if (rest.length > 0 || (fraction !== undefined && !/^\d+$/.test(fraction))) {
    return false;
  }
  const groups = whole.split(",");
  return (
    groups.every((group) => /^\d+$/.test(group)) &&
    (groups.length === 1 ||
      (groups[0].length <= 3 && groups.slice(1).every((group) => group.length === 3)))
  );
}
