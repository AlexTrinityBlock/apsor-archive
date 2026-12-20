/**
 * Which crumbs of a trail fold behind "…" on a phone: every crumb between the
 * root and the current one, once there are at least two of them. A trail of
 * three or fewer crumbs never folds, so "Root › Parent › Leaf" stays whole.
 */
export function isMiddleCrumb(index: number, count: number): boolean {
  return count > 3 && index > 0 && index < count - 1;
}

/** Whether a trail of `count` crumbs has a foldable middle at all. */
export function hasMiddleCrumbs(count: number): boolean {
  return count > 3;
}
