// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { afterEach, describe, expect, test } from "bun:test";

import {
  WORK_MODE_STORAGE_KEY,
  getWorkMode,
  readWorkMode,
  resetWorkModeCache,
  setWorkMode,
  subscribeWorkMode,
  writeWorkMode,
  type WorkModeStorage,
} from "./work-mode";

type Globals = Record<string, unknown>;
const globals = globalThis as unknown as Globals;
const savedWindow = globals.window;

afterEach(() => {
  resetWorkModeCache();
  if (savedWindow === undefined) {
    delete globals.window;
  } else {
    globals.window = savedWindow;
  }
});

function memoryStorage(initial: Record<string, string> = {}): WorkModeStorage & {
  readonly data: Record<string, string>;
} {
  const data = { ...initial };
  return {
    data,
    getItem: (key: string) => (key in data ? data[key] : null),
    setItem: (key: string, value: string) => {
      data[key] = value;
    },
  };
}

const throwingStorage: WorkModeStorage = {
  getItem: () => {
    throw new Error("blocked");
  },
  setItem: () => {
    throw new Error("quota");
  },
};

/** A minimal `window` with an event target and the given storage. */
function installWindow(storage: WorkModeStorage | "throws"): EventTarget {
  const target = new EventTarget();
  Object.defineProperty(target, "localStorage", {
    get: () => {
      if (storage === "throws") {
        throw new Error("SecurityError");
      }
      return storage;
    },
  });
  globals.window = target;
  return target;
}

describe("work mode preference", () => {
  test("defaults to off", () => {
    expect(readWorkMode(memoryStorage())).toBe(false);
    expect(readWorkMode(null)).toBe(false);
  });

  test("round-trips through storage", () => {
    const storage = memoryStorage();
    writeWorkMode(true, storage);
    expect(storage.data[WORK_MODE_STORAGE_KEY]).toBe("true");
    expect(readWorkMode(storage)).toBe(true);
    writeWorkMode(false, storage);
    expect(readWorkMode(storage)).toBe(false);
  });

  test("treats malformed values as off", () => {
    expect(readWorkMode(memoryStorage({ [WORK_MODE_STORAGE_KEY]: "yes" }))).toBe(false);
    expect(readWorkMode(memoryStorage({ [WORK_MODE_STORAGE_KEY]: "1" }))).toBe(false);
  });

  test("falls back to off when storage throws, and never throws itself", () => {
    expect(readWorkMode(throwingStorage)).toBe(false);
    expect(() => writeWorkMode(true, throwingStorage)).not.toThrow();
  });

  test("works without a window (no storage at all)", () => {
    delete globals.window;
    expect(getWorkMode()).toBe(false);
    expect(() => setWorkMode(true)).not.toThrow();
    expect(getWorkMode()).toBe(true);
  });

  test("keeps the in-tab value when the storage accessor throws", () => {
    installWindow("throws");
    expect(getWorkMode()).toBe(false);
    setWorkMode(true);
    expect(getWorkMode()).toBe(true);
  });

  test("reads the stored value and notifies subscribers on change", () => {
    const storage = memoryStorage({ [WORK_MODE_STORAGE_KEY]: "true" });
    installWindow(storage);
    expect(getWorkMode()).toBe(true);
    let calls = 0;
    const unsubscribe = subscribeWorkMode(() => {
      calls += 1;
    });
    setWorkMode(false);
    expect(calls).toBe(1);
    expect(storage.data[WORK_MODE_STORAGE_KEY]).toBe("false");
    unsubscribe();
    setWorkMode(true);
    expect(calls).toBe(1);
  });

  test("follows other tabs through the storage event", () => {
    const storage = memoryStorage();
    const target = installWindow(storage);
    expect(getWorkMode()).toBe(false);
    let calls = 0;
    const unsubscribe = subscribeWorkMode(() => {
      calls += 1;
    });
    storage.data[WORK_MODE_STORAGE_KEY] = "true";
    const unrelated = new Event("storage") as Event & { key: string | null };
    unrelated.key = "something-else";
    target.dispatchEvent(unrelated);
    expect(calls).toBe(0);
    const relevant = new Event("storage") as Event & { key: string | null };
    relevant.key = WORK_MODE_STORAGE_KEY;
    target.dispatchEvent(relevant);
    expect(calls).toBe(1);
    expect(getWorkMode()).toBe(true);
    unsubscribe();
  });
});
