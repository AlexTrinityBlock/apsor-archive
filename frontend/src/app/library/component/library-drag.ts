/**
 * Internal drag-and-drop of Library items (files and folders, one or many).
 *
 * The custom MIME type identifies an internal drag in every drop target,
 * including the breadcrumb trail in the header. Browsers hide drag data until
 * the drop, so the dragged items also live in a module-level slot for the
 * duration of the drag; that lets every target show whether a drop is allowed
 * while the pointer hovers. Items are references, never bytes.
 */
import type { DragEvent } from "react";

import type { DirectorySchema, PathFileSchema } from "../../generated-apis-types/schemas";
import { parentPath } from "../../../lib/format";
import { isSystemFolder } from "../../component/system-folder";
import type { ClipboardItem, OwnClipboardItem } from "./library-clipboard";

export const INTERNAL_DRAG_MIME = "application/x-apsor-archive-items";

/** An own file or folder taking part in a drag, paste, or drop. */
export type LibraryItemRef = OwnClipboardItem;

let currentDrag: readonly LibraryItemRef[] | null = null;

/** An own file as a drag/clipboard reference. */
export function fileItemRef(file: PathFileSchema): LibraryItemRef {
  return {
    source: "own",
    kind: "file",
    fileId: file.file_id,
    name: file.file_name,
    path: file.raw_file_path,
  };
}

/** An own folder as a drag/clipboard reference. */
export function folderItemRef(folder: DirectorySchema): LibraryItemRef {
  return {
    source: "own",
    kind: "folder",
    name: folder.name,
    path: folder.path,
    ...(isSystemFolder(folder) ? { locked: true } : {}),
  };
}

export type DragKind = "items" | "external";

/** Whether a drag carries Library items, desktop files, or neither. */
export function resolveDragKind(event: DragEvent<HTMLElement>): DragKind | null {
  const types = Array.from(event.dataTransfer.types);
  if (currentDrag !== null || types.includes(INTERNAL_DRAG_MIME)) {
    return "items";
  }
  if (types.includes("Files")) {
    return "external";
  }
  return null;
}

/** Start an internal drag of `items` from a card or row. */
export function startItemDrag(
  event: DragEvent<HTMLElement>,
  items: readonly LibraryItemRef[],
): void {
  event.dataTransfer.setData(INTERNAL_DRAG_MIME, encodeDragItems(items));
  event.dataTransfer.setData("text/plain", items.map((item) => item.path).join("\n"));
  event.dataTransfer.effectAllowed = "copyMove";
  beginLibraryDrag(items);
}

/** The internal items a drop carries, from the live drag or its data. */
export function droppedItems(event: DragEvent<HTMLElement>): readonly LibraryItemRef[] | null {
  if (currentDrag !== null) {
    return currentDrag;
  }
  const raw = event.dataTransfer.getData(INTERNAL_DRAG_MIME);
  return raw ? decodeDragItems(raw) : null;
}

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
  // System folders never take part in a drag; the rest of a selection still does.
  return (inSelection ? selected : [origin]).filter((item) => !isLockedItem(item));
}

/** True for a system folder reference, which cannot be cut, moved, or trashed. */
export function isLockedItem(item: ClipboardItem): boolean {
  return item.source === "own" && item.kind === "folder" && item.locked === true;
}

export function sameItem(left: LibraryItemRef, right: LibraryItemRef): boolean {
  if (left.kind === "file" && right.kind === "file") {
    return left.fileId === right.fileId;
  }
  return left.kind === right.kind && left.path === right.path;
}
