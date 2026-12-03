/**
 * Find and mark a cited passage inside a rendered DOCX frame.
 *
 * When the viewer opens at a chunk (a citation or a shown file card), the
 * chunk's indexed text names the paragraph it starts in. The viewer looks for
 * the first rendered paragraph whose text contains the start of the chunk,
 * scrolls only the frame's scroll owner to it, and marks it with a class that
 * fades out through a CSS animation. The frame never runs scripts: the
 * highlight is a stylesheet injected into its head, and the class is removed
 * from the parent window. Without a match the viewer falls back to the page.
 */

import { clampPage } from "./page-target";
import {
  docxPageElements,
  scrollFrameTarget,
  scrollToDocxPage,
  type OverflowYOf,
} from "./docx-config";

/** Code points of a chunk line used to find its paragraph. */
export const ANCHOR_NEEDLE_CHARS = 48;
/** A shorter needle is too likely to match an unrelated paragraph. */
export const ANCHOR_MIN_CHARS = 8;
/** At most this many lines of a chunk are tried, in order. */
const ANCHOR_MAX_NEEDLES = 3;

/** The class that marks the cited paragraph, and its stylesheet id. */
export const DOCX_ANCHOR_CLASS = "apsor-docx-anchor";
const DOCX_ANCHOR_STYLE_ID = "apsor-docx-anchor-style";
/** How long the mark stays on the paragraph (the CSS fade ends before). */
export const DOCX_ANCHOR_HIGHLIGHT_MS = 3_200;
/** Room kept above the cited paragraph so the reader sees its context. */
export const DOCX_ANCHOR_OFFSET = 32;

const DOCX_ANCHOR_CSS = `
.${DOCX_ANCHOR_CLASS} {
  border-radius: 2px;
  animation: ${DOCX_ANCHOR_CLASS}-fade 2.8s ease-out forwards;
}
@keyframes ${DOCX_ANCHOR_CLASS}-fade {
  0%, 45% {
    background-color: rgba(240, 190, 60, 0.42);
    box-shadow: 0 0 0 4px rgba(240, 190, 60, 0.42);
  }
  100% {
    background-color: rgba(240, 190, 60, 0);
    box-shadow: 0 0 0 4px rgba(240, 190, 60, 0);
  }
}
@media (prefers-reduced-motion: reduce) {
  .${DOCX_ANCHOR_CLASS} { animation-timing-function: step-end; }
}`;

// Zero-width characters Word and docx-preview may leave between runs.
const INVISIBLE = /[\s\u200b-\u200d\u2060\ufeff]+/gu;

/**
 * The comparison key of a text: NFKC (full-width forms, ligatures, and
 * non-breaking spaces fold), case-folded, with every whitespace run removed.
 * Removing (rather than collapsing) whitespace keeps a tab the index stored as
 * `\t` matching a tab stop the renderer drew as an empty span.
 */
export function anchorMatchKey(text: string): string {
  return text.normalize("NFKC").toLowerCase().replace(INVISIBLE, "");
}

/** The first `limit` code points of a key, so CJK and emoji never split. */
function prefixPoints(value: string, limit: number): string {
  return Array.from(value).slice(0, limit).join("");
}

const TABLE_CELL_SEPARATOR = " | ";

/**
 * The needles that locate a chunk's paragraph, best first: prefixes of its
 * first non-empty paragraph lines, then the first cell of a table row (the
 * index joins a row's cells as `cell | cell`, which no rendered paragraph
 * contains). Lines shorter than `ANCHOR_MIN_CHARS` after normalization (a
 * paragraph tail where the chunk starts mid-sentence) are skipped.
 */
export function anchorNeedles(chunkText: string | null | undefined): string[] {
  if (!chunkText) {
    return [];
  }
  // Classify before trimming: an empty first cell leaves a leading " | ".
  const lines = chunkText.split(/\r?\n/).filter((line) => line.trim().length > 0);
  const paragraphs = lines
    .filter((line) => !line.includes(TABLE_CELL_SEPARATOR))
    .map((line) => line.trim());
  const cells = lines
    .filter((line) => line.includes(TABLE_CELL_SEPARATOR))
    .map(
      (line) =>
        line
          .split(TABLE_CELL_SEPARATOR)
          .map((cell) => cell.trim())
          .find((cell) => cell.length > 0) ?? "",
    );
  const needles: string[] = [];
  for (const line of [...paragraphs, ...cells]) {
    const needle = prefixPoints(anchorMatchKey(line), ANCHOR_NEEDLE_CHARS);
    if (Array.from(needle).length >= ANCHOR_MIN_CHARS && !needles.includes(needle)) {
      needles.push(needle);
    }
    if (needles.length >= ANCHOR_MAX_NEEDLES) {
      break;
    }
  }
  return needles;
}

