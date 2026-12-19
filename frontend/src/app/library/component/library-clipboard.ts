import { useSyncExternalStore } from "react";

import { parentPath } from "../../../lib/format";

/**
 * The Library's in-app clipboard for Copy / Cut / Paste.
 *
 * It holds references to archive items (ids and paths), never bytes, and it is
 * not the operating-system clipboard. It lives in memory for this tab only and
 * is tagged with the account that copied, so a later account in the same tab
 * (sign-out, impersonation) never sees or pastes it.
 */
export type ClipboardItem =
  | {
      readonly source: "own";
      readonly kind: "file";
      readonly fileId: number;
      readonly name: string;
      readonly path: string;
    }
  | {
      readonly source: "own";
      readonly kind: "folder";
      readonly name: string;
      readonly path: string;
      /** A system folder: it can be copied but never cut, moved, or trashed. */
      readonly locked?: boolean;
    }
  | {
      readonly source: "shared";
      readonly kind: "file";
      readonly shareId: number;
      readonly fileId: number;
      readonly name: string;
    }
  | {
      readonly source: "shared";
      readonly kind: "folder";
      readonly shareId: number;
      /** Path relative to the shared root; `/` is the shared folder itself. */
      readonly path: string;
      readonly name: string;
    };

/** An item in the signed-in account's own archive. */
export type OwnClipboardItem = Extract<ClipboardItem, { readonly source: "own" }>;

/**
 * `copy` duplicates on paste; `cut` moves on paste. Only own items can be cut:
 * a shared item is read-only for the recipient.
 */
export type ClipboardMode = "copy" | "cut";

export interface ClipboardState {
  readonly ownerUserId: number;
  readonly items: readonly ClipboardItem[];
  readonly mode: ClipboardMode;
}

let state: ClipboardState | null = null;
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) {
    listener();
  }
}

/**
 * Replace the clipboard with `items`, copied (or cut) by `ownerUserId`. A cut
 * that includes a shared item falls back to copy, because shared items are
 * read-only.
 */
export function setLibraryClipboard(
  ownerUserId: number,
  items: readonly ClipboardItem[],
  mode: ClipboardMode = "copy",
): void {
  const effectiveMode =
    mode === "cut" && items.every((item) => item.source === "own") ? "cut" : "copy";
  state = items.length > 0 ? { ownerUserId, items, mode: effectiveMode } : null;
  emit();
}

