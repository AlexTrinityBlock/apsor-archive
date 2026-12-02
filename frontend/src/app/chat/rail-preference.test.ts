// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  DEFAULT_RAIL_OPEN,
  parseStoredRailOpen,
  readStoredRailOpen,
  serializeRailOpen,
  storeRailOpen,
} from "./rail-preference";

class MemoryStorage {
  private readonly values = new Map<string, string>();

  getItem(key: string): string | null {
    return this.values.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.values.set(key, value);
  }
}

function withWindow(storage: unknown, run: () => void): void {
  const host = globalThis as { window?: unknown };
  const previous = host.window;
  host.window = { localStorage: storage };
  try {
    run();
  } finally {
    host.window = previous;
  }
}

describe("conversation rail preference", () => {
  test("a fresh reader starts with the rail open", () => {
    expect(DEFAULT_RAIL_OPEN).toBe(true);
    expect(parseStoredRailOpen(null)).toBe(true);
  });

  test("open and collapsed round-trip through storage", () => {
    expect(parseStoredRailOpen(serializeRailOpen(false))).toBe(false);
    expect(parseStoredRailOpen(serializeRailOpen(true))).toBe(true);
  });

  test("malformed values fall back to the open default", () => {
    expect(parseStoredRailOpen("false")).toBe(true);
    expect(parseStoredRailOpen("")).toBe(true);
  });

  // Regression: sending the first message of a new conversation moves from
  // `/chat` to `/chat/:id`, which remounts the page. The new mount must read
  // the collapse back instead of resetting the rail to open.
  test("a collapsed rail survives the remount after a new conversation", () => {
    withWindow(new MemoryStorage(), () => {
      expect(readStoredRailOpen()).toBe(true);
      storeRailOpen(false);
      expect(readStoredRailOpen()).toBe(false);
      storeRailOpen(true);
      expect(readStoredRailOpen()).toBe(true);
    });
  });

  test("unavailable storage keeps chat usable", () => {
    const throwing = {
      getItem(): string | null {
        throw new Error("denied");
      },
      setItem(): void {
        throw new Error("denied");
      },
    };
    withWindow(throwing, () => {
      expect(() => storeRailOpen(false)).not.toThrow();
      expect(readStoredRailOpen()).toBe(true);
    });
  });
});
