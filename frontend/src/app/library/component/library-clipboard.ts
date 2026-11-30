import { useSyncExternalStore } from "react";

/**
 * The Library's in-app clipboard for Copy / Paste.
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

export interface ClipboardState {
  readonly ownerUserId: number;
  readonly items: readonly ClipboardItem[];
}

let state: ClipboardState | null = null;
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) {
    listener();
  }
}

/** Replace the clipboard with `items`, copied by `ownerUserId`. */
export function setLibraryClipboard(
  ownerUserId: number,
  items: readonly ClipboardItem[],
): void {
  state = items.length > 0 ? { ownerUserId, items } : null;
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
  if (current === null || userId === null || userId === undefined) {
    return [];
  }
  return current.ownerUserId === userId ? current.items : [];
}

/** Subscribe a component to the clipboard for the signed-in account. */
export function useLibraryClipboard(
  userId: number | null | undefined,
): readonly ClipboardItem[] {
  const current = useSyncExternalStore(subscribe, snapshot, snapshot);
  return clipboardItemsFor(current, userId);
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

/**
 * The first free name for a pasted item in a folder that already holds
 * `taken` names. The original name is kept when free; otherwise
 * `name (copy).ext`, then `name (copy 2).ext`, and so on. Comparison is
 * case-sensitive, like archive paths.
 */
export function pasteName(
  name: string,
  kind: "file" | "folder",
  taken: ReadonlySet<string>,
): string {
  if (!taken.has(name)) {
    return name;
  }
  const [stem, ext] = splitExtension(name, kind);
  for (let index = 1; index < 10_000; index += 1) {
    const suffix = index === 1 ? " (copy)" : ` (copy ${index})`;
    const candidate = `${stem}${suffix}${ext}`;
    if (!taken.has(candidate)) {
      return candidate;
    }
  }
  return `${stem} (copy ${Date.now()})${ext}`;
}

export interface PastePlanEntry {
  readonly item: ClipboardItem;
  readonly targetPath: string;
}

/**
 * Plan a paste of `items` into `folder`: one destination path per item,
 * reserving every chosen name so two pasted items never collide either.
 */
export function planPaste(
  items: readonly ClipboardItem[],
  folder: string,
  existingNames: Iterable<string>,
): PastePlanEntry[] {
  const taken = new Set(existingNames);
  const prefix = folder.endsWith("/") ? folder : `${folder}/`;
  return items.map((item) => {
    const name = pasteName(item.name, item.kind, taken);
    taken.add(name);
    return { item, targetPath: `${prefix}${name}` };
  });
}

/** Whether pasting a folder into `folder` would copy it into its own subtree. */
export function pastesIntoItself(item: ClipboardItem, folder: string): boolean {
  if (item.source !== "own" || item.kind !== "folder") {
    return false;
  }
  return folder === item.path || folder.startsWith(`${item.path}/`);
}
