// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  ATTACH_MAX_FAILURES,
  ATTACH_POLL_MS,
  attachBackoffMs,
  initialAttachState,
  shouldAttach,
  stepAttach,
} from "./attach-machine";

describe("attach state machine", () => {
  test("snapshot goes live and resets failures", () => {
    const dropped = stepAttach(initialAttachState(), { type: "dropped" });
    const step = stepAttach(dropped.state, { type: "snapshot" });
    expect(step.state).toEqual({ phase: "live", failures: 0 });
    expect(step.delayMs).toBeNull();
  });

  test("a drop reconnects with exponential backoff", () => {
    let state = initialAttachState();
    const delays: (number | null)[] = [];
    for (let i = 0; i < 3; i += 1) {
      const step = stepAttach(state, { type: "dropped" });
      state = step.state;
      delays.push(step.delayMs);
    }
    expect(delays).toEqual([1000, 2000, 4000]);
    expect(state.phase).toBe("reconnecting");
  });

  test("backoff is capped", () => {
    expect(attachBackoffMs(10)).toBe(10_000);
  });

  test("repeated failures fall back to polling", () => {
    let state = initialAttachState();
    let last = stepAttach(state, { type: "dropped" });
    for (let i = 1; i < ATTACH_MAX_FAILURES; i += 1) {
      last = stepAttach(last.state, { type: "dropped" });
    }
    expect(last.state.phase).toBe("polling");
    expect(last.delayMs).toBe(ATTACH_POLL_MS);
    state = last.state;
    expect(stepAttach(state, { type: "poll_inactive" }).state.phase).toBe("ended");
  });

  test("a fatal status ends without retrying", () => {
    const step = stepAttach(initialAttachState(), { type: "dropped", status: 404 });
    expect(step.state.phase).toBe("ended");
    expect(step.delayMs).toBeNull();
  });

  test("terminal ends and later events are ignored", () => {
    const ended = stepAttach({ phase: "live", failures: 0 }, { type: "terminal" });
    expect(ended.state.phase).toBe("ended");
    const after = stepAttach(ended.state, { type: "dropped" });
    expect(after.state.phase).toBe("ended");
    expect(after.delayMs).toBeNull();
  });
});

describe("shouldAttach", () => {
  test("attaches to a new active run only when nothing else streams", () => {
    expect(
      shouldAttach({ activeRunId: 7, attachedRunId: null, requestBoundStreaming: false }),
    ).toBe(true);
    expect(
      shouldAttach({ activeRunId: 7, attachedRunId: 7, requestBoundStreaming: false }),
    ).toBe(false);
    expect(
      shouldAttach({ activeRunId: 7, attachedRunId: null, requestBoundStreaming: true }),
    ).toBe(false);
    expect(
      shouldAttach({ activeRunId: null, attachedRunId: null, requestBoundStreaming: false }),
    ).toBe(false);
  });
});
