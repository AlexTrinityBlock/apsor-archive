// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { beforeEach, describe, expect, test } from "bun:test";

import {
  clearThinkingPins,
  initialThinkingPanel,
  recallThinkingPin,
  rememberThinkingPin,
  splitThinkingDuration,
  thinkingBodyMode,
  thinkingPanelReducer,
  thinkingPinKey,
  type ThinkingPanelAction,
  type ThinkingPanelState,
} from "./thinking-panel";

function run(
  state: ThinkingPanelState,
  actions: readonly ThinkingPanelAction[],
): ThinkingPanelState {
  return actions.reduce(thinkingPanelReducer, state);
}

const thinkingStarts: ThinkingPanelAction = { type: "phase", thinking: true };
const thinkingEnds: ThinkingPanelAction = { type: "phase", thinking: false };
const toggle: ThinkingPanelAction = { type: "toggle" };

describe("thinking panel reducer", () => {
  test("live thinking starts open; saved reasoning starts closed", () => {
    expect(initialThinkingPanel(true)).toEqual({ open: true, pinned: false });
    expect(initialThinkingPanel(false)).toEqual({ open: false, pinned: false });
  });

  test("opens while thinking and collapses automatically when thinking ends", () => {
    const state = run(initialThinkingPanel(false), [thinkingStarts]);
    expect(state.open).toBe(true);
    expect(run(state, [thinkingEnds])).toEqual({ open: false, pinned: false });
  });

  test("a reader who keeps it open during streaming is not collapsed", () => {
    const state = run(initialThinkingPanel(true), [toggle, toggle, thinkingEnds]);
    expect(state).toEqual({ open: true, pinned: true });
  });

  test("a reader who closes it during streaming is not reopened", () => {
    const state = run(initialThinkingPanel(true), [
      toggle,
      thinkingEnds,
      thinkingStarts,
    ]);
    expect(state).toEqual({ open: false, pinned: true });
  });

  test("the reader can open finished reasoning at any time", () => {
    const state = run(initialThinkingPanel(true), [thinkingEnds, toggle]);
    expect(state.open).toBe(true);
    expect(run(state, [toggle]).open).toBe(false);
  });

  test("an unchanged phase returns the same state object", () => {
    const state = initialThinkingPanel(true);
    expect(thinkingPanelReducer(state, thinkingStarts)).toBe(state);
  });

  test("a remembered choice wins over the phase", () => {
    expect(initialThinkingPanel(false, true)).toEqual({ open: true, pinned: true });
    expect(initialThinkingPanel(true, false)).toEqual({ open: false, pinned: true });
  });

  test("body mode is a live window while thinking and the full trace after", () => {
    expect(thinkingBodyMode({ open: true, pinned: false }, true)).toBe("live");
    expect(thinkingBodyMode({ open: true, pinned: true }, false)).toBe("full");
    expect(thinkingBodyMode({ open: false, pinned: true }, true)).toBe("closed");
  });
});

describe("thinking duration", () => {
  test("rounds to whole seconds with a one second floor", () => {
    expect(splitThinkingDuration(0)).toEqual({ minutes: 0, seconds: 1 });
    expect(splitThinkingDuration(12_400)).toEqual({ minutes: 0, seconds: 12 });
    expect(splitThinkingDuration(59_600)).toEqual({ minutes: 1, seconds: 0 });
    expect(splitThinkingDuration(125_000)).toEqual({ minutes: 2, seconds: 5 });
  });
});

describe("thinking pins", () => {
  beforeEach(() => clearThinkingPins());

  test("live and saved views share a key built from run id and reasoning", () => {
    const live = thinkingPinKey(7, "Let me check the archive first.");
    rememberThinkingPin(live, true);
    expect(recallThinkingPin(thinkingPinKey(7, "Let me check the archive first."))).toBe(true);
    expect(recallThinkingPin(thinkingPinKey(8, "Let me check the archive first."))).toBeNull();
  });

  test("no key without a run id or reasoning", () => {
    expect(thinkingPinKey(null, "text")).toBeNull();
    expect(thinkingPinKey(3, "   ")).toBeNull();
    rememberThinkingPin(null, true);
    expect(recallThinkingPin(null)).toBeNull();
  });

  test("a long reasoning prefix still matches after the server clips it", () => {
    const full = "x".repeat(5_000);
    rememberThinkingPin(thinkingPinKey(1, full), false);
    expect(recallThinkingPin(thinkingPinKey(1, full.slice(0, 2_000)))).toBe(false);
  });

  test("the store stays bounded", () => {
    for (let index = 0; index < 100; index += 1) {
      rememberThinkingPin(thinkingPinKey(index, "r"), true);
    }
    expect(recallThinkingPin(thinkingPinKey(0, "r"))).toBeNull();
    expect(recallThinkingPin(thinkingPinKey(99, "r"))).toBe(true);
  });
});
