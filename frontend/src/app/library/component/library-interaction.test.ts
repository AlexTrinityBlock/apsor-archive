// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  libraryShortcutFor,
  resolveItemClick,
  shortcutAllowed,
  type ShortcutContext,
  type ShortcutKeyInput,
} from "./library-interaction";

const mouse = {
  detail: 1,
  pointerType: "mouse",
  selecting: false,
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
};

describe("resolveItemClick", () => {
  test("a mouse click selects; modifiers carry through", () => {
    expect(resolveItemClick(mouse)).toEqual({
      kind: "select",
      modifiers: { toggle: false, range: false },
    });
    expect(resolveItemClick({ ...mouse, metaKey: true, shiftKey: true })).toEqual({
      kind: "select",
      modifiers: { toggle: true, range: true },
    });
  });

  test("keyboard or assistive activation opens", () => {
    expect(resolveItemClick({ ...mouse, detail: 0 })).toEqual({ kind: "open" });
    expect(resolveItemClick({ ...mouse, detail: 0, selecting: true })).toEqual({ kind: "open" });
  });

  test("a touch tap opens, or toggles in Select mode", () => {
    expect(resolveItemClick({ ...mouse, pointerType: "touch" })).toEqual({ kind: "open" });
    expect(resolveItemClick({ ...mouse, pointerType: "touch", selecting: true })).toEqual({
      kind: "toggle",
    });
  });

  test("Select mode turns a plain mouse click into a toggle", () => {
    expect(resolveItemClick({ ...mouse, selecting: true })).toEqual({ kind: "toggle" });
    expect(resolveItemClick({ ...mouse, selecting: true, shiftKey: true })).toEqual({
      kind: "select",
      modifiers: { toggle: false, range: true },
    });
  });
});

const key = (overrides: Partial<ShortcutKeyInput>): ShortcutKeyInput => ({
  key: "",
  code: "",
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
  altKey: false,
  ...overrides,
});

describe("libraryShortcutFor", () => {
  test("Ctrl or Cmd with C, X, V, A", () => {
    expect(libraryShortcutFor(key({ key: "c", ctrlKey: true }))).toBe("copy");
    expect(libraryShortcutFor(key({ key: "X", metaKey: true }))).toBe("cut");
    expect(libraryShortcutFor(key({ key: "v", ctrlKey: true }))).toBe("paste");
    expect(libraryShortcutFor(key({ key: "a", metaKey: true }))).toBe("selectAll");
  });

  test("falls back to the physical key under another layout", () => {
    expect(libraryShortcutFor(key({ key: "ㄏ", code: "KeyC", ctrlKey: true }))).toBe("copy");
    expect(libraryShortcutFor(key({ key: "Process", code: "KeyV", metaKey: true }))).toBe(
      "paste",
    );
  });

  test("unmodified letters, extra modifiers, and other keys do nothing", () => {
    expect(libraryShortcutFor(key({ key: "c" }))).toBeNull();
    expect(libraryShortcutFor(key({ key: "c", ctrlKey: true, shiftKey: true }))).toBeNull();
    expect(libraryShortcutFor(key({ key: "v", ctrlKey: true, altKey: true }))).toBeNull();
    expect(libraryShortcutFor(key({ key: "s", ctrlKey: true }))).toBeNull();
  });

  test("a bare Escape clears the selection", () => {
    expect(libraryShortcutFor(key({ key: "Escape" }))).toBe("clearSelection");
    expect(libraryShortcutFor(key({ key: "Escape", shiftKey: true }))).toBeNull();
  });
});

describe("shortcutAllowed", () => {
  const idle: ShortcutContext = {
    editableTarget: false,
    overlayOpen: false,
    insideWorkspace: true,
    textSelected: false,
  };

  test("acts in the workspace when nothing else owns the keys", () => {
    expect(shortcutAllowed("paste", idle)).toBe(true);
  });

  test("never fires while typing, behind a dialog, or outside the workspace", () => {
    for (const shortcut of ["copy", "cut", "paste", "selectAll", "clearSelection"] as const) {
      expect(shortcutAllowed(shortcut, { ...idle, editableTarget: true })).toBe(false);
      expect(shortcutAllowed(shortcut, { ...idle, overlayOpen: true })).toBe(false);
      expect(shortcutAllowed(shortcut, { ...idle, insideWorkspace: false })).toBe(false);
    }
  });

  test("selected page text keeps the native copy and cut", () => {
    expect(shortcutAllowed("copy", { ...idle, textSelected: true })).toBe(false);
    expect(shortcutAllowed("cut", { ...idle, textSelected: true })).toBe(false);
    expect(shortcutAllowed("paste", { ...idle, textSelected: true })).toBe(true);
  });
});
