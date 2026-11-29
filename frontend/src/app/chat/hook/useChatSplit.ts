import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
} from "react";

/**
 * The v1 key was written on every mount, so its `collapsed: false` records no
 * real choice. v2 starts every reader at the hidden default and keeps only the
 * v1 width.
 */
const STORAGE_KEY = "apsor-archive.chat-inspector.v2";
const LEGACY_STORAGE_KEY = "apsor-archive.chat-inspector";
const DEFAULT_RATIO = 0.42;
/**
 * The desktop inspector starts hidden for a reader who has never toggled it;
 * an explicit open or close is remembered. Phones ignore this flag: their
 * inspector is a drawer driven by the chat pane.
 */
export const DEFAULT_COLLAPSED = true;
const MIN_WIDTH = 280;
const STREAM_MIN_WIDTH = 320;
const MIN_RATIO = 0.2;
const MAX_RATIO = 0.85;
const DRAG_THRESHOLD = 4;

interface StoredSplit {
  readonly ratio: number;
  readonly collapsed: boolean;
}

const DEFAULT_SPLIT: StoredSplit = { ratio: DEFAULT_RATIO, collapsed: DEFAULT_COLLAPSED };

/** Parse the stored split; anything missing or malformed falls back to the default. */
export function parseStoredSplit(raw: string | null): StoredSplit {
  if (!raw) {
    return DEFAULT_SPLIT;
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) {
      return DEFAULT_SPLIT;
    }
    const record = parsed as Record<string, unknown>;
    const ratio =
      typeof record.ratio === "number" &&
      Number.isFinite(record.ratio) &&
      record.ratio >= MIN_RATIO &&
      record.ratio <= MAX_RATIO
        ? record.ratio
        : DEFAULT_RATIO;
    const collapsed =
      typeof record.collapsed === "boolean" ? record.collapsed : DEFAULT_COLLAPSED;
    return { ratio, collapsed };
  } catch {
    return DEFAULT_SPLIT;
  }
}

function readStoredSplit(): StoredSplit {
  if (typeof window === "undefined") {
    return DEFAULT_SPLIT;
  }
  try {
    const current = window.localStorage.getItem(STORAGE_KEY);
    if (current !== null) {
      return parseStoredSplit(current);
    }
    const legacy = parseStoredSplit(window.localStorage.getItem(LEGACY_STORAGE_KEY));
    return { ratio: legacy.ratio, collapsed: DEFAULT_COLLAPSED };
  } catch {
    return DEFAULT_SPLIT;
  }
}

function clampWidth(width: number, containerWidth: number): number {
  const max = Math.max(MIN_WIDTH, containerWidth - STREAM_MIN_WIDTH);
  return Math.min(max, Math.max(MIN_WIDTH, width));
}

/**
 * The horizontal stream/inspector split.
 *
 * The inspector stores a ratio of the workspace width. Drag uses pointer
 * capture; a pointer-up without movement collapses the inspector; the
 * separator supports arrow keys, Home/End, and Enter/Space.
 */
/** The live inspector width while dragging; unset when the drag ends. */
export const SPLIT_BASIS_VAR = "--chat-inspector-basis";

