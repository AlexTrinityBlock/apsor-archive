// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  anchorMenuPosition,
  clampMenuPosition,
  isContextMenuKey,
  nextMenuIndex,
  openContextMenu,
  VIEWPORT_MARGIN,
} from "./context-menu";

describe("clampMenuPosition", () => {
  test("opens at the pointer when it fits", () => {
    expect(clampMenuPosition(100, 120, 200, 150, 1024, 768)).toEqual({ left: 100, top: 120 });
  });

  test("flips left and up near the bottom-right corner", () => {
    expect(clampMenuPosition(1000, 700, 200, 150, 1024, 768)).toEqual({
      left: 800,
      top: 550,
    });
  });

  test("stays inside the margin on a narrow phone viewport", () => {
    const placed = clampMenuPosition(150, 20, 240, 300, 320, 280);
    expect(placed.left).toBeGreaterThanOrEqual(VIEWPORT_MARGIN);
    expect(placed.left + 240).toBeLessThanOrEqual(320 - VIEWPORT_MARGIN);
    expect(placed.top).toBe(VIEWPORT_MARGIN);
  });
});

describe("anchorMenuPosition", () => {
  test("opens below the trigger, left-aligned, when it fits", () => {
    const rect = { left: 100, top: 40, bottom: 68 };
    expect(anchorMenuPosition(rect, 200, 150, 1024, 768)).toEqual({ left: 100, top: 72 });
  });

  test("flips above a trigger at the bottom of the viewport", () => {
    const rect = { left: 300, top: 700, bottom: 728 };
    expect(anchorMenuPosition(rect, 200, 150, 1024, 768)).toEqual({ left: 300, top: 546 });
  });

  test("clamps horizontally and to the top margin on a small viewport", () => {
    const rect = { left: 250, top: 200, bottom: 228 };
    const placed = anchorMenuPosition(rect, 240, 300, 320, 280);
    expect(placed.left).toBe(320 - VIEWPORT_MARGIN - 240);
    expect(placed.top).toBe(VIEWPORT_MARGIN);
  });
});

describe("nextMenuIndex", () => {
  test("ArrowDown starts at the first item and wraps", () => {
    expect(nextMenuIndex("ArrowDown", -1, 3)).toBe(0);
    expect(nextMenuIndex("ArrowDown", 0, 3)).toBe(1);
    expect(nextMenuIndex("ArrowDown", 2, 3)).toBe(0);
  });

  test("ArrowUp wraps to the last item", () => {
    expect(nextMenuIndex("ArrowUp", -1, 3)).toBe(2);
    expect(nextMenuIndex("ArrowUp", 0, 3)).toBe(2);
    expect(nextMenuIndex("ArrowUp", 2, 3)).toBe(1);
  });

  test("Home and End jump to the ends; an empty menu has no focus", () => {
    expect(nextMenuIndex("Home", 2, 4)).toBe(0);
    expect(nextMenuIndex("End", 0, 4)).toBe(3);
    expect(nextMenuIndex("ArrowDown", -1, 0)).toBe(-1);
  });
});

describe("opening from events", () => {
  test("a contextmenu event blocks the native menu and stops propagation", () => {
    const calls: string[] = [];
    const target = { id: "card" };
    const opened = openContextMenu(
      {
        clientX: 40,
        clientY: 60,
        currentTarget: null,
        preventDefault: () => calls.push("preventDefault"),
        stopPropagation: () => calls.push("stopPropagation"),
      },
      target,
    );
    expect(calls).toEqual(["preventDefault", "stopPropagation"]);
    expect(opened).toEqual({ x: 40, y: 60, target, returnFocus: null });
  });

  test("Shift+F10 and the ContextMenu key open the menu", () => {
    expect(isContextMenuKey({ key: "ContextMenu", shiftKey: false })).toBe(true);
    expect(isContextMenuKey({ key: "F10", shiftKey: true })).toBe(true);
    expect(isContextMenuKey({ key: "F10", shiftKey: false })).toBe(false);
    expect(isContextMenuKey({ key: "Enter", shiftKey: true })).toBe(false);
  });
});
