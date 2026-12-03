import type { ViewerKind } from "./viewer-utils";

/** The 1-based, inclusive pages of the original document one chunk came from. */
export interface PageRange {
  readonly start: number;
  readonly end: number;
}

interface ChunkPages {
  readonly page_start?: number | null;
  readonly page_end?: number | null;
}

/** Viewers that can open a document at a page (PDF page, PPTX slide, DOCX page). */
const PAGED_KINDS: ReadonlySet<ViewerKind> = new Set<ViewerKind>(["pdf", "docx", "pptx"]);

function validPage(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

/** Read a chunk's page range; `null` when the chunk has no (valid) pages. */
export function chunkPageRange(chunk: ChunkPages | null | undefined): PageRange | null {
  if (!chunk || !validPage(chunk.page_start) || !validPage(chunk.page_end)) {
    return null;
  }
  if (chunk.page_end < chunk.page_start) {
    return null;
  }
  return { start: chunk.page_start, end: chunk.page_end };
}

/**
 * The page a viewer should open at for a cited chunk: its first page, only for
 * page-based viewers. Every other kind (and a chunk without pages) keeps the
 * viewer's normal start.
 */
export function pageJumpTarget(kind: ViewerKind, range: PageRange | null): number | null {
  if (range === null || !PAGED_KINDS.has(kind)) {
    return null;
  }
  return range.start;
}

/** Keep a requested page inside a document of `total` pages (1-based). */
export function clampPage(page: number, total: number): number {
  if (!Number.isFinite(total) || total < 1) {
    return 1;
  }
  if (!Number.isFinite(page)) {
    return 1;
  }
  return Math.min(Math.max(1, Math.trunc(page)), Math.trunc(total));
}

/** The translation key and values of a "p. N" / "pp. N–M" label. */
export function pageLabelParts(
  range: PageRange,
):
  | { readonly key: "library.viewer.citation.pageSingle"; readonly values: { page: number } }
  | {
      readonly key: "library.viewer.citation.pageRange";
      readonly values: { start: number; end: number };
    } {
  if (range.start === range.end) {
    return { key: "library.viewer.citation.pageSingle", values: { page: range.start } };
  }
  return {
    key: "library.viewer.citation.pageRange",
    values: { start: range.start, end: range.end },
  };
}

/**
 * Read an explicit 1-based page (a shown card's `page`, or a `?page=N` query
 * value). Accepts a positive safe integer or its plain decimal string; any
 * other value (zero, negative, fractional, huge, `"1e3"`, blank) is no page.
 */
export function readPageNumber(value: unknown): number | null {
  if (typeof value === "number") {
    return validPage(value) ? value : null;
  }
  if (typeof value !== "string" || !/^[1-9]\d{0,15}$/.test(value.trim())) {
    return null;
  }
  const parsed = Number(value.trim());
  return validPage(parsed) ? parsed : null;
}

/** The validated `page` query value of a same-origin viewer path, if any. */
export function viewerUrlPage(path: string | null | undefined): number | null {
  if (!path) {
    return null;
  }
  const query = path.indexOf("?");
  if (query < 0) {
    return null;
  }
  const hash = path.indexOf("#", query);
  const search = path.slice(query + 1, hash < 0 ? undefined : hash);
  return readPageNumber(new URLSearchParams(search).get("page"));
}

/**
 * The page a viewer opens at: an explicit page (a card that shows one page)
 * wins over the cited chunk's first page. Both apply only to page-based
 * viewers; the viewers clamp it to the rendered document.
 */
export function resolveJumpPage(
  kind: ViewerKind,
  explicitPage: number | null,
  chunkRange: PageRange | null,
): number | null {
  if (!PAGED_KINDS.has(kind)) {
    return null;
  }
  return validPage(explicitPage) ? explicitPage : pageJumpTarget(kind, chunkRange);
}
