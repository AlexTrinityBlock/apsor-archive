// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  EMPTY_SELECTION,
  applyFocusMove,
  applySelectionClick,
  bandRect,
  fileKey,
  folderKey,
  keysInBand,
  marqueeSelection,
  nextFocusKey,
  passedMarqueeThreshold,
  sameSelection,
  orderedSelection,
  pruneSelection,
  selectAllKeys,
  selectionModifiers,
  toggleSelectionKey,
  withoutKeys,
  type KeyedRect,
  type SelectionKey,
} from "./library-selection";

const order: SelectionKey[] = [
  folderKey("/a"),
  folderKey("/b"),
  fileKey(1),
  fileKey(2),
  fileKey(3),
];
const plain = { toggle: false, range: false };
const toggle = { toggle: true, range: false };
const range = { toggle: false, range: true };

function keys(state: { readonly keys: ReadonlySet<SelectionKey> }): SelectionKey[] {
  return orderedSelection(state.keys, order);
}

describe("applySelectionClick", () => {
  test("a plain click selects only that item and anchors it", () => {
    const first = applySelectionClick(EMPTY_SELECTION, order, fileKey(1), plain);
    const second = applySelectionClick(first, order, folderKey("/b"), plain);
    expect(keys(second)).toEqual([folderKey("/b")]);
    expect(second.anchor).toBe(folderKey("/b"));
  });

  test("Ctrl/Cmd toggles one item in and out", () => {
    let state = applySelectionClick(EMPTY_SELECTION, order, fileKey(1), plain);
    state = applySelectionClick(state, order, fileKey(3), toggle);
    expect(keys(state)).toEqual([fileKey(1), fileKey(3)]);
    state = applySelectionClick(state, order, fileKey(1), toggle);
    expect(keys(state)).toEqual([fileKey(3)]);
    expect(state.anchor).toBe(fileKey(1));
  });

  test("Shift selects the range from the anchor in either direction", () => {
    let state = applySelectionClick(EMPTY_SELECTION, order, fileKey(2), plain);
    state = applySelectionClick(state, order, folderKey("/a"), range);
    expect(keys(state)).toEqual([folderKey("/a"), folderKey("/b"), fileKey(1), fileKey(2)]);
    // A second Shift-click re-shapes the range around the same anchor.
    state = applySelectionClick(state, order, fileKey(3), range);
    expect(keys(state)).toEqual([fileKey(2), fileKey(3)]);
    expect(state.anchor).toBe(fileKey(2));
  });

  test("Ctrl+Shift adds the range to the existing selection", () => {
    let state = applySelectionClick(EMPTY_SELECTION, order, folderKey("/a"), plain);
    state = applySelectionClick(state, order, fileKey(2), toggle);
    state = applySelectionClick(state, order, fileKey(3), { toggle: true, range: true });
    expect(keys(state)).toEqual([folderKey("/a"), fileKey(2), fileKey(3)]);
  });

  test("Shift without a visible anchor behaves like a plain click", () => {
    const stale = { keys: new Set<SelectionKey>([fileKey(9)]), anchor: fileKey(9) };
    const state = applySelectionClick(stale, order, fileKey(2), range);
    expect(keys(state)).toEqual([fileKey(2)]);
    expect(state.anchor).toBe(fileKey(2));
  });
});

describe("selection helpers", () => {
  test("selectionModifiers maps Ctrl or Cmd to toggle and Shift to range", () => {
    expect(selectionModifiers({ ctrlKey: true, metaKey: false, shiftKey: false })).toEqual(toggle);
    expect(selectionModifiers({ ctrlKey: false, metaKey: true, shiftKey: true })).toEqual({
      toggle: true,
      range: true,
    });
  });

  test("toggleSelectionKey flips one key", () => {
    const on = toggleSelectionKey(EMPTY_SELECTION, fileKey(1));
    expect(keys(on)).toEqual([fileKey(1)]);
    expect(keys(toggleSelectionKey(on, fileKey(1)))).toEqual([]);
  });

  test("selectAllKeys selects the whole visible order", () => {
    expect(keys(selectAllKeys(order))).toEqual(order);
    expect(selectAllKeys([]).anchor).toBeNull();
  });

  test("pruneSelection drops items that left the listing and keeps identity otherwise", () => {
    const state = { keys: new Set<SelectionKey>([fileKey(1), fileKey(9)]), anchor: fileKey(9) };
    const pruned = pruneSelection(state, order);
    expect(keys(pruned)).toEqual([fileKey(1)]);
    expect(pruned.anchor).toBeNull();
    expect(pruneSelection(pruned, order)).toBe(pruned);
  });

  test("withoutKeys removes moved items", () => {
    const state = selectAllKeys(order);
    const next = withoutKeys(state, [folderKey("/a"), fileKey(2)]);
    expect(keys(next)).toEqual([folderKey("/b"), fileKey(1), fileKey(3)]);
    expect(next.anchor).toBeNull();
    expect(withoutKeys(next, [fileKey(42)])).toBe(next);
  });
});

// A 3-column card grid: folders /a, /b on row 0; files 1, 2, 3 wrap to rows 0-1.
function cell(key: SelectionKey, column: number, row: number): KeyedRect {
  const left = column * 110;
  const top = row * 90;
  return { key, rect: { left, top, right: left + 100, bottom: top + 80 } };
}
const grid: KeyedRect[] = [
  cell(folderKey("/a"), 0, 0),
  cell(folderKey("/b"), 1, 0),
  cell(fileKey(1), 2, 0),
  cell(fileKey(2), 0, 1),
  cell(fileKey(3), 1, 1),
];

