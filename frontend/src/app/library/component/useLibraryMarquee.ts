/**
 * Rubber-band (marquee) selection on the Library canvas.
 *
 * A mouse drag that starts on bare canvas draws a band; every item whose box
 * touches it is selected. Each update is recomputed from the selection
 * snapshot taken when the drag began, so items the band leaves again drop
 * out. Shift or Ctrl/Cmd adds to that snapshot instead of replacing it.
 *
 * The move and release listeners live on `window`, so a drag released
 * outside the canvas (or the browser window) still ends cleanly. The start
 * point is remembered in the canvas's scrolled content, so wheel scrolling or
 * edge auto-scroll during the drag keeps the band anchored where it began.
 * Touch never starts a marquee: a finger drag scrolls.
 */
import { useCallback, useEffect, useRef, useState, type PointerEvent } from "react";

import {
  bandRect,
  keysInBand,
  marqueeSelection,
  passedMarqueeThreshold,
  sameSelection,
  type KeyedRect,
  type SelectionKey,
  type SelectionRect,
  type SelectionState,
} from "./library-selection";

/** Distance from the canvas's top or bottom edge that scrolls it during a drag. */
const AUTO_SCROLL_EDGE_PX = 32;
const AUTO_SCROLL_MAX_STEP_PX = 18;

interface MarqueeDrag {
  readonly canvas: HTMLElement;
  readonly pointerId: number;
  /** Start point relative to the canvas's scrolled content. */
  readonly originX: number;
  readonly originY: number;
  readonly base: SelectionState;
  readonly additive: boolean;
  pointerX: number;
  pointerY: number;
  active: boolean;
  last: SelectionState;
  frame: number | null;
}

export interface LibraryMarqueeOptions {
  /** The selection to start from when a drag begins. */
  readonly selection: SelectionState;
  /** Whether a pointerdown target is bare canvas (not an item or a control). */
  readonly isBareCanvas: (target: EventTarget | null) => boolean;
  readonly onSelect: (state: SelectionState) => void;
}

export interface LibraryMarquee {
  /** The band in viewport coordinates while a marquee is drawn. */
  readonly band: SelectionRect | null;
  readonly onPointerDown: (event: PointerEvent<HTMLElement>) => void;
  /** True once for the click that ends a marquee drag; that click must not clear. */
  readonly consumeClick: () => boolean;
}

/** The boxes of the selectable items rendered inside `canvas`. */
export function itemRects(canvas: HTMLElement): KeyedRect[] {
  const items: KeyedRect[] = [];
  for (const element of canvas.querySelectorAll<HTMLElement>("[data-selection-key]")) {
    const key = element.dataset.selectionKey as SelectionKey | undefined;
    if (key === undefined) {
      continue;
    }
    const { left, top, right, bottom } = element.getBoundingClientRect();
    if (right > left && bottom > top) {
      items.push({ key, rect: { left, top, right, bottom } });
    }
  }
  return items;
}

/**
 * One animation frame of a drag: auto-scroll near the edges, then redraw the
 * band and reselect. Schedules itself again while the canvas keeps scrolling.
 */
function stepMarquee(
  drag: MarqueeDrag,
  setBand: (band: SelectionRect) => void,
  onSelect: (state: SelectionState) => void,
): void {
  drag.frame = null;
  const { canvas } = drag;
  const bounds = canvas.getBoundingClientRect();
  // Auto-scroll while the pointer sits near (or beyond) the top or bottom edge.
  let step = 0;
  if (drag.pointerY < bounds.top + AUTO_SCROLL_EDGE_PX) {
    step = -Math.min(AUTO_SCROLL_MAX_STEP_PX, bounds.top + AUTO_SCROLL_EDGE_PX - drag.pointerY);
  } else if (drag.pointerY > bounds.bottom - AUTO_SCROLL_EDGE_PX) {
    step = Math.min(AUTO_SCROLL_MAX_STEP_PX, drag.pointerY - (bounds.bottom - AUTO_SCROLL_EDGE_PX));
  }
  const before = canvas.scrollTop;
  if (step !== 0 && drag.active) {
    canvas.scrollTop = before + step;
  }
  const start = {
    x: bounds.left + drag.originX - canvas.scrollLeft,
    y: bounds.top + drag.originY - canvas.scrollTop,
  };
  const point = { x: drag.pointerX, y: drag.pointerY };
  if (!drag.active) {
    if (!passedMarqueeThreshold(start, point)) {
      return;
    }
    drag.active = true;
    window.getSelection()?.removeAllRanges();
  }
  const rect = bandRect(start, point);
  setBand(rect);
  const next = marqueeSelection(drag.base, keysInBand(itemRects(canvas), rect), drag.additive);
  if (!sameSelection(next, drag.last)) {
    drag.last = next;
    onSelect(next);
  }
  if (canvas.scrollTop !== before) {
    drag.frame = window.requestAnimationFrame(() => stepMarquee(drag, setBand, onSelect));
  }
}

