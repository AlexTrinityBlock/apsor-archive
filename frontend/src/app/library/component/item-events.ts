import type {
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
} from "react";

import { latestPointerType, resolveItemClick } from "./library-interaction";
import type { SelectionKey, SelectionModifiers } from "./library-selection";

export interface ItemSelectionHandlers {
  readonly selecting: boolean;
  readonly onOpen: () => void;
  readonly onToggleItem: (key: SelectionKey) => void;
  readonly onSelectItem: (key: SelectionKey, modifiers: SelectionModifiers) => void;
}

/** Route one click on a card or row through `resolveItemClick`. */
export function handleItemClick(
  event: ReactMouseEvent<HTMLElement>,
  key: SelectionKey,
  handlers: ItemSelectionHandlers,
): void {
  event.stopPropagation();
  const action = resolveItemClick({
    detail: event.detail,
    pointerType: latestPointerType(),
    selecting: handlers.selecting,
    ctrlKey: event.ctrlKey,
    metaKey: event.metaKey,
    shiftKey: event.shiftKey,
  });
  if (action.kind === "open") {
    handlers.onOpen();
  } else if (action.kind === "toggle") {
    handlers.onToggleItem(key);
  } else {
    handlers.onSelectItem(key, action.modifiers);
  }
}

/** A mouse double-click opens; touch already opened on the first tap. */
export function handleItemDoubleClick(
  event: ReactMouseEvent<HTMLElement>,
  onOpen: () => void,
): void {
  event.stopPropagation();
  if (latestPointerType() === "touch") {
    return;
  }
  onOpen();
}

/** Shift-click extends a selection; keep it from also selecting page text. */
export function preventShiftTextSelection(event: ReactMouseEvent<HTMLElement>): void {
  if (event.shiftKey) {
    event.preventDefault();
  }
}

/**
 * Space toggles the focused item, like Ctrl/Cmd-click. Enter keeps the native
 * button activation, which `handleItemClick` reads as "open". Returns true
 * when the key was handled.
 */
export function handleItemSpace(
  event: ReactKeyboardEvent<HTMLElement>,
  key: SelectionKey,
  onToggleItem: (key: SelectionKey) => void,
): boolean {
  if (event.key !== " " || event.ctrlKey || event.metaKey || event.altKey) {
    return false;
  }
  event.preventDefault();
  event.stopPropagation();
  onToggleItem(key);
  return true;
}

/** Stop the keyup half of Space from activating the button as a click. */
export function suppressSpaceActivation(event: ReactKeyboardEvent<HTMLElement>): void {
  if (event.key === " ") {
    event.preventDefault();
  }
}
