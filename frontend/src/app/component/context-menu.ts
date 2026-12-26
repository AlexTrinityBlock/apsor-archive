/**
 * Pure rules behind the shared `ContextMenu`: viewport clamping, keyboard
 * traversal, and opening a menu from a `contextmenu` event. Kept React-free so
 * they are unit-tested without a DOM.
 */

/** Gap kept between the menu and the viewport edge. */
export const VIEWPORT_MARGIN = 8;

export interface MenuPlacement {
  readonly left: number;
  readonly top: number;
}

/**
 * Place a menu of `width`×`height` at the pointer, flipping left/up when it
 * would overflow and clamping it inside the viewport margin.
 */
export function clampMenuPosition(
  x: number,
  y: number,
  width: number,
  height: number,
  viewportWidth: number,
  viewportHeight: number,
  margin: number = VIEWPORT_MARGIN,
): MenuPlacement {
  let left = x;
  let top = y;
  if (left + width > viewportWidth - margin) {
    left = x - width;
  }
  if (left + width > viewportWidth - margin) {
    left = viewportWidth - margin - width;
  }
  if (left < margin) {
    left = margin;
  }
  if (top + height > viewportHeight - margin) {
    top = y - height;
  }
  if (top + height > viewportHeight - margin) {
    top = viewportHeight - margin - height;
  }
  if (top < margin) {
    top = margin;
  }
  return { left, top };
}

/** The parts of a `DOMRect` an anchored menu reads. */
export interface AnchorRect {
  readonly left: number;
  readonly top: number;
  readonly bottom: number;
}

/** Gap between an anchored menu and its trigger. */
export const ANCHOR_GAP = 4;

/**
 * Place a menu of `width`×`height` against a trigger rect: left-aligned below
 * it, flipped above it when there is no room below, and clamped inside the
 * viewport margin.
 */
export function anchorMenuPosition(
  rect: AnchorRect,
  width: number,
  height: number,
  viewportWidth: number,
  viewportHeight: number,
  margin: number = VIEWPORT_MARGIN,
): MenuPlacement {
  let left = rect.left;
  if (left + width > viewportWidth - margin) {
    left = viewportWidth - margin - width;
  }
  if (left < margin) {
    left = margin;
  }
  let top = rect.bottom + ANCHOR_GAP;
  if (top + height > viewportHeight - margin) {
    top = rect.top - ANCHOR_GAP - height;
  }
  if (top < margin) {
    top = margin;
  }
  return { left, top };
}

/** Keys the menu handles for focus movement. */
export type MenuNavigationKey = "ArrowDown" | "ArrowUp" | "Home" | "End";

/**
 * The next focused index among `count` enabled items. `active` is -1 when no
 * item has focus yet. Returns -1 when there is nothing to focus.
 */
export function nextMenuIndex(
  key: MenuNavigationKey,
  active: number,
  count: number,
): number {
  if (count <= 0) {
    return -1;
  }
  switch (key) {
    case "ArrowDown":
      return active < 0 ? 0 : (active + 1) % count;
    case "ArrowUp":
      return active <= 0 ? count - 1 : active - 1;
    case "Home":
      return 0;
    case "End":
      return count - 1;
  }
}

/** The ContextMenu key and Shift+F10 open the same menu as a right click. */
export function isContextMenuKey(event: {
  readonly key: string;
  readonly shiftKey: boolean;
}): boolean {
  return event.key === "ContextMenu" || (event.shiftKey && event.key === "F10");
}

/** The parts of a mouse or synthetic keyboard event a menu opener needs. */
export interface ContextMenuTrigger {
  readonly clientX: number;
  readonly clientY: number;
  readonly currentTarget: EventTarget | null;
  readonly preventDefault: () => void;
  readonly stopPropagation: () => void;
}

export interface OpenedContextMenu<Target> {
  readonly x: number;
  readonly y: number;
  readonly target: Target;
  readonly returnFocus: EventTarget | null;
}

/**
 * Turn a `contextmenu` (or keyboard) trigger into menu state. It always calls
 * `preventDefault()` so the browser's native menu never opens, and
 * `stopPropagation()` so an item menu does not also open the empty-space menu
 * of the surface behind it.
 */
export function openContextMenu<Target>(
  event: ContextMenuTrigger,
  target: Target,
): OpenedContextMenu<Target> {
  event.preventDefault();
  event.stopPropagation();
  return {
    x: event.clientX,
    y: event.clientY,
    target,
    returnFocus: event.currentTarget,
  };
}
