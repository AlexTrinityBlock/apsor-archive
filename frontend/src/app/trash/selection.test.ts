// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  chunk,
  clearSelection,
  clickRow,
  EMPTY_SELECTION,
  moveTo,
  pruneSelection,
  selectAll,
  selectedInOrder,
  selectForContext,
  stepKey,
  toggleRow,
} from "./selection";

const order = ["a", "b", "c", "d", "e"];
const keysOf = (selection: { keys: ReadonlySet<string> }) => [...selection.keys].sort();
const plain = { ctrl: false, shift: false };

describe("click selection", () => {
  test("a plain click selects one row and replaces the rest", () => {
    const first = clickRow(EMPTY_SELECTION, order, "b");
    expect(keysOf(first)).toEqual(["b"]);
    const second = clickRow(first, order, "d");
    expect(keysOf(second)).toEqual(["d"]);
    expect(second.anchor).toBe("d");
  });

  test("Ctrl or Cmd toggles a row and moves the anchor", () => {
    let selection = clickRow(EMPTY_SELECTION, order, "a");
    selection = clickRow(selection, order, "c", { ctrl: true, shift: false });
    expect(keysOf(selection)).toEqual(["a", "c"]);
    expect(selection.anchor).toBe("c");
    selection = clickRow(selection, order, "a", { ctrl: true, shift: false });
    expect(keysOf(selection)).toEqual(["c"]);
  });

  test("Shift selects the range from the anchor, either direction", () => {
    const start = clickRow(EMPTY_SELECTION, order, "b");
    const down = clickRow(start, order, "d", { ctrl: false, shift: true });
    expect(keysOf(down)).toEqual(["b", "c", "d"]);
    expect(down.anchor).toBe("b");
    const up = clickRow(down, order, "a", { ctrl: false, shift: true });
    expect(keysOf(up)).toEqual(["a", "b"]);
  });

  test("Shift without an anchor selects just that row", () => {
    expect(keysOf(clickRow(EMPTY_SELECTION, order, "c", { ctrl: false, shift: true }))).toEqual([
      "c",
    ]);
  });

  test("Ctrl+Shift adds a range to what is already selected", () => {
    let selection = clickRow(EMPTY_SELECTION, order, "a");
    selection = clickRow(selection, order, "c", { ctrl: true, shift: false });
    selection = clickRow(selection, order, "e", { ctrl: true, shift: true });
    expect(keysOf(selection)).toEqual(["a", "c", "d", "e"]);
  });

  test("the checkbox toggles without touching other rows", () => {
    let selection = toggleRow(EMPTY_SELECTION, "a");
    selection = toggleRow(selection, "b");
    expect(keysOf(selection)).toEqual(["a", "b"]);
    expect(keysOf(toggleRow(selection, "a"))).toEqual(["b"]);
  });
});

describe("select all, clear, and prune", () => {
  test("Ctrl+A selects every loaded row; Escape clears but keeps the tab stop", () => {
    const all = selectAll(order, "c");
    expect(keysOf(all)).toEqual(order);
    expect(all.focus).toBe("c");
    const cleared = clearSelection(all);
    expect(cleared.keys.size).toBe(0);
    expect(cleared.focus).toBe("c");
  });

  test("rows that are gone leave the selection", () => {
    const selection = selectAll(order);
    const pruned = pruneSelection(selection, ["a", "c"]);
    expect(keysOf(pruned)).toEqual(["a", "c"]);
    expect(pruneSelection(pruned, ["a", "c", "z"])).toBe(pruned);
  });

  test("lists the selection in display order", () => {
    const selection = toggleRow(toggleRow(EMPTY_SELECTION, "d"), "b");
    expect(selectedInOrder(selection, order)).toEqual(["b", "d"]);
  });
});

describe("arrow keys", () => {
  test("a plain move selects that row alone", () => {
    const selection = clickRow(EMPTY_SELECTION, order, "b");
    const moved = moveTo(selection, order, "c", plain);
    expect(keysOf(moved)).toEqual(["c"]);
    expect(moved.focus).toBe("c");
  });

  test("Shift extends from the anchor and shrinks when going back", () => {
    let selection = clickRow(EMPTY_SELECTION, order, "b");
    selection = moveTo(selection, order, "c", { ctrl: false, shift: true });
    selection = moveTo(selection, order, "d", { ctrl: false, shift: true });
    expect(keysOf(selection)).toEqual(["b", "c", "d"]);
    selection = moveTo(selection, order, "c", { ctrl: false, shift: true });
    expect(keysOf(selection)).toEqual(["b", "c"]);
  });

  test("Ctrl moves the focus only", () => {
    const selection = clickRow(EMPTY_SELECTION, order, "b");
    const moved = moveTo(selection, order, "d", { ctrl: true, shift: false });
    expect(keysOf(moved)).toEqual(["b"]);
    expect(moved.focus).toBe("d");
  });

  test("steps clamp at both ends and start from the first row", () => {
    expect(stepKey(order, "b", 1)).toBe("c");
    expect(stepKey(order, "a", -1)).toBe("a");
    expect(stepKey(order, "e", 10)).toBe("e");
    expect(stepKey(order, null, 1)).toBe("a");
    expect(stepKey([], "a", 1)).toBeNull();
  });
});

describe("context menu target", () => {
  test("a selected row keeps the whole selection; another row replaces it", () => {
    const selection = selectAll(order);
    expect(keysOf(selectForContext(selection, "c"))).toEqual(order);
    const one = selectForContext(clickRow(EMPTY_SELECTION, order, "a"), "d");
    expect(keysOf(one)).toEqual(["d"]);
  });
});

describe("batches", () => {
  test("splits into chunks of the given size", () => {
    const ids = Array.from({ length: 450 }, (_, index) => index);
    expect(chunk(ids, 200).map((part) => part.length)).toEqual([200, 200, 50]);
    expect(chunk([], 200)).toEqual([]);
  });
});
