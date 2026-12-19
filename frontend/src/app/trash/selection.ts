/**
 * Pure Windows-style row selection for the paper basket table. Keys name the
 * selectable rows in display order; nothing here touches the DOM or React.
 */

export interface Selection {
  readonly keys: ReadonlySet<string>;
  /** The row a Shift range starts from. */
  readonly anchor: string | null;
  /** The row that holds the roving tab stop. */
  readonly focus: string | null;
}

export interface Modifiers {
  /** Ctrl, or Cmd on a Mac. */
  readonly ctrl: boolean;
  readonly shift: boolean;
}

export const NO_MODIFIERS: Modifiers = { ctrl: false, shift: false };

export const EMPTY_SELECTION: Selection = { keys: new Set(), anchor: null, focus: null };

/** The keys between two rows in display order, both ends included. */
export function rangeKeys(order: readonly string[], from: string, to: string): string[] {
  const start = order.indexOf(from);
  const end = order.indexOf(to);
  if (start < 0 || end < 0) {
    return [to];
  }
  return order.slice(Math.min(start, end), Math.max(start, end) + 1);
}

function only(key: string): Selection {
  return { keys: new Set([key]), anchor: key, focus: key };
}

/**
 * A click: plain selects one row, Ctrl/Cmd toggles it, Shift selects from the
 * anchor to it (replacing the selection), and Ctrl+Shift adds that range.
 */
export function clickRow(
  selection: Selection,
  order: readonly string[],
  key: string,
  modifiers: Modifiers = NO_MODIFIERS,
): Selection {
  if (modifiers.shift) {
    const anchor = selection.anchor !== null && order.includes(selection.anchor) ? selection.anchor : key;
    const range = rangeKeys(order, anchor, key);
    const keys = modifiers.ctrl ? new Set([...selection.keys, ...range]) : new Set(range);
    return { keys, anchor, focus: key };
  }
  if (modifiers.ctrl) {
    return toggleRow(selection, key);
  }
  return only(key);
}

/** The checkbox, Space, and Ctrl+click: flip one row and make it the anchor. */
export function toggleRow(selection: Selection, key: string): Selection {
  const keys = new Set(selection.keys);
  if (!keys.delete(key)) {
    keys.add(key);
  }
  return { keys, anchor: key, focus: key };
}

export function selectAll(order: readonly string[], focus: string | null = null): Selection {
  return {
    keys: new Set(order),
    anchor: order[0] ?? null,
    focus: focus ?? order[0] ?? null,
  };
}

/** Escape: nothing selected, the tab stop stays where it was. */
export function clearSelection(selection: Selection): Selection {
  return { keys: new Set(), anchor: null, focus: selection.focus };
}

/**
 * Arrow-key movement to `target`: a plain move selects that row alone, Shift
 * extends from the anchor, and Ctrl/Cmd moves the focus without selecting.
 */
export function moveTo(
  selection: Selection,
  order: readonly string[],
  target: string,
  modifiers: Modifiers = NO_MODIFIERS,
): Selection {
  if (modifiers.ctrl && !modifiers.shift) {
    return { ...selection, focus: target };
  }
  return clickRow(selection, order, target, { ctrl: false, shift: modifiers.shift });
}

/** The row that is `delta` away from `from` (clamped), or the first row. */
export function stepKey(
  order: readonly string[],
  from: string | null,
  delta: number,
): string | null {
  if (order.length === 0) {
    return null;
  }
  const index = from === null ? -1 : order.indexOf(from);
  if (index < 0) {
    return delta >= 0 ? order[0] : order[order.length - 1];
  }
  return order[Math.max(0, Math.min(order.length - 1, index + delta))];
}

/**
 * Before a context menu opens on a row: a selected row keeps the whole
 * selection, any other row replaces it, as in Windows.
 */
export function selectForContext(selection: Selection, key: string): Selection {
  if (selection.keys.has(key)) {
    return { ...selection, focus: key };
  }
  return only(key);
}

/** Drop rows that are no longer listed (restored, erased, or filtered out). */
export function pruneSelection(selection: Selection, order: readonly string[]): Selection {
  const present = new Set(order);
  let changed = false;
  const keys = new Set<string>();
  for (const key of selection.keys) {
    if (present.has(key)) {
      keys.add(key);
    } else {
      changed = true;
    }
  }
  const anchor = selection.anchor !== null && present.has(selection.anchor) ? selection.anchor : null;
  if (!changed && anchor === selection.anchor) {
    return selection;
  }
  return { keys, anchor, focus: selection.focus };
}

/** The selected keys in display order. */
export function selectedInOrder(selection: Selection, order: readonly string[]): string[] {
  return order.filter((key) => selection.keys.has(key));
}

/** Split ids into request-sized batches. */
export function chunk<T>(items: readonly T[], size: number): T[][] {
  const out: T[][] = [];
  for (let index = 0; index < items.length; index += size) {
    out.push(items.slice(index, index + size));
  }
  return out;
}
