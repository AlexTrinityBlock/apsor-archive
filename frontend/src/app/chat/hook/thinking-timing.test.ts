// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentStreamEvent } from "../../../apis/agent-stream";
import { reasoningElapsedMs } from "./reasoning-stream";
import {
  applyStreamEventAt,
  applyStreamEvents,
  createStreamView,
  settleInterruptedStream,
  type ChatStreamView,
} from "./stream-reducer";

const start: AgentStreamEvent = {
  type: "message_start",
  data: { entry_id: null, kind: "pi.assistant", role: "assistant" },
};
const text = (delta: string): AgentStreamEvent => ({
  type: "message_delta",
  data: { entry_id: null, delta },
});
const reasoning = (delta: string): AgentStreamEvent => ({
  type: "reasoning_delta",
  data: { entry_id: null, delta },
});
const toolStart: AgentStreamEvent = {
  type: "tool_start",
  data: { entry_id: null, tool_call_id: "c1", name: "search_knowledge", arguments: {} },
};
const messageEnd: AgentStreamEvent = {
  type: "message_end",
  data: { entry_id: 9, usage: {}, finish_reason: "stop" },
};
const runEnd: AgentStreamEvent = {
  type: "run_end",
  data: { run_id: 1, status: "completed" },
};

/** Apply `[event, at]` pairs in order, each at its own time. */
function play(pairs: ReadonlyArray<readonly [AgentStreamEvent, number]>): ChatStreamView {
  return pairs.reduce(
    (state, [event, at]) => applyStreamEventAt(state, event, at),
    createStreamView(1, "hi", [], null),
  );
}

describe("thinking spans in the live stream", () => {
  test("open at the first reasoning delta and close at the first answer text", () => {
    const thinking = play([
      [start, 0],
      [reasoning("Let me "), 1_000],
      [reasoning("check."), 4_000],
    ]);
    expect(thinking.segments[0]?.reasoningSince).toBe(1_000);
    expect(reasoningElapsedMs(thinking.segments[0]!, 6_000)).toBe(5_000);

    const answered = applyStreamEventAt(thinking, text("Yes"), 13_000);
    expect(answered.segments[0]?.reasoningSince).toBeNull();
    expect(answered.segments[0]?.reasoningMs).toBe(12_000);
    expect(reasoningElapsedMs(answered.segments[0]!, 99_000)).toBe(12_000);
  });

  test("an empty text delta does not end thinking", () => {
    const state = play([
      [start, 0],
      [reasoning("hmm"), 1_000],
      [text(""), 2_000],
    ]);
    expect(state.segments[0]?.reasoningSince).toBe(1_000);
  });

  test("a tool call ends thinking, and the next step thinks on its own", () => {
    const state = play([
      [start, 0],
      [reasoning("plan"), 1_000],
      [toolStart, 3_000],
      [start, 4_000],
      [reasoning("again"), 5_000],
    ]);
    expect(state.segments).toHaveLength(2);
    expect(state.segments[0]?.reasoningMs).toBe(2_000);
    expect(state.segments[0]?.reasoningSince).toBeNull();
    expect(state.segments[1]?.reasoning).toBe("again");
    expect(state.segments[1]?.reasoningSince).toBe(5_000);

    const done = applyStreamEventAt(state, messageEnd, 7_000);
    expect(done.segments[1]?.reasoningMs).toBe(2_000);
    expect(done.segments[1]?.reasoningSince).toBeNull();
  });

  test("interleaved reasoning after text sums both spans", () => {
    const state = play([
      [start, 0],
      [reasoning("a"), 1_000],
      [text("x"), 2_000],
      [reasoning("b"), 10_000],
      [text("y"), 13_000],
    ]);
    expect(state.segments[0]?.reasoningMs).toBe(4_000);
  });

  test("run end and errors close an open span", () => {
    const thinking = play([
      [start, 0],
      [reasoning("a"), 1_000],
    ]);
    expect(applyStreamEventAt(thinking, runEnd, 2_500).segments[0]?.reasoningMs).toBe(1_500);
    const failed = applyStreamEventAt(
      thinking,
      { type: "error", data: { code: "provider_error", detail: "x" } },
      3_000,
    );
    expect(failed.segments[0]?.reasoningMs).toBe(2_000);
    expect(failed.status).toBe("failed");
  });

  test("a batch stamps every event with the same time", () => {
    const state = applyStreamEvents(
      createStreamView(1, "hi", [], null),
      [start, reasoning("a"), reasoning("b")],
      42,
    );
    expect(state.segments[0]?.reasoning).toBe("ab");
    expect(state.segments[0]?.reasoningSince).toBe(42);
  });

  test("stopping or a dropped stream settles the turn and stops the clock", () => {
    const thinking = play([
      [start, 0],
      [reasoning("a"), 1_000],
    ]);
    const stopped = settleInterruptedStream(thinking, "done", 4_000);
    expect(stopped.status).toBe("done");
    expect(stopped.segments[0]?.reasoningSince).toBeNull();
    expect(stopped.segments[0]?.reasoningMs).toBe(3_000);
    expect(settleInterruptedStream(thinking, "failed", 4_000).status).toBe("failed");
  });
});