/**
 * The first element whose normalized text contains a needle. Needles are tried
 * in order, so a match on the chunk's first line always wins over a later one.
 */
export function findAnchorElement<T>(
  elements: readonly T[],
  needles: readonly string[],
  textOf: (element: T) => string,
): T | null {
  if (needles.length === 0 || elements.length === 0) {
    return null;
  }
  const keys = elements.map((element) => anchorMatchKey(textOf(element)));
  for (const needle of needles) {
    const index = keys.findIndex((key) => key.includes(needle));
    if (index >= 0) {
      return elements[index];
    }
  }
  return null;
}

export type DocxSearchScope = "page" | "document";

/**
 * Where to look for the cited paragraph. An explicit page (a card that shows
 * one page) is searched first, then the whole document. A page derived from
 * the chunk itself is only a fallback, so the whole document is searched.
 */
export function docxSearchScopes(page: number | null, explicitPage: boolean): DocxSearchScope[] {
  return page !== null && explicitPage ? ["page", "document"] : ["document"];
}

/** Elements that can hold a cited paragraph, outside page headers and footers. */
export interface AnchorRoot {
  querySelectorAll(selector: string): ArrayLike<Element>;
}

function paragraphsIn(root: AnchorRoot): Element[] {
  return Array.from(root.querySelectorAll("p")).filter(
    (element) => element.closest("header, footer") === null,
  );
}

const elementText = (element: Element) => element.textContent ?? "";

export interface DocxAnchorRequest {
  /** The page to open at (explicit or the chunk's), 1-based; clamped here. */
  readonly page: number | null;
  /** The page came from the card itself, not from the chunk. */
  readonly explicitPage: boolean;
  /** The cited chunk's indexed text, when known. */
  readonly chunkText: string | null;
}

/** Locate the cited paragraph in a rendered DOCX document, or `null`. */
export function locateDocxAnchor(
  frameDocument: Document,
  request: DocxAnchorRequest,
): Element | null {
  const needles = anchorNeedles(request.chunkText);
  if (needles.length === 0) {
    return null;
  }
  for (const scope of docxSearchScopes(request.page, request.explicitPage)) {
    let root: AnchorRoot = frameDocument;
    if (scope === "page") {
      const pages = docxPageElements(frameDocument);
      if (pages.length === 0 || request.page === null) {
        continue;
      }
      root = pages[clampPage(request.page, pages.length) - 1];
    }
    const found = findAnchorElement(paragraphsIn(root), needles, elementText);
    if (found !== null) {
      return found;
    }
  }
  return null;
}

/** Add the highlight stylesheet to a frame once (re-added after a re-render). */
function ensureAnchorStyle(frameDocument: Document) {
  if (frameDocument.getElementById(DOCX_ANCHOR_STYLE_ID)) {
    return;
  }
  const style = frameDocument.createElement("style");
  style.id = DOCX_ANCHOR_STYLE_ID;
  style.textContent = DOCX_ANCHOR_CSS;
  frameDocument.head.append(style);
}

/** Remove the highlight from every paragraph of a frame. */
export function clearDocxHighlight(frameDocument: Document) {
  frameDocument.querySelectorAll(`.${DOCX_ANCHOR_CLASS}`).forEach((element) => {
    element.classList.remove(DOCX_ANCHOR_CLASS);
  });
}

function highlightElement(frameDocument: Document, element: Element) {
  ensureAnchorStyle(frameDocument);
  clearDocxHighlight(frameDocument);
  element.classList.add(DOCX_ANCHOR_CLASS);
}

export type DocxJumpResult = "paragraph" | "page" | "none";

/**
 * Open a rendered DOCX frame at a cited passage: scroll its paragraph into
 * view and mark it, else scroll to the page, else leave the frame alone.
 */
export function jumpToDocxAnchor(
  frame: HTMLIFrameElement,
  request: DocxAnchorRequest,
  overflowYOf?: OverflowYOf,
): DocxJumpResult {
  const frameDocument = frame.contentDocument;
  if (!frameDocument) {
    return "none";
  }
  const anchor = locateDocxAnchor(frameDocument, request);
  if (anchor !== null) {
    scrollFrameTarget(frame, anchor, overflowYOf, DOCX_ANCHOR_OFFSET);
    highlightElement(frameDocument, anchor);
    return "paragraph";
  }
  if (request.page !== null && scrollToDocxPage(frame, request.page, overflowYOf)) {
    return "page";
  }
  return "none";
}