export function useLibraryMarquee({
  selection,
  isBareCanvas,
  onSelect,
}: LibraryMarqueeOptions): LibraryMarquee {
  const [band, setBand] = useState<SelectionRect | null>(null);
  const dragRef = useRef<MarqueeDrag | null>(null);
  const suppressClickRef = useRef(false);
  const selectionRef = useRef(selection);
  const onSelectRef = useRef(onSelect);
  const detachRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    selectionRef.current = selection;
    onSelectRef.current = onSelect;
  });

  const update = useCallback(() => {
    const drag = dragRef.current;
    if (drag !== null) {
      stepMarquee(drag, setBand, (next) => onSelectRef.current(next));
    }
  }, []);

  const finish = useCallback(() => {
    const drag = dragRef.current;
    dragRef.current = null;
    detachRef.current?.();
    detachRef.current = null;
    if (drag === null) {
      return;
    }
    if (drag.frame !== null) {
      window.cancelAnimationFrame(drag.frame);
    }
    setBand(null);
    // The click that follows a real drag must not clear what the band chose;
    // a plain click on bare canvas still clears through the canvas handler.
    if (drag.active) {
      suppressClickRef.current = true;
      // The click (if any) is dispatched right after pointerup; a release
      // outside the canvas fires none, so the flag must not outlive it.
      window.setTimeout(() => {
        suppressClickRef.current = false;
      }, 0);
    }
  }, []);

  useEffect(() => finish, [finish]);

  const onPointerDown = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      if (event.pointerType !== "mouse" || event.button !== 0 || !isBareCanvas(event.target)) {
        return;
      }
      const canvas = event.currentTarget;
      const bounds = canvas.getBoundingClientRect();
      // A press on the canvas's own scrollbar scrolls; it is not a marquee.
      if (
        event.clientX >= bounds.left + canvas.clientLeft + canvas.clientWidth ||
        event.clientY >= bounds.top + canvas.clientTop + canvas.clientHeight
      ) {
        return;
      }
      finish();
      suppressClickRef.current = false;
      const base = selectionRef.current;
      const drag: MarqueeDrag = {
        canvas,
        pointerId: event.pointerId,
        originX: event.clientX - bounds.left + canvas.scrollLeft,
        originY: event.clientY - bounds.top + canvas.scrollTop,
        base,
        additive: event.shiftKey || event.ctrlKey || event.metaKey,
        pointerX: event.clientX,
        pointerY: event.clientY,
        active: false,
        last: base,
        frame: null,
      };
      dragRef.current = drag;
      const schedule = () => {
        if (drag.frame === null) {
          drag.frame = window.requestAnimationFrame(update);
        }
      };
      const handleMove = (moveEvent: globalThis.PointerEvent) => {
        if (moveEvent.pointerId !== drag.pointerId) {
          return;
        }
        drag.pointerX = moveEvent.clientX;
        drag.pointerY = moveEvent.clientY;
        if (drag.active) {
          // Keep the browser from starting a text selection under the band.
          moveEvent.preventDefault();
        }
        schedule();
      };
      const handleUp = (upEvent: globalThis.PointerEvent) => {
        if (upEvent.pointerId === drag.pointerId) {
          finish();
        }
      };
      const handleSelectStart = (selectEvent: Event) => {
        if (drag.active) {
          selectEvent.preventDefault();
        }
      };
      window.addEventListener("pointermove", handleMove);
      window.addEventListener("pointerup", handleUp);
      window.addEventListener("pointercancel", handleUp);
      window.addEventListener("blur", finish);
      document.addEventListener("selectstart", handleSelectStart);
      canvas.addEventListener("scroll", schedule);
      detachRef.current = () => {
        window.removeEventListener("pointermove", handleMove);
        window.removeEventListener("pointerup", handleUp);
        window.removeEventListener("pointercancel", handleUp);
        window.removeEventListener("blur", finish);
        document.removeEventListener("selectstart", handleSelectStart);
        canvas.removeEventListener("scroll", schedule);
      };
    },
    [finish, isBareCanvas, update],
  );

  const consumeClick = useCallback(() => {
    const suppressed = suppressClickRef.current;
    suppressClickRef.current = false;
    return suppressed;
  }, []);

  return { band, onPointerDown, consumeClick };
}
