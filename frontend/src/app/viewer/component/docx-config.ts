/**
 * Shared DOCX rendering primitives.
 *
 * The viewer and the library thumbnail renderer both load `docx-preview` into
 * a sandboxed frame, so the blank document, render options, and hardening pass
 * live here instead of being duplicated. The frame never allows scripts.
 */

import { clampPage } from "./page-target";

/** A blank, script-free document used as the `srcDoc` of a DOCX frame. */
export const DOCX_FRAME = `<!doctype html>
<html>
  <head>
    <meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; font-src data:; base-uri 'none'; form-action 'none';">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
      html, body { margin: 0; padding: 0; background: #f3edde; }
      body { min-height: 0; }
    </style>
  </head>
  <body></body>
</html>`;

/** `docx-preview` options shared by the viewer and the thumbnail renderer. */
export const DOCX_OPTIONS = {
  inWrapper: true,
  breakPages: true,
  ignoreWidth: false,
  ignoreHeight: true,
  ignoreFonts: false,
  renderHeaders: true,
  renderFooters: true,
  renderFootnotes: true,
  renderEndnotes: true,
  useBase64URL: true,
  renderChanges: false,
  renderComments: false,
  renderAltChunks: false,
  hideWrapperOnPrint: true,
} as const;

/**
 * The viewer's options: the shared ones plus Word's last rendered page breaks,
 * so the viewer paginates like the archive counts DOCX pages and a citation
 * can scroll to the page it came from. Thumbnails keep the shared options.
 */
export const DOCX_VIEWER_OPTIONS = {
  ...DOCX_OPTIONS,
  ignoreLastRenderedPageBreak: false,
} as const;

/** The rendered page elements of a DOCX frame, in document order. */
export function docxPageElements(frameDocument: Document): HTMLElement[] {
  return Array.from(
    frameDocument.querySelectorAll<HTMLElement>("section.docx, .docx-wrapper > section"),
  );
}

/** The computed vertical overflow of an element (injectable for tests). */
export type OverflowYOf = (element: Element) => string;

const computedOverflowY: OverflowYOf = (element) => getComputedStyle(element).overflowY;

/**
 * The nearest ancestor of `element` (inclusive) that the reader can scroll
 * vertically: `overflow-y` is `auto` or `scroll` and its content overflows.
 * An `overflow: hidden` layout container is never returned, so scrolling it
 * cannot shift the surrounding page out of reach.
 */
export function findVerticalScrollOwner(
  element: Element | null,
  overflowYOf: OverflowYOf = computedOverflowY,
): HTMLElement | null {
  let node = element;
  while (node) {
    const overflowY = overflowYOf(node);
    if (
      (overflowY === "auto" || overflowY === "scroll") &&
      node.scrollHeight > node.clientHeight
    ) {
      return node as HTMLElement;
    }
    node = node.parentElement;
  }
  return null;
}

/**
 * Scroll `target` (an element inside a DOCX frame) to `offset` pixels below
 * the top of the frame's scroll owner. The frame is sized to its content, so
 * the owner is the surrounding dialog or panel body. Only that owner moves:
 * `scrollIntoView` would also scroll every `overflow: hidden` ancestor, such as
 * the chat layout, and leave the page shifted with no way to scroll it back.
 * Returns false when there is no scroll owner.
 */
export function scrollFrameTarget(
  frame: HTMLIFrameElement,
  target: Element,
  overflowYOf: OverflowYOf = computedOverflowY,
  offset = 0,
): boolean {
  const owner = findVerticalScrollOwner(frame.parentElement, overflowYOf);
  if (!owner) {
    return false;
  }
  const targetTop = frame.getBoundingClientRect().top + target.getBoundingClientRect().top;
  owner.scrollTop += targetTop - owner.getBoundingClientRect().top - offset;
  return true;
}

/**
 * Scroll the `page`-th rendered page (1-based, clamped) of a DOCX frame to the
 * top of the frame's scroll owner (see `scrollFrameTarget`). Returns false when
 * nothing was scrolled (no pages or no scroll owner).
 */
export function scrollToDocxPage(
  frame: HTMLIFrameElement,
  page: number,
  overflowYOf: OverflowYOf = computedOverflowY,
): boolean {
  const frameDocument = frame.contentDocument;
  if (!frameDocument) {
    return false;
  }
  const pages = docxPageElements(frameDocument);
  if (pages.length === 0) {
    return false;
  }
  return scrollFrameTarget(frame, pages[clampPage(page, pages.length) - 1], overflowYOf);
}

/**
 * Remove every active element and event handler `docx-preview` may have copied
 * from the package. The frame already has scripts disabled; this second pass
 * keeps imported markup inert as well.
 */
export function hardenFrame(document: Document) {
  document.querySelectorAll("script, iframe, object, embed, link, base").forEach((node) => {
    node.remove();
  });
  document.querySelectorAll("meta[http-equiv='refresh' i]").forEach((node) => node.remove());
  document.querySelectorAll<HTMLAnchorElement>("a[href]").forEach((link) => {
    if (link.protocol !== "http:" && link.protocol !== "https:") {
      link.removeAttribute("href");
      return;
    }
    link.target = "_blank";
    link.rel = "noopener noreferrer nofollow";
  });
  document.querySelectorAll("*").forEach((element) => {
    for (const attribute of Array.from(element.attributes)) {
      if (attribute.name.toLowerCase().startsWith("on")) {
        element.removeAttribute(attribute.name);
      }
    }
  });
}

/** Horizontal breathing room kept around a scaled page, in CSS pixels. */
export const DOCX_FIT_GUTTER = 16;

/**
 * Scale that fits the widest DOCX page inside a frame of `frameWidth`.
 *
 * `docx-preview` centres fixed-width pages in a flex column, so a page wider
 * than a narrow frame (phone modal, chat preview panel) overflows to the left
 * where it cannot be scrolled to. Pages are scaled down to fit instead and
 * never scaled up.
 */
export function docxFitScale(frameWidth: number, pageWidth: number): number {
  if (Number.isNaN(frameWidth) || Number.isNaN(pageWidth) || frameWidth <= 0 || pageWidth <= 0) {
    return 1;
  }
  const available = Math.max(1, frameWidth - DOCX_FIT_GUTTER * 2);
  return Math.min(1, Math.round((available / pageWidth) * 1000) / 1000);
}

/** Apply `docxFitScale` to a rendered frame document; returns the scale used. */
export function fitDocxPages(frameDocument: Document, frameWidth: number): number {
  const body = frameDocument.body;
  body.style.zoom = "1";
  let pageWidth = 0;
  docxPageElements(frameDocument).forEach((page) => {
    pageWidth = Math.max(pageWidth, page.offsetWidth);
  });
  const scale = docxFitScale(frameWidth, pageWidth);
  body.style.zoom = scale < 1 ? String(scale) : "";
  return scale;
}
