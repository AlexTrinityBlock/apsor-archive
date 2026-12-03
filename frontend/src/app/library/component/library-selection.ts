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

/** A rectangle in viewport (client) coordinates. */
export interface SelectionRect {
  readonly left: number;
  readonly top: number;
  readonly right: number;
  readonly bottom: number;
}

export interface KeyedRect {
  readonly key: SelectionKey;
  readonly rect: SelectionRect;
}

/** A drag shorter than this many pixels is a click, not a marquee. */
export const MARQUEE_THRESHOLD_PX = 4;

/** Whether the pointer moved far enough from `start` to begin a marquee. */
export function passedMarqueeThreshold(
  start: { readonly x: number; readonly y: number },
  point: { readonly x: number; readonly y: number },
): boolean {
  return Math.hypot(point.x - start.x, point.y - start.y) >= MARQUEE_THRESHOLD_PX;
}

/** The band between two corners, in either drag direction. */
export function bandRect(
  start: { readonly x: number; readonly y: number },
  end: { readonly x: number; readonly y: number },
): SelectionRect {
  return {
    left: Math.min(start.x, end.x),
    top: Math.min(start.y, end.y),
    right: Math.max(start.x, end.x),
    bottom: Math.max(start.y, end.y),
  };
}

/** Keys whose rectangle touches the band at all (any overlap counts). */
export function keysInBand(
  items: readonly KeyedRect[],
  band: SelectionRect,
): SelectionKey[] {
  return items
    .filter(
      ({ rect }) =>
        rect.left < band.right &&
        rect.right > band.left &&
        rect.top < band.bottom &&
        rect.bottom > band.top,
    )
    .map(({ key }) => key);
}

/**
 * The selection while a marquee covers `hits`. It is always derived from the
 * `base` snapshot taken when the drag began, so an item the band leaves again
 * is deselected. An additive marquee (Shift or Ctrl/Cmd held) adds to `base`;
 * a plain one replaces it.
 */
export function marqueeSelection(
  base: SelectionState,
  hits: readonly SelectionKey[],
  additive: boolean,
): SelectionState {
  const keys = new Set<SelectionKey>(additive ? base.keys : []);
  for (const key of hits) {
    keys.add(key);
  }
  if (hits.length > 0) {
    return { keys, anchor: hits[0] };
  }
  return { keys, anchor: additive ? base.anchor : null };
}

/** Whether two selections hold the same keys and anchor. */
export function sameSelection(a: SelectionState, b: SelectionState): boolean {
  if (a.anchor !== b.anchor || a.keys.size !== b.keys.size) {
    return false;
  }
  for (const key of a.keys) {
    if (!b.keys.has(key)) {
      return false;
    }
  }
  return true;
}

export type FocusDirection = "left" | "right" | "up" | "down" | "home" | "end";

/**
 * The item the keyboard focus moves to from `current` in `direction`.
 *
 * Left/Right step through the on-screen order. Up/Down move to the nearest
 * row above or below by layout, picking the item whose horizontal centre is
 * closest, so a card grid and a list both behave as they look. With no item
 * focused the first item (or the last, for Up/End) takes the focus.
 */
export function nextFocusKey(
  order: readonly SelectionKey[],
  rects: readonly KeyedRect[],
  current: SelectionKey | null,
  direction: FocusDirection,
): SelectionKey | null {
  if (order.length === 0) {
    return null;
  }
  const index = current === null ? -1 : order.indexOf(current);
  if (direction === "home") {
    return order[0];
  }
  if (direction === "end" || (index < 0 && direction === "up")) {
    return order[order.length - 1];
  }
  if (index < 0) {
    return order[0];
  }
  if (direction === "left") {
    return order[Math.max(0, index - 1)];
  }
  if (direction === "right") {
    return order[Math.min(order.length - 1, index + 1)];
  }
  const from = rects.find((item) => item.key === current)?.rect;
  if (from === undefined) {
    const step = direction === "down" ? 1 : -1;
    return order[Math.min(order.length - 1, Math.max(0, index + step))];
  }
  const centerY = (from.top + from.bottom) / 2;
  const centerX = (from.left + from.right) / 2;
  const candidates = rects.filter(({ key, rect }) => {
    if (key === current) {
      return false;
    }
    const middle = (rect.top + rect.bottom) / 2;
    return direction === "down" ? middle > centerY + 1 : middle < centerY - 1;
  });
  if (candidates.length === 0) {
    return current;
  }
  const rowDistance = (rect: SelectionRect) =>
    Math.abs((rect.top + rect.bottom) / 2 - centerY);
  const nearestRow = Math.min(...candidates.map(({ rect }) => rowDistance(rect)));
  const row = candidates.filter(({ rect }) => rowDistance(rect) - nearestRow < 1);
  let best = row[0];
  for (const item of row) {
    const distance = Math.abs((item.rect.left + item.rect.right) / 2 - centerX);
    const bestDistance = Math.abs((best.rect.left + best.rect.right) / 2 - centerX);
    if (distance < bestDistance) {
      best = item;
    }
  }
  return best.key;
}

/**
 * Apply a keyboard focus move to `target`, like a file manager: a plain arrow
 * selects only the target and makes it the anchor; Shift selects the range
 * from the anchor (which stays put); Ctrl/Cmd moves the focus alone.
 */
export function applyFocusMove(
  state: SelectionState,
  order: readonly SelectionKey[],
  target: SelectionKey,
  modifiers: SelectionModifiers,
): SelectionState {
  if (modifiers.range) {
    const anchored = state.anchor !== null && order.includes(state.anchor);
    return applySelectionClick(anchored ? state : { ...state, anchor: target }, order, target, {
      toggle: modifiers.toggle,
      range: true,
    });
  }
  if (modifiers.toggle) {
    return state;
  }
  return { keys: new Set<SelectionKey>([target]), anchor: target };
}
