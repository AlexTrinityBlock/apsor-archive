/**
 * Internal drag-and-drop of Library items (files and folders, one or many).
 *
 * The custom MIME type identifies an internal drag in every drop target,
 * including the breadcrumb trail in the header. Browsers hide drag data until
 * the drop, so the dragged items also live in a module-level slot for the
 * duration of the drag; that lets every target show whether a drop is allowed
 * while the pointer hovers. Items are references, never bytes.
 */
import { parentPath } from "../../../lib/format";
import type { OwnClipboardItem } from "./library-clipboard";

export const INTERNAL_DRAG_MIME = "application/x-apsor-archive-items";

/** An own file or folder taking part in a drag, paste, or drop. */
export type LibraryItemRef = OwnClipboardItem;

let currentDrag: readonly LibraryItemRef[] | null = null;

export function beginLibraryDrag(items: readonly LibraryItemRef[]): void {
  currentDrag = items.length > 0 ? items : null;
}

export function endLibraryDrag(): void {
  currentDrag = null;
}

export function currentLibraryDrag(): readonly LibraryItemRef[] | null {
  return currentDrag;
}

export function encodeDragItems(items: readonly LibraryItemRef[]): string {
  return JSON.stringify(items);
}

function isItemRef(value: unknown): value is LibraryItemRef {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const record = value as Record<string, unknown>;
  if (record.source !== "own" || typeof record.name !== "string") {
    return false;
  }
  if (typeof record.path !== "string" || !record.path.startsWith("/")) {
    return false;
  }
  if (record.kind === "folder") {
    return true;
  }
  return (
    record.kind === "file" &&
    typeof record.fileId === "number" &&
    Number.isInteger(record.fileId) &&
    record.fileId > 0
  );
}

/** Parse drag data written by `encodeDragItems`; anything else is null. */
export function decodeDragItems(raw: string): LibraryItemRef[] | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed) || parsed.length === 0 || !parsed.every(isItemRef)) {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export type DropBlockReason = "here" | "inside";

/**
 * Why `item` cannot be dropped into `target`, or null when it can: an item
 * already in `target` has nowhere to go, and a folder cannot enter itself or
 * its own subtree.
 */
export function dropBlockReason(
  item: LibraryItemRef,
  target: string,
): DropBlockReason | null {
  if (item.kind === "folder" && (target === item.path || target.startsWith(`${item.path}/`))) {
    return "inside";
  }
  if (parentPath(item.path) === target) {
    return "here";
  }
  return null;
}

export interface DropPlan {
  readonly movable: readonly LibraryItemRef[];
  readonly blocked: readonly LibraryItemRef[];
}

export function planDrop(items: readonly LibraryItemRef[], target: string): DropPlan {
  const movable: LibraryItemRef[] = [];
  const blocked: LibraryItemRef[] = [];
  for (const item of items) {
    (dropBlockReason(item, target) === null ? movable : blocked).push(item);
  }
  return { movable, blocked };
}

/** True when at least one dragged item can land in `target`. */
export function canDropAny(items: readonly LibraryItemRef[], target: string): boolean {
  return items.some((item) => dropBlockReason(item, target) === null);
}

/**
 * The items a drag that starts on `origin` carries: the whole selection when
 * `origin` is part of it, otherwise `origin` alone.
 */
export function dragItemsFrom(
  origin: LibraryItemRef,
  selected: readonly LibraryItemRef[],
): readonly LibraryItemRef[] {
  const inSelection = selected.some((item) => sameItem(item, origin));
  return inSelection ? selected : [origin];
}

export function sameItem(left: LibraryItemRef, right: LibraryItemRef): boolean {
  if (left.kind === "file" && right.kind === "file") {
    return left.fileId === right.fileId;
  }
  return left.kind === right.kind && left.path === right.path;
}