export function clearLibraryClipboard(): void {
  state = null;
  emit();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function snapshot(): ClipboardState | null {
  return state;
}

/** The clipboard items visible to `userId`; empty for any other account. */
export function clipboardItemsFor(
  current: ClipboardState | null,
  userId: number | null | undefined,
): readonly ClipboardItem[] {
  return clipboardStateFor(current, userId)?.items ?? [];
}

/** The whole clipboard state visible to `userId`, or null. */
export function clipboardStateFor(
  current: ClipboardState | null,
  userId: number | null | undefined,
): ClipboardState | null {
  if (current === null || userId === null || userId === undefined) {
    return null;
  }
  return current.ownerUserId === userId ? current : null;
}

/** Subscribe a component to the clipboard for the signed-in account. */
export function useLibraryClipboard(
  userId: number | null | undefined,
): readonly ClipboardItem[] {
  const current = useSyncExternalStore(subscribe, snapshot, snapshot);
  return clipboardItemsFor(current, userId);
}

/** Subscribe to the clipboard state (items and copy/cut mode) for `userId`. */
export function useLibraryClipboardState(
  userId: number | null | undefined,
): ClipboardState | null {
  const current = useSyncExternalStore(subscribe, snapshot, snapshot);
  return clipboardStateFor(current, userId);
}

export interface CutMarkers {
  readonly fileIds: ReadonlySet<number>;
  readonly folderPaths: ReadonlySet<string>;
}

const NO_CUT_MARKERS: CutMarkers = {
  fileIds: new Set<number>(),
  folderPaths: new Set<string>(),
};

/** The own items waiting to be moved by a paste, for the dimmed "cut" look. */
export function cutMarkersFor(current: ClipboardState | null): CutMarkers {
  if (current?.mode !== "cut") {
    return NO_CUT_MARKERS;
  }
  const fileIds = new Set<number>();
  const folderPaths = new Set<string>();
  for (const item of current.items) {
    if (item.source !== "own") {
      continue;
    }
    if (item.kind === "file") {
      fileIds.add(item.fileId);
    } else {
      folderPaths.add(item.path);
    }
  }
  return { fileIds, folderPaths };
}

function splitExtension(name: string, kind: "file" | "folder"): [string, string] {
  if (kind === "folder") {
    return [name, ""];
  }
  const dot = name.lastIndexOf(".");
  if (dot <= 0) {
    return [name, ""];
  }
  return [name.slice(0, dot), name.slice(dot)];
}

function collisionSuffix(index: number, mode: ClipboardMode): string {
  if (mode === "cut") {
    return ` (${index + 1})`;
  }
  return index === 1 ? " (copy)" : ` (copy ${index})`;
}

/**
 * The first free name for a pasted item in a folder that already holds
 * `taken` names. The original name is kept when free; otherwise a copy gets
 * `name (copy).ext`, then `name (copy 2).ext`, and a moved (cut) item gets
 * `name (2).ext`, then `name (3).ext`, and so on. Comparison is
 * case-sensitive, like archive paths.
 */
export function pasteName(
  name: string,
  kind: "file" | "folder",
  taken: ReadonlySet<string>,
  mode: ClipboardMode = "copy",
): string {
  if (!taken.has(name)) {
    return name;
  }
  const [stem, ext] = splitExtension(name, kind);
  for (let index = 1; index < 10_000; index += 1) {
    const candidate = `${stem}${collisionSuffix(index, mode)}${ext}`;
    if (!taken.has(candidate)) {
      return candidate;
    }
  }
  return `${stem} (${Date.now()})${ext}`;
}

export interface PastePlanEntry {
  readonly item: ClipboardItem;
  readonly targetPath: string;
  /** A cut item that already lives in the paste folder: nothing to move. */
  readonly alreadyHere: boolean;
}

/** Whether an own item lives directly in `folder`. */
export function itemLivesIn(item: ClipboardItem, folder: string): boolean {
  return item.source === "own" && parentPath(item.path) === folder;
}

/**
 * Plan a paste of `items` into `folder`: one destination path per item,
 * reserving every chosen name so two pasted items never collide either. A
 * cut item already in `folder` is marked `alreadyHere` and keeps its name.
 */
export function planPaste(
  items: readonly ClipboardItem[],
  folder: string,
  existingNames: Iterable<string>,
  mode: ClipboardMode = "copy",
): PastePlanEntry[] {
  const taken = new Set(existingNames);
  const prefix = folder.endsWith("/") ? folder : `${folder}/`;
  return items.map((item) => {
    if (mode === "cut" && itemLivesIn(item, folder)) {
      return { item, targetPath: `${prefix}${item.name}`, alreadyHere: true };
    }
    const name = pasteName(item.name, item.kind, taken, mode);
    taken.add(name);
    return { item, targetPath: `${prefix}${name}`, alreadyHere: false };
  });
}

/** Whether pasting a folder into `folder` would put it into its own subtree. */
export function pastesIntoItself(item: ClipboardItem, folder: string): boolean {
  if (item.source !== "own" || item.kind !== "folder") {
    return false;
  }
  return folder === item.path || folder.startsWith(`${item.path}/`);
}

export type SharedClipboardItem = Extract<ClipboardItem, { readonly source: "shared" }>;

export interface PasteGroups {
  /** Own items to copy or move with the generated file/folder operations. */
  readonly own: readonly { readonly item: OwnClipboardItem; readonly targetPath: string }[];
  /** Shared items, always copied through the shared-with-me service. */
  readonly shared: readonly { readonly item: SharedClipboardItem; readonly targetPath: string }[];
  /** Cut items already in the paste folder. */
  readonly alreadyHere: number;
  /** Folders that would land inside themselves. */
  readonly intoItself: readonly ClipboardItem[];
}

/** Sort a paste plan into the operations that carry it out. */
export function groupPastePlan(plan: readonly PastePlanEntry[], folder: string): PasteGroups {
  const own: { item: OwnClipboardItem; targetPath: string }[] = [];
  const shared: { item: SharedClipboardItem; targetPath: string }[] = [];
  const intoItself: ClipboardItem[] = [];
  let alreadyHere = 0;
  for (const { item, targetPath, alreadyHere: here } of plan) {
    if (here) {
      alreadyHere += 1;
    } else if (pastesIntoItself(item, folder)) {
      intoItself.push(item);
    } else if (item.source === "own") {
      own.push({ item, targetPath });
    } else {
      shared.push({ item, targetPath });
    }
  }
  return { own, shared, alreadyHere, intoItself };
}
