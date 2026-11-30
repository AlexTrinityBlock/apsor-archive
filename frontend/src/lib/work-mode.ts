/**
 * Work mode: a browser-local, frontend-only preference that hides the chat
 * companion and swaps librarian portraits for line icons. It is never sent to
 * the server and never changes the account's companion preference, so turning
 * it off restores the companion exactly as it was.
 *
 * Every storage access is guarded: a private window or blocked storage reads
 * as OFF and keeps the in-tab value working from memory.
 */

/** The single localStorage key; its value is `"true"` or `"false"`. */
export const WORK_MODE_STORAGE_KEY = "apsor-archive.workMode";

/** The minimal storage surface this module needs (injectable for tests). */
export type WorkModeStorage = Pick<Storage, "getItem" | "setItem">;

function browserStorage(): WorkModeStorage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

/** Read the stored flag. Missing, malformed, or unreadable storage is OFF. */
export function readWorkMode(storage: WorkModeStorage | null = browserStorage()): boolean {
  try {
    return storage?.getItem(WORK_MODE_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

/** Persist the flag. Failure is ignored; the in-memory value still applies. */
export function writeWorkMode(
  value: boolean,
  storage: WorkModeStorage | null = browserStorage(),
): void {
  try {
    storage?.setItem(WORK_MODE_STORAGE_KEY, value ? "true" : "false");
  } catch {
    // Storage is a convenience; the in-tab value still applies.
  }
}

let current: boolean | null = null;
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) {
    listener();
  }
}

/** Another tab changed the flag (or cleared storage): re-read and notify. */
function onStorage(event: StorageEvent): void {
  if (event.key !== null && event.key !== WORK_MODE_STORAGE_KEY) {
    return;
  }
  const next = readWorkMode();
  if (next !== current) {
    current = next;
    emit();
  }
}

/** The current flag, read from storage once and then kept in memory. */
export function getWorkMode(): boolean {
  if (current === null) {
    current = readWorkMode();
  }
  return current;
}

/** Change the flag in this tab, persist it, and notify subscribers. */
export function setWorkMode(value: boolean): void {
  current = value;
  writeWorkMode(value);
  emit();
}

/**
 * Subscribe to changes from this tab and, through the `storage` event, from
 * other tabs. Shaped for `useSyncExternalStore`.
 */
export function subscribeWorkMode(listener: () => void): () => void {
  if (listeners.size === 0 && typeof window !== "undefined") {
    window.addEventListener("storage", onStorage);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && typeof window !== "undefined") {
      window.removeEventListener("storage", onStorage);
    }
  };
}

/** Test seam: forget the cached value so the next read hits storage again. */
export function resetWorkModeCache(): void {
  current = null;
}
