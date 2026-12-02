/**
 * Pure rules for how a pointer or keyboard activation on a Library item is
 * interpreted, and which global shortcuts the workspace answers.
 *
 * Mouse: a click selects (Ctrl/Cmd toggles, Shift extends a range) and a
 * double-click opens. Keyboard: Enter opens and Space toggles. Touch: a tap
 * opens, because a phone has no double-click and no hover; in Select mode a
 * tap toggles the item instead. Assistive-technology activation (a click with
 * `detail === 0`) opens, like Enter.
 */
import { selectionModifiers, type SelectionModifiers } from "./library-selection";

export type ItemClickAction =
  | { readonly kind: "open" }
  | { readonly kind: "toggle" }
  | { readonly kind: "select"; readonly modifiers: SelectionModifiers };

export interface ItemClickInput {
  /** `MouseEvent.detail`: 0 for keyboard or assistive activation. */
  readonly detail: number;
  /** The pointer type of the most recent pointerdown, if any. */
  readonly pointerType: string | null;
  /** Whether the explicit Select mode (checkboxes) is on. */
  readonly selecting: boolean;
  readonly ctrlKey: boolean;
  readonly metaKey: boolean;
  readonly shiftKey: boolean;
}

export function resolveItemClick(input: ItemClickInput): ItemClickAction {
  if (input.detail === 0) {
    return { kind: "open" };
  }
  const modifiers = selectionModifiers(input);
  if (input.pointerType === "touch") {
    return input.selecting ? { kind: "toggle" } : { kind: "open" };
  }
  if (input.selecting && !modifiers.toggle && !modifiers.range) {
    return { kind: "toggle" };
  }
  return { kind: "select", modifiers };
}

let lastPointerType: string | null = null;

/** Remember the pointer type of the latest pointerdown (see `resolveItemClick`). */
export function notePointerType(pointerType: string | null): void {
  lastPointerType = pointerType;
}

export function latestPointerType(): string | null {
  return lastPointerType;
}

export type LibraryShortcut =
  | "copy"
  | "cut"
  | "paste"
  | "selectAll"
  | "clearSelection";

export interface ShortcutKeyInput {
  readonly key: string;
  readonly code: string;
  readonly ctrlKey: boolean;
  readonly metaKey: boolean;
  readonly shiftKey: boolean;
  readonly altKey: boolean;
}

const LETTER_SHORTCUTS: Readonly<Record<string, LibraryShortcut>> = {
  c: "copy",
  x: "cut",
  v: "paste",
  a: "selectAll",
};

/** Map a keydown to a Library shortcut, ignoring the context it happened in. */
export function libraryShortcutFor(event: ShortcutKeyInput): LibraryShortcut | null {
  if (event.key === "Escape") {
    const modified = event.ctrlKey || event.metaKey || event.altKey || event.shiftKey;
    return modified ? null : "clearSelection";
  }
  const mod = event.ctrlKey || event.metaKey;
  if (!mod || event.altKey || event.shiftKey) {
    return null;
  }
  // `code` keeps the shortcut working under a non-Latin layout or an IME,
  // where `key` is not the Latin letter.
  const fromKey = LETTER_SHORTCUTS[event.key.toLowerCase()];
  if (fromKey !== undefined) {
    return fromKey;
  }
  const match = /^Key([A-Z])$/.exec(event.code);
  return match ? (LETTER_SHORTCUTS[match[1].toLowerCase()] ?? null) : null;
}

export interface ShortcutContext {
  /** Focus is in an input, textarea, select, or contenteditable region. */
  readonly editableTarget: boolean;
  /** A modal dialog, drawer, or menu is open. */
  readonly overlayOpen: boolean;
  /** Focus is inside the Files workspace (or on the page body). */
  readonly insideWorkspace: boolean;
  /** The reader has a non-empty text selection on the page. */
  readonly textSelected: boolean;
}

/** Whether `shortcut` may act in `context`; otherwise the browser default runs. */
export function shortcutAllowed(
  shortcut: LibraryShortcut,
  context: ShortcutContext,
): boolean {
  if (context.editableTarget || context.overlayOpen || !context.insideWorkspace) {
    return false;
  }
  // A highlighted piece of text keeps the native text copy.
  if ((shortcut === "copy" || shortcut === "cut") && context.textSelected) {
    return false;
  }
  return true;
}
