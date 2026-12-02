// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  EMPTY_SELECTION,
  applySelectionClick,
  fileKey,
  folderKey,
  orderedSelection,
  pruneSelection,
  selectAllKeys,
  selectionModifiers,
  toggleSelectionKey,
  withoutKeys,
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
