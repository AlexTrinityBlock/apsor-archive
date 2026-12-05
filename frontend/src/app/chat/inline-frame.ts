/**
 * Pure rules for rendering a shown HTML or SVG file inside its chat card.
 *
 * The render itself is `viewer/component/SandboxedFrame` (docs/security.md,
 * "HTML and SVG previews"); this module only decides which cards get it, how
 * large a file may be, and how many frames may be live at once.
 */
import type { FramedKind } from "../viewer/component/sandboxed-frame";
import type { ViewerKind } from "../viewer/component/viewer-utils";
import type { ResourceMeta } from "./types";

/**
 * Largest original rendered inline, in bytes (text_edit's own file limit).
 * A larger file keeps the ordinary card and renders only in the viewer.
 */
export const INLINE_FRAME_MAX_BYTES = 512 * 1024;

/** Height cap of an inline frame in the transcript, in CSS pixels. */
export const INLINE_FRAME_CAP = 480;
/** The smaller cap on a phone-width transcript. */
export const INLINE_FRAME_CAP_NARROW = 340;
/** Viewport query that selects the narrow cap. */
export const INLINE_FRAME_NARROW_QUERY = "(max-width: 620px)";

/** Most frames that may run at once in one transcript. */
export const INLINE_FRAME_LIVE_LIMIT = 4;

/**
 * The framed kind a file card renders inline, or `null` for the ordinary card.
 *
 * Only an HTML or SVG file card whose size is known to fit (or unknown, on
 * an older card; the fetched text is checked again) renders. A read_file
 * chunk is only where the viewer opens; the card still renders the file.
 */
export function inlineFrameKind(
  resource: Pick<ResourceMeta, "resourceType" | "resourceId" | "page" | "sizeBytes">,
  kind: ViewerKind | null,
): FramedKind | null {
  if (resource.resourceType !== "file" || resource.resourceId === null) {
    return null;
  }
  if (kind !== "html" && kind !== "svg") {
    return null;
  }
  if (resource.page !== null) {
    // A card opened at one page keeps showing that page's text.
    return null;
  }
  if (resource.sizeBytes !== null && resource.sizeBytes > INLINE_FRAME_MAX_BYTES) {
    return null;
  }
  return kind;
}

/** Whether fetched text is small enough to frame inline. */
export function fitsInline(text: string): boolean {
  // UTF-16 length is at most the UTF-8 byte count for every code point but
  // never more than three times smaller; a cheap upper bound is enough here.
  return text.length <= INLINE_FRAME_MAX_BYTES;
}

/**
 * The visible height of a frame whose document reported `height`, and
 * whether the rest is cut (so the card shows the fade and "Open").
 */
export function cappedFrameHeight(
  height: number,
  cap: number,
): { readonly visible: number; readonly clipped: boolean } {
  return { visible: Math.min(height, cap), clipped: height > cap };
}

/**
 * Bounded set of live inline frames, oldest first.
 *
 * A card that scrolls near the viewport acquires a slot; when the set is
 * full the oldest holder is evicted (it shows its placeholder again, and
 * takes a slot back once one frees up or the reader asks for it). A card
 * that scrolls far away or unmounts releases its slot.
 */
export class FrameSlots {
  private readonly holders: string[] = [];
  private readonly listeners = new Set<() => void>();
  private readonly limit: number;

  constructor(limit: number = INLINE_FRAME_LIVE_LIMIT) {
    this.limit = Math.max(1, limit);
  }

  /** Take a slot for `id`; returns the evicted holder, if any. */
  acquire(id: string): string | null {
    const index = this.holders.indexOf(id);
    if (index !== -1) {
      return null;
    }
    let evicted: string | null = null;
    if (this.holders.length >= this.limit) {
      evicted = this.holders.shift() ?? null;
    }
    this.holders.push(id);
    this.emit();
    return evicted;
  }

  /** Give back the slot of `id` (no-op when it holds none). */
  release(id: string): void {
    const index = this.holders.indexOf(id);
    if (index === -1) {
      return;
    }
    this.holders.splice(index, 1);
    this.emit();
  }

  has(id: string): boolean {
    return this.holders.includes(id);
  }

  size(): number {
    return this.holders.length;
  }

  isFull(): boolean {
    return this.holders.length >= this.limit;
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  private emit(): void {
    for (const listener of this.listeners) {
      listener();
    }
  }
}

/** The transcript-wide slot set shared by every inline frame. */
export const inlineFrameSlots = new FrameSlots();
