import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { createPortal } from "react-dom";

import { anchorMenuPosition, clampMenuPosition, nextMenuIndex } from "./context-menu";
import { Icon, type IconName } from "./Icon";
import "./ContextMenu.css";

export interface ContextMenuItem {
  readonly id: string;
  readonly label: string;
  readonly icon: IconName;
  readonly shortcut?: string;
  readonly danger?: boolean;
  readonly disabled?: boolean;
  /** Explains why the item is disabled; shown as its tooltip. */
  readonly hint?: string;
  /** When defined, the item is a radio: `role="menuitemradio"` with `aria-checked`. */
  readonly checked?: boolean;
  /** A muted second line (for example a model id); part of the accessible name. */
  readonly detail?: string;
  readonly onSelect: () => void;
}

export interface ContextMenuProps {
  readonly x: number;
  readonly y: number;
  readonly items: readonly ContextMenuItem[];
  readonly label: string;
  readonly onClose: () => void;
  readonly returnFocus?: HTMLElement | null;
  /**
   * Place the menu against this rect instead of the pointer: below it, or
   * above it when there is no room below. `x` and `y` are then ignored.
   */
  readonly anchor?: DOMRect;
}

/** Collect the enabled (not disabled) item buttons, in the same order as the filtered items. */
function enabledElements(menu: HTMLDivElement): HTMLButtonElement[] {
  return Array.from(
    menu.querySelectorAll<HTMLButtonElement>(".context-menu__item:not(:disabled)"),
  );
}

/**
 * Shared context menu.
 *
 * Mounted in a portal on `document.body` so the Library's overflow or stacking
 * context cannot clip it; positioning is fixed, and after measuring it flips to
 * the left or upwards automatically.
 *
 * Keyboard: ArrowDown / ArrowUp / Home / End move focus, Enter / Space activate,
 * Escape / Tab close. When closing, `returnFocus` sends focus back to the
 * triggering element.
 */
export function ContextMenu({
  x,
  y,
  items,
  label,
  onClose,
  returnFocus,
  anchor,
}: ContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  const returnFocusRef = useRef(returnFocus);
  const [position, setPosition] = useState({ left: x, top: y });
  const [measured, setMeasured] = useState(false);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    returnFocusRef.current = returnFocus;
  }, [returnFocus]);

  const closeMenu = useCallback(() => {
    onCloseRef.current();
  }, []);

  // Return focus to the trigger when the component unmounts (that is, on close).
  useEffect(() => {
    return () => {
      const target = returnFocusRef.current;
      if (target?.isConnected) {
        target.focus({ preventScroll: true });
      }
    };
  }, []);

  // Measure the real size first, then decide whether to flip left or up, so the
  // menu never sticks out of the viewport.
  useLayoutEffect(() => {
    const menu = menuRef.current;
    if (!menu) {
      return;
    }
    const rect = menu.getBoundingClientRect();
    const { left, top } = anchor
      ? anchorMenuPosition(
          anchor,
          rect.width,
          rect.height,
          window.innerWidth,
          window.innerHeight,
        )
      : clampMenuPosition(
          x,
          y,
          rect.width,
          rect.height,
          window.innerWidth,
          window.innerHeight,
        );

    setPosition({ left, top });
    setMeasured(true);
  }, [x, y, anchor]);

  // On open, focus the checked enabled item of a radio menu, else the first
  // enabled item; if all are disabled, focus the menu itself.
  useEffect(() => {
    if (!measured) {
      return;
    }
    const menu = menuRef.current;
    const enabled = menu ? enabledElements(menu) : [];
    const checkedItem = enabled.find(
      (element) => element.getAttribute("aria-checked") === "true",
    );
    (checkedItem ?? enabled[0] ?? menu)?.focus({ preventScroll: true });
  }, [measured]);

  // Close the menu on an outside click, a viewport resize, or a scroll.
  useEffect(() => {
    const handleOutsideInteraction = (event: Event) => {
      // Clicks and overflow scrolling inside the menu itself must not close it.
      const menu = menuRef.current;
      if (menu && event.target instanceof Node && menu.contains(event.target)) {
        return;
      }
      closeMenu();
    };
    const handleResize = () => closeMenu();

    document.addEventListener("pointerdown", handleOutsideInteraction, true);
    window.addEventListener("resize", handleResize);
    document.addEventListener("scroll", handleOutsideInteraction, true);
    return () => {
      document.removeEventListener("pointerdown", handleOutsideInteraction, true);
      window.removeEventListener("resize", handleResize);
      document.removeEventListener("scroll", handleOutsideInteraction, true);
    };
  }, [closeMenu]);

  const selectItem = useCallback(
    (item: ContextMenuItem) => {
      if (item.disabled) {
        return;
      }
      closeMenu();
      item.onSelect();
    },
    [closeMenu],
  );

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const menu = menuRef.current;
    if (!menu) {
      return;
    }

    const availableElements = enabledElements(menu);
    const availableItems = items.filter((item) => !item.disabled);
    const activeIndex = availableElements.findIndex(
      (element) => element === document.activeElement,
    );

    switch (event.key) {
      case "ArrowDown":
      case "ArrowUp":
      case "Home":
      case "End": {
        event.preventDefault();
        const nextIndex = nextMenuIndex(
          event.key,
          activeIndex,
          availableElements.length,
        );
        if (nextIndex >= 0) {
          availableElements[nextIndex]?.focus();
        }
        break;
      }
      case "Enter":
      case " ": {
        event.preventDefault();
        event.stopPropagation();
        const activeItem = activeIndex >= 0 ? availableItems[activeIndex] : undefined;
        if (activeItem) {
          selectItem(activeItem);
        }
        break;
      }
      case "Escape":
      case "Tab":
        // Escape closes the menu; Tab is outside the menu's tab sequence, so it
        // closes and returns focus to the trigger.
        event.preventDefault();
        event.stopPropagation();
        closeMenu();
        break;
      default:
        break;
    }
  };

  return createPortal(
    <div
      ref={menuRef}
      className="context-menu"
      role="menu"
      aria-label={label}
      aria-orientation="vertical"
      tabIndex={-1}
      style={{
        left: position.left,
        top: position.top,
        visibility: measured ? "visible" : "hidden",
      }}
      onKeyDown={handleKeyDown}
      onContextMenu={(event) => event.preventDefault()}
    >
      {items.map((item) => {
        const radio = item.checked !== undefined;
        return (
          <button
            key={item.id}
            type="button"
            role={radio ? "menuitemradio" : "menuitem"}
            aria-checked={radio ? item.checked : undefined}
            tabIndex={-1}
            className={[
              "context-menu__item",
              item.danger ? "context-menu__item--danger" : null,
              item.detail ? "context-menu__item--detail" : null,
            ]
              .filter(Boolean)
              .join(" ")}
            disabled={item.disabled}
            title={item.disabled ? item.hint : undefined}
            aria-disabled={item.disabled || undefined}
            aria-description={item.disabled ? item.hint : undefined}
            onClick={() => selectItem(item)}
          >
            <Icon
              name={item.checked ? "check" : item.icon}
              size={15}
              className="context-menu__icon"
            />
            {item.detail ? (
              <span className="context-menu__text">
                <span className="context-menu__label">{item.label}</span>
                <span className="context-menu__detail">{item.detail}</span>
              </span>
            ) : (
              <span className="context-menu__label">{item.label}</span>
            )}
            {item.shortcut ? (
              <span className="context-menu__shortcut" aria-hidden="true">
                {item.shortcut}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>,
    document.body,
  );
}
