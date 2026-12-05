// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentStreamEvent } from "../../../apis/agent-stream";
import {
  applyStreamEvent,
  applyStreamEventAt,
  applyStreamEvents,
  coalesceDeltas,
  createStreamView,
  isDeltaEvent,
  seedResolvedApproval,
} from "./stream-reducer";

const start: AgentStreamEvent = {
  type: "message_start",
  data: { entry_id: null, kind: "pi.message", role: "assistant" },
};

function text(delta: string): AgentStreamEvent {
  return { type: "message_delta", data: { entry_id: null, delta } };
}

function reasoning(delta: string): AgentStreamEvent {
  return { type: "reasoning_delta", data: { entry_id: null, delta } };
}

function toolStart(id: string): AgentStreamEvent {
  return {
    type: "tool_start",
    data: { entry_id: null, tool_call_id: id, name: "search_knowledge", arguments: {} },
  };
}

describe("stream reducer", () => {
  test("keeps earlier prose when a second step starts", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = [start, text("one"), toolStart("a"), start, text("two")].reduce(
      applyStreamEvent,
      seed,
    );
    expect(state.segments.map((segment) => segment.text)).toEqual(["one", "two"]);
    expect(state.segments[0]?.toolCalls.map((tool) => tool.id)).toEqual(["a"]);
    expect(state.assistantText).toBe("one\n\ntwo");
  });

  test("batched application matches event-by-event application", () => {
    const events = [
      start,
      reasoning("th"),
      reasoning("ink"),
      text("He"),
      text("llo"),
      toolStart("a"),
      start,
      text("Bye"),
    ];
    const seed = createStreamView(1, "hi", [], null);
    const oneByOne = events.reduce(
      (state, event) => applyStreamEventAt(state, event, 5),
      seed,
    );
    const batched = applyStreamEvents(seed, events, 5);
    expect(batched.segments).toEqual(oneByOne.segments);
    expect(batched.assistantText).toBe(oneByOne.assistantText);
  });

  test("maps run_end statuses", () => {
    const seed = createStreamView(1, "hi", [], null);
    const done = applyStreamEvent(seed, {
      type: "run_end",
      data: { run_id: 3, status: "cancelled" },
    });
    expect(done.status).toBe("done");
    const failed = applyStreamEvent(seed, {
      type: "run_end",
      data: { run_id: 3, status: "failed" },
    });
    expect(failed.status).toBe("failed");
  });
});

describe("delta coalescing", () => {
  test("merges only adjacent deltas of one kind", () => {
    const merged = coalesceDeltas([
      text("a"),
      text("b"),
      reasoning("x"),
      reasoning("y"),
      text("c"),
      toolStart("t"),
      text("d"),
    ]);
    expect(merged.map((event) => event.type)).toEqual([
      "message_delta",
      "reasoning_delta",
      "message_delta",
      "tool_start",
      "message_delta",
    ]);
    const first = merged[0];
    expect(first?.type === "message_delta" ? first.data.delta : null).toBe("ab");
  });

  test("identifies token-sized events", () => {
    expect(isDeltaEvent(text("a"))).toBe(true);
    expect(isDeltaEvent(reasoning("a"))).toBe(true);
    expect(isDeltaEvent(start)).toBe(false);
  });
});

describe("resolved approval seed", () => {
  const approved = {
    runId: 7,
    callId: "call-mem",
    name: "save_memory",
    arguments: { content: "Grandma's recipe uses rice wine." },
    decision: "approve" as const,
  };

  function toolEnd(status: string, errorCode: string | null): AgentStreamEvent {
    return {
      type: "tool_end",
      data: {
        entry_id: 42,
        tool_call_id: "call-mem",
        name: "save_memory",
        status,
        resource: null,
        data: null,
        duration_ms: 12,
        error_code: errorCode,
      },
    };
  }

  test("shows an approved write as a pending step before any event", () => {
    const state = seedResolvedApproval(createStreamView(1, "", [], null), approved);
    expect(state.runId).toBe(7);
    expect(state.segments).toHaveLength(1);
    const tool = state.segments[0]?.toolCalls[0];
    expect(tool?.id).toBe("call-mem");
    expect(tool?.status).toBe("running");
    expect(tool?.arguments).toEqual(approved.arguments);
  });

  test("settles the seeded step in place and keeps resumed steps after it", () => {
    const seeded = seedResolvedApproval(createStreamView(1, "", [], null), approved);
    const state = [toolEnd("error", "tool_execution_failed"), start, text("next")].reduce(
      applyStreamEvent,
      seeded,
    );
    expect(state.segments).toHaveLength(2);
    const tool = state.segments[0]?.toolCalls[0];
    expect(tool?.status).toBe("error");
    expect(tool?.errorCode).toBe("tool_execution_failed");
    expect(tool?.arguments).toEqual(approved.arguments);
    expect(state.toolCalls).toHaveLength(1);
    expect(state.segments[1]?.text).toBe("next");
  });

  test("a rejection seeds only the run id", () => {
    const state = seedResolvedApproval(createStreamView(1, "", [], null), {
      ...approved,
      decision: "reject",
    });
    expect(state.runId).toBe(7);
    expect(state.segments).toHaveLength(0);
    expect(state.toolCalls).toHaveLength(0);
  });
});

describe("compaction turn in the live stream", () => {
  const compactionStart: AgentStreamEvent = {
    type: "compaction_start",
    data: { compaction_run_id: "run-a", reason: "auto_context_threshold", auto: true },
  };
  const compactionEnd: AgentStreamEvent = {
    type: "compaction_end",
    data: {
      compaction_run_id: "run-a",
      entry_id: 9,
      status: "agent_summary",
      fallback_reason: null,
    },
  };

  test("tags its steps and keeps the handoff out of the answer text", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = [
      compactionStart,
      start,
      toolStart("m"),
      start,
      text("The handoff note."),
      compactionEnd,
      start,
      text("The answer."),
    ].reduce(applyStreamEvent, seed);
    expect(state.segments.map((segment) => segment.compactionRunId ?? null)).toEqual([
      "run-a",
      "run-a",
      null,
    ]);
    expect(state.assistantText).toBe("The answer.");
    expect(state.compactions).toEqual([
      { runId: "run-a", auto: true, status: "done", fallbackReason: null, entryId: 9 },
    ]);
  });

  test("a fallback ends failed, and a run that ends mid-compaction was stopped", () => {
    const seed = createStreamView(1, "hi", [], null);
    const fallbackEnd: AgentStreamEvent = {
      type: "compaction_end",
      data: {
        compaction_run_id: "run-a",
        entry_id: 9,
        status: "fallback",
        fallback_reason: "timeout",
      },
    };
    const fellBack = [compactionStart, fallbackEnd].reduce(applyStreamEvent, seed);
    expect(fellBack.compactions?.[0]?.status).toBe("failed");
    expect(fellBack.compactions?.[0]?.fallbackReason).toBe("timeout");

    const runEnd: AgentStreamEvent = {
      type: "run_end",
      data: { run_id: 1, status: "cancelled" },
    };
    const stopped = [compactionStart, start, runEnd].reduce(applyStreamEvent, seed);
    expect(stopped.compactions?.[0]?.status).toBe("failed");
    expect(stopped.compactions?.[0]?.fallbackReason).toBe("stopped");
  });
});
