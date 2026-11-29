/**
 * Pure rules for the collapsible thinking panel. `ThinkingBlock` wires them to
 * React state; everything here is deterministic so it can be tested directly.
 *
 * While a step is thinking the panel opens on its own and shows a short,
 * self-scrolling window of the live reasoning. When thinking ends it closes to
 * a one-line summary. Once the reader toggles it by hand, the reader owns it:
 * later phase changes never open or close it again.
 */

export interface ThinkingPanelState {
  /** Whether the reasoning body is shown. */
  readonly open: boolean;
  /** The reader toggled the panel; automatic phase changes no longer apply. */
  readonly pinned: boolean;
}

export type ThinkingPanelAction =
  /** The step's thinking phase changed (live streaming started or ended). */
  | { readonly type: "phase"; readonly thinking: boolean }
  /** The reader pressed the summary button. */
  | { readonly type: "toggle" };

/** Live thinking starts open; finished or persisted reasoning starts closed. */
export function initialThinkingPanel(
  thinking: boolean,
  pinnedOpen: boolean | null = null,
): ThinkingPanelState {
  if (pinnedOpen !== null) {
    return { open: pinnedOpen, pinned: true };
  }
  return { open: thinking, pinned: false };
}

export function thinkingPanelReducer(
  state: ThinkingPanelState,
  action: ThinkingPanelAction,
): ThinkingPanelState {
  switch (action.type) {
    case "toggle":
      return { open: !state.open, pinned: true };
    case "phase":
      if (state.pinned || state.open === action.thinking) {
        return state;
      }
      return { ...state, open: action.thinking };
    default:
      return state;
  }
}

/** How the open body is sized: a short live window or the full reading view. */
export function thinkingBodyMode(
  state: ThinkingPanelState,
  thinking: boolean,
): "closed" | "live" | "full" {
  if (!state.open) {
    return "closed";
  }
  return thinking ? "live" : "full";
}

/** Whole seconds and minutes for the "Thought for …" summary. */
export interface ThinkingDuration {
  readonly minutes: number;
  readonly seconds: number;
}

/** Split a duration into display units; anything under a second shows 1s. */
export function splitThinkingDuration(ms: number): ThinkingDuration {
  const total = Math.max(1, Math.round(Math.max(0, ms) / 1000));
  return { minutes: Math.floor(total / 60), seconds: total % 60 };
}

/*
 * The reader's manual choice survives the swap from the live turn to the
 * persisted transcript. Keys are the run id plus the start of the reasoning
 * text, which both views know. The store is per tab, in memory, and bounded.
 */
const PIN_LIMIT = 64;
const PIN_PREFIX_CHARS = 160;
const pins = new Map<string, boolean>();

/** The stable key for one step's reasoning, or null without a run id. */
export function thinkingPinKey(
  runId: number | null,
  reasoning: string,
): string | null {
  if (runId === null || reasoning.trim().length === 0) {
    return null;
  }
  return `${runId}|${reasoning.slice(0, PIN_PREFIX_CHARS)}`;
}

/** Record that the reader left this panel open (true) or closed (false). */
export function rememberThinkingPin(key: string | null, open: boolean): void {
  if (key === null) {
    return;
  }
  pins.delete(key);
  pins.set(key, open);
  while (pins.size > PIN_LIMIT) {
    const oldest = pins.keys().next().value;
    if (oldest === undefined) {
      break;
    }
    pins.delete(oldest);
  }
}

/** The reader's earlier choice for this panel, or null when there is none. */
export function recallThinkingPin(key: string | null): boolean | null {
  if (key === null) {
    return null;
  }
  return pins.get(key) ?? null;
}

/** Test seam: forget every remembered choice. */
export function clearThinkingPins(): void {
  pins.clear();
}