export function useChatSplit() {
  const [stored] = useState(readStoredSplit);
  const containerRef = useRef<HTMLDivElement>(null);
  const inspectorRef = useRef<HTMLElement>(null);
  const dragRef = useRef<{
    readonly startX: number;
    readonly startWidth: number;
    readonly wasCollapsed: boolean;
    moved: boolean;
    /** Ratio shown during the drag; committed to state on release. */
    pendingRatio: number | null;
  } | null>(null);

  const [ratio, setRatio] = useState(stored.ratio);
  const [collapsed, setCollapsed] = useState(stored.collapsed);
  const [dragging, setDragging] = useState(false);
  const [containerWidth, setContainerWidth] = useState(0);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) {
      return;
    }
    if (typeof ResizeObserver === "undefined") {
      setContainerWidth(container.clientWidth);
      return;
    }
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) {
        setContainerWidth(entry.contentRect.width);
      }
    });
    observer.observe(container);
    setContainerWidth(container.clientWidth);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ ratio, collapsed }),
      );
    } catch {
      // Storage can be unavailable in private contexts; the split still works.
    }
  }, [ratio, collapsed]);

  useEffect(() => {
    return () => {
      document.body.style.removeProperty("user-select");
    };
  }, []);

  const maxWidth =
    containerWidth > 0
      ? Math.max(MIN_WIDTH, containerWidth - STREAM_MIN_WIDTH)
      : MIN_WIDTH;
  const currentWidth = collapsed ? 0 : clampWidth(ratio * containerWidth, containerWidth);

  const open = useCallback(() => setCollapsed(false), []);

  const applyWidth = useCallback(
    (width: number) => {
      const container = containerRef.current;
      const widthOfContainer = container?.clientWidth ?? containerWidth;
      if (widthOfContainer <= 0) {
        return;
      }
      const next = clampWidth(width, widthOfContainer);
      setRatio(next / widthOfContainer);
    },
    [containerWidth],
  );

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) {
      return;
    }
    const target = event.currentTarget;
    target.setPointerCapture(event.pointerId);
    dragRef.current = {
      startX: event.clientX,
      startWidth:
        inspectorRef.current?.getBoundingClientRect().width ?? currentWidth,
      wasCollapsed: collapsed,
      moved: false,
      pendingRatio: null,
    };
    document.body.style.userSelect = "none";
    setDragging(true);
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) {
      return;
    }
    if (Math.abs(event.clientX - drag.startX) > DRAG_THRESHOLD) {
      drag.moved = true;
    }
    if (drag.wasCollapsed) {
      return;
    }
    // Dragging writes a CSS variable instead of React state, so the page
    // (and a streaming transcript) does not re-render on every pointer move.
    const container = containerRef.current;
    const widthOfContainer = container?.clientWidth ?? 0;
    if (!container || widthOfContainer <= 0) {
      return;
    }
    const next =
      clampWidth(drag.startWidth + (drag.startX - event.clientX), widthOfContainer) /
      widthOfContainer;
    drag.pendingRatio = next;
    container.style.setProperty(SPLIT_BASIS_VAR, `${next * 100}%`);
  };

  const finishPointer = (
    event: PointerEvent<HTMLDivElement>,
    cancelled: boolean,
  ) => {
    const drag = dragRef.current;
    dragRef.current = null;
    setDragging(false);
    document.body.style.removeProperty("user-select");
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    if (!drag) {
      return;
    }
    if (drag.pendingRatio !== null) {
      setRatio(drag.pendingRatio);
    }
    containerRef.current?.style.removeProperty(SPLIT_BASIS_VAR);
    if (drag.wasCollapsed) {
      setCollapsed(false);
      return;
    }
    if (!cancelled && !drag.moved) {
      setCollapsed(true);
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? 96 : 24;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      setCollapsed((value) => !value);
      return;
    }
    if (event.key === "Home") {
      event.preventDefault();
      setCollapsed(false);
      applyWidth(MIN_WIDTH);
      return;
    }
    if (event.key === "End") {
      event.preventDefault();
      setCollapsed(false);
      applyWidth(maxWidth);
      return;
    }
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      const delta = event.key === "ArrowLeft" ? step : -step;
      const base = collapsed
        ? MIN_WIDTH
        : (inspectorRef.current?.getBoundingClientRect().width ?? currentWidth);
      setCollapsed(false);
      applyWidth(base + delta);
    }
  };

  return {
    containerRef,
    inspectorRef,
    ratio,
    collapsed,
    dragging,
    containerWidth,
    maxWidth,
    currentWidth,
    open,
    toggle: () => setCollapsed((value) => !value),
    setCollapsed,
    handlePointerDown,
    handlePointerMove,
    handlePointerUp: (event: PointerEvent<HTMLDivElement>) =>
      finishPointer(event, false),
    handlePointerCancel: (event: PointerEvent<HTMLDivElement>) =>
      finishPointer(event, true),
    handleKeyDown,
  };
}