describe("marquee selection", () => {
  test("a click-sized wobble is not a drag", () => {
    expect(passedMarqueeThreshold({ x: 10, y: 10 }, { x: 12, y: 12 })).toBe(false);
    expect(passedMarqueeThreshold({ x: 10, y: 10 }, { x: 14, y: 10 })).toBe(true);
  });

  test("the band is normalised in any drag direction", () => {
    expect(bandRect({ x: 50, y: 60 }, { x: 10, y: 5 })).toEqual({
      left: 10,
      top: 5,
      right: 50,
      bottom: 60,
    });
  });

  test("any overlap counts and touching edges do not", () => {
    const band = bandRect({ x: 95, y: 70 }, { x: 115, y: 95 });
    expect(keysInBand(grid, band)).toEqual([
      folderKey("/a"),
      folderKey("/b"),
      fileKey(2),
      fileKey(3),
    ]);
    expect(keysInBand(grid, bandRect({ x: 100, y: 0 }, { x: 110, y: 80 }))).toEqual([]);
  });

  test("a plain marquee replaces and always derives from the snapshot", () => {
    const base = applySelectionClick(EMPTY_SELECTION, order, fileKey(3), plain);
    const wide = marqueeSelection(base, [folderKey("/a"), folderKey("/b")], false);
    expect(keys(wide)).toEqual([folderKey("/a"), folderKey("/b")]);
    expect(wide.anchor).toBe(folderKey("/a"));
    // Shrinking the band drops what it left, never accumulating.
    const narrow = marqueeSelection(base, [folderKey("/a")], false);
    expect(keys(narrow)).toEqual([folderKey("/a")]);
    expect(keys(marqueeSelection(base, [], false))).toEqual([]);
  });

  test("an additive marquee keeps the snapshot", () => {
    const base = applySelectionClick(EMPTY_SELECTION, order, fileKey(3), plain);
    const added = marqueeSelection(base, [folderKey("/a")], true);
    expect(keys(added)).toEqual([folderKey("/a"), fileKey(3)]);
    expect(marqueeSelection(base, [], true).anchor).toBe(fileKey(3));
  });

  test("sameSelection compares keys and anchor", () => {
    const a = marqueeSelection(EMPTY_SELECTION, [fileKey(1), fileKey(2)], false);
    const b = marqueeSelection(EMPTY_SELECTION, [fileKey(1), fileKey(2)], false);
    expect(sameSelection(a, b)).toBe(true);
    expect(sameSelection(a, marqueeSelection(EMPTY_SELECTION, [fileKey(2)], false))).toBe(false);
  });
});

describe("keyboard focus moves", () => {
  test("left and right follow the on-screen order and stop at the ends", () => {
    expect(nextFocusKey(order, grid, fileKey(1), "right")).toBe(fileKey(2));
    expect(nextFocusKey(order, grid, fileKey(3), "right")).toBe(fileKey(3));
    expect(nextFocusKey(order, grid, folderKey("/a"), "left")).toBe(folderKey("/a"));
  });

  test("up and down pick the nearest column in the next row", () => {
    expect(nextFocusKey(order, grid, folderKey("/b"), "down")).toBe(fileKey(3));
    expect(nextFocusKey(order, grid, fileKey(1), "down")).toBe(fileKey(3));
    expect(nextFocusKey(order, grid, fileKey(2), "up")).toBe(folderKey("/a"));
    expect(nextFocusKey(order, grid, fileKey(2), "down")).toBe(fileKey(2));
  });

  test("with nothing focused the first or last item takes focus", () => {
    expect(nextFocusKey(order, grid, null, "down")).toBe(folderKey("/a"));
    expect(nextFocusKey(order, grid, null, "up")).toBe(fileKey(3));
    expect(nextFocusKey(order, grid, fileKey(2), "home")).toBe(folderKey("/a"));
    expect(nextFocusKey(order, grid, folderKey("/a"), "end")).toBe(fileKey(3));
    expect(nextFocusKey([], [], null, "down")).toBeNull();
  });

  test("a plain move selects one, Shift extends from the anchor, Ctrl only moves", () => {
    const start = applySelectionClick(EMPTY_SELECTION, order, folderKey("/b"), plain);
    const moved = applyFocusMove(start, order, fileKey(1), plain);
    expect(keys(moved)).toEqual([fileKey(1)]);
    expect(moved.anchor).toBe(fileKey(1));

    const grown = applyFocusMove(start, order, fileKey(2), range);
    expect(keys(grown)).toEqual([folderKey("/b"), fileKey(1), fileKey(2)]);
    expect(grown.anchor).toBe(folderKey("/b"));
    const shrunk = applyFocusMove(grown, order, fileKey(1), range);
    expect(keys(shrunk)).toEqual([folderKey("/b"), fileKey(1)]);

    expect(applyFocusMove(start, order, fileKey(3), toggle)).toBe(start);
  });

  test("Shift with no anchor starts the range at the target", () => {
    const state = applyFocusMove(EMPTY_SELECTION, order, fileKey(2), range);
    expect(keys(state)).toEqual([fileKey(2)]);
    expect(state.anchor).toBe(fileKey(2));
  });
});
