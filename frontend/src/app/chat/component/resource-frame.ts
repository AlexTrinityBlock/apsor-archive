import type { CSSProperties } from "react";

import {
  thumbnailAspect,
  type ThumbnailInfo,
} from "../../viewer/component/thumbnail";

/** A presented-resource preview never exceeds this edge, in CSS pixels. */
export const PREVIEW_MAX_EDGE = 420;

/** Width of a preview box that fits a thumbnail inside the 420px square. */
export function previewBoxWidth(thumbnail: ThumbnailInfo): number {
  const ratio = thumbnail.width / thumbnail.height;
  return Math.round(ratio >= 1 ? PREVIEW_MAX_EDGE : PREVIEW_MAX_EDGE * ratio);
}

/**
 * Inline size for a framed preview. The aspect ratio comes from the server
 * thumbnail, so the box is final before any image or PDF byte arrives.
 */
export function framedThumbnailStyle(thumbnail: ThumbnailInfo): CSSProperties {
  return {
    width: `min(100%, ${previewBoxWidth(thumbnail)}px)`,
    aspectRatio: thumbnailAspect(thumbnail),
  };
}

/** The page to draw: the requested one when the document has it, else 1. */
export function pdfThumbPage(page: number | null, numPages: number): number {
  if (page === null || !Number.isInteger(page) || page < 1 || page > numPages) {
    return 1;
  }
  return page;
}

/** Whether the server thumbnail (always page 1) may paint under the page. */
export function showsFirstPage(page: number | null): boolean {
  return page === null || page === 1;
}
