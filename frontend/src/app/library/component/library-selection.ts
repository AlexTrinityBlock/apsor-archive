/**
 * The Library's desktop-style selection model, kept framework-free so the
 * click, Ctrl/Cmd-toggle, and Shift-range rules are unit-testable.
 *
 * Items are addressed by a stable key: `f:<file id>` for a file and
 * `d:<archive path>` for a folder. The `order` passed to each rule is the
 * visible order on screen (folders first, then files), so a Shift range
 * follows what the reader sees.
 */
export type SelectionKey = `f:${number}` | `d:${string}`;

export function fileKey(fileId: number): SelectionKey {
  return `f:${fileId}`;
}

export function folderKey(path: string): SelectionKey {
  return `d:${path}`;
}

export interface SelectionState {
  readonly keys: ReadonlySet<SelectionKey>;
  /** The item a Shift range extends from; the last plain or toggled click. */
  readonly anchor: SelectionKey | null;
}

export const EMPTY_SELECTION: SelectionState = {
  keys: new Set<SelectionKey>(),
  anchor: null,
};

export interface SelectionModifiers {
  /** Ctrl (Windows/Linux) or Cmd (macOS): add or remove one item. */
  readonly toggle: boolean;
  /** Shift: select the range from the anchor to this item. */
  readonly range: boolean;
}

export function selectionModifiers(event: {
  readonly ctrlKey: boolean;
  readonly metaKey: boolean;
  readonly shiftKey: boolean;
}): SelectionModifiers {
  return { toggle: event.ctrlKey || event.metaKey, range: event.shiftKey };
}

/** Apply one click on `key` to the selection. */
export function applySelectionClick(
  state: SelectionState,
  order: readonly SelectionKey[],
  key: SelectionKey,
  modifiers: SelectionModifiers,
): SelectionState {
  if (modifiers.range && state.anchor !== null) {
    const from = order.indexOf(state.anchor);
    const to = order.indexOf(key);
    if (from >= 0 && to >= 0) {
      const [start, end] = from <= to ? [from, to] : [to, from];
      const keys = new Set<SelectionKey>(modifiers.toggle ? state.keys : []);
      for (const rangeKey of order.slice(start, end + 1)) {
        keys.add(rangeKey);
      }
      // The anchor stays put so a second Shift-click re-shapes the range.
      return { keys, anchor: state.anchor };
    }
  }
  if (modifiers.toggle) {
    return toggleSelectionKey(state, key);
  }
  return { keys: new Set<SelectionKey>([key]), anchor: key };
}

/** Add or remove one item and make it the anchor (checkbox, Ctrl/Cmd-click, Space). */
export function toggleSelectionKey(
  state: SelectionState,
  key: SelectionKey,
): SelectionState {
  const keys = new Set(state.keys);
  if (keys.has(key)) {
    keys.delete(key);
  } else {
    keys.add(key);
  }
  return { keys, anchor: key };
}

export function selectAllKeys(order: readonly SelectionKey[]): SelectionState {
  return { keys: new Set(order), anchor: order[0] ?? null };
}

/** Drop selected keys that are no longer on screen (moved, deleted, filtered). */
export function pruneSelection(
  state: SelectionState,
  order: readonly SelectionKey[],
): SelectionState {
  const visible = new Set(order);
  let changed = false;
  const keys = new Set<SelectionKey>();
  for (const key of state.keys) {
    if (visible.has(key)) {
      keys.add(key);
    } else {
      changed = true;
    }
  }
  const anchor = state.anchor !== null && visible.has(state.anchor) ? state.anchor : null;
  if (!changed && anchor === state.anchor) {
    return state;
  }
  return { keys, anchor };
}

/** Remove specific keys, for example after their items were moved away. */
export function withoutKeys(
  state: SelectionState,
  removed: Iterable<SelectionKey>,
): SelectionState {
  const drop = new Set(removed);
  if (![...state.keys].some((key) => drop.has(key))) {
    return state;
  }
  const keys = new Set([...state.keys].filter((key) => !drop.has(key)));
  const anchor = state.anchor !== null && drop.has(state.anchor) ? null : state.anchor;
  return { keys, anchor };
}

/** Keys of the selected items, in the on-screen order. */
export function orderedSelection(
  keys: ReadonlySet<SelectionKey>,
  order: readonly SelectionKey[],
): SelectionKey[] {
  return order.filter((key) => keys.has(key));
}
