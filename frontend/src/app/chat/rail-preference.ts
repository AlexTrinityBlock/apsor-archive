/**
 * Remembers whether the desktop conversation rail is collapsed.
 *
 * `/chat` and `/chat/:conversationId` are separate route elements, so sending
 * the first message of a new conversation navigates to a fresh `ChatPage`
 * mount. Component state alone would reset the rail to open at that moment,
 * so the reader's desktop choice lives in per-viewer storage. The phone
 * overlay is transient and always starts closed; it is never persisted.
 * Storage failures fall back to the open default without breaking chat.
 */
export const RAIL_STORAGE_KEY = "apsor-archive.chat.rail.v1";

/** A fresh desktop reader sees the conversation rail. */
export const DEFAULT_RAIL_OPEN = true;

/** Parses a stored rail value; anything unexpected yields the default. */
export function parseStoredRailOpen(raw: string | null): boolean {
  if (raw === "open") {
    return true;
  }
  if (raw === "collapsed") {
    return false;
  }
  return DEFAULT_RAIL_OPEN;
}

/** Serializes the desktop rail state for storage. */
export function serializeRailOpen(open: boolean): string {
  return open ? "open" : "collapsed";
}

/** Reads the desktop rail preference. */
export function readStoredRailOpen(): boolean {
  try {
    if (typeof window === "undefined") {
      return DEFAULT_RAIL_OPEN;
    }
    return parseStoredRailOpen(window.localStorage.getItem(RAIL_STORAGE_KEY));
  } catch {
    return DEFAULT_RAIL_OPEN;
  }
}

/** Saves the desktop rail preference; storage errors are ignored. */
export function storeRailOpen(open: boolean): void {
  try {
    if (typeof window === "undefined") {
      return;
    }
    window.localStorage.setItem(RAIL_STORAGE_KEY, serializeRailOpen(open));
  } catch {
    // Storage can be unavailable; the rail keeps working for this mount.
  }
}
