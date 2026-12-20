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
  settleInterruptedStream,
  type ChatStreamView,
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

function play(
  seed: ChatStreamView,
  events: readonly AgentStreamEvent[],
): ChatStreamView {
  return events.reduce(applyStreamEvent, seed);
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

describe("provider retries", () => {
  const provider = {
    category: "provider_overloaded",
    status_code: 503,
    message: "Server Overloaded",
  };
  const retry: AgentStreamEvent = {
    type: "step_retry",
    data: {
      reason: "provider_overloaded",
      kind: "reconnect",
      retry: 1,
      max_retries: 3,
      delay_s: 1,
      discarded: true,
      provider,
    },
  };

  test("a discarded attempt clears the step's partial output and shows the retry", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = play(seed, [start, reasoning("think"), text("Half an ans"), retry]);
    expect(state.segments.at(-1)?.text).toBe("");
    expect(state.segments.at(-1)?.reasoning).toBe("");
    expect(state.retrying).toEqual({
      reason: "provider_overloaded",
      kind: "reconnect",
      retry: 1,
      maxRetries: 3,
      provider,
    });
  });

  test("a continued answer keeps its cut-off text", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = play(seed, [
      start,
      text("The first half of a long answer"),
      {
        type: "step_retry",
        data: {
          reason: "output_limit",
          kind: "continue",
          retry: 1,
          max_retries: 1,
          delay_s: 0,
          discarded: false,
          provider: null,
        },
      },
    ]);
    expect(state.segments.at(-1)?.text).toBe("The first half of a long answer");
    expect(state.retrying?.kind).toBe("continue");
    const continued = play(state, [start, text("and the rest.")]);
    expect(continued.segments.map((segment) => segment.text)).toEqual([
      "The first half of a long answer",
      "and the rest.",
    ]);
    expect(continued.retrying ?? null).toBeNull();
  });

  test("an escalation retry that discards the attempt clears its partial text", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = play(seed, [
      start,
      text("A refused half"),
      {
        type: "step_retry",
        data: {
          reason: "provider_invalid_request",
          kind: "reconnect",
          retry: 1,
          max_retries: 1,
          delay_s: 0,
          discarded: true,
          provider: null,
        },
      },
      start,
      text("The escalated model's answer."),
    ]);
    expect(state.assistantText).toBe("The escalated model's answer.");
  });

  test("a stored failed attempt stays on its step and the retry gets a new step", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = play(seed, [
      start,
      reasoning("thinking until the budget ran out"),
      {
        type: "step_failed",
        data: {
          entry_id: 41,
          code: "output_limit",
          detail: "The output limit was reached before an answer.",
          provider: { category: "output_limit", finish_reason: "length" },
          recovery: "compaction",
        },
      },
      {
        type: "step_retry",
        data: {
          reason: "output_limit",
          kind: "compaction",
          retry: 1,
          max_retries: 1,
          delay_s: 0,
          discarded: true,
          provider: null,
        },
      },
      start,
      text("The answer."),
    ]);
    expect(state.segments).toHaveLength(2);
    expect(state.segments[0]?.failure).toEqual({
      entryId: 41,
      code: "output_limit",
      detail: "The output limit was reached before an answer.",
      provider: { category: "output_limit", finish_reason: "length" },
      recovery: "compaction",
    });
    expect(state.segments[0]?.reasoningSince).toBeNull();
    expect(state.segments[1]?.text).toBe("The answer.");
    expect(state.segments[1]?.failure ?? null).toBeNull();
  });

  test("new output after a retry clears the retry and keeps only the new answer", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = play(seed, [start, text("Half"), retry, text("A whole answer.")]);
    expect(state.retrying ?? null).toBeNull();
    expect(state.segments.at(-1)?.text).toBe("A whole answer.");
  });

  test("an error keeps the provider details and ends the retry", () => {
    const seed = createStreamView(1, "hi", [], null);
    const state = play(seed, [
      start,
      retry,
      {
        type: "error",
        data: {
          code: "provider_overloaded",
          detail: "The provider is overloaded.",
          provider,
        },
      },
    ]);
    expect(state.status).toBe("failed");
    expect(state.retrying ?? null).toBeNull();
    expect(state.error?.provider).toEqual(provider);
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

  test("a program's call waits under its run_code card and resumes there", () => {
    const program: AgentStreamEvent = {
      type: "tool_start",
      data: { entry_id: null, tool_call_id: "rc1", name: "run_code", arguments: {} },
    };
    const lookup: AgentStreamEvent = {
      type: "tool_end",
      data: {
        entry_id: 5,
        tool_call_id: "rc1#1",
        name: "search_tools",
        status: "ok",
        resource: null,
        data: null,
        duration_ms: 3,
        error_code: null,
        parent_tool_call_id: "rc1",
      },
    };
    const approval = {
      type: "approval_required",
      data: {
        approval_id: 9,
        conversation_id: 1,
        run_id: 7,
        tool_call_id: "rc1#2",
        tool_name: "save_memory",
        status: "pending",
        preview: null,
        requested_at: "2026-12-20T00:00:00Z",
      },
    } as unknown as AgentStreamEvent;
    const paused = [start, program, lookup, approval].reduce(
      applyStreamEvent,
      createStreamView(1, "", [], null),
    );
    expect(paused.status).toBe("waiting");
    const waiting = paused.toolCalls.find((tool) => tool.id === "rc1#2");
    expect(waiting?.status).toBe("awaiting approval");
    expect(waiting?.parentId).toBe("rc1");

    const resumed = seedResolvedApproval(paused, {
      ...approved,
      callId: "rc1#2",
    });
    const tool = resumed.toolCalls.find((item) => item.id === "rc1#2");
    expect(tool?.status).toBe("running");
    expect(tool?.parentId).toBe("rc1");
    expect(resumed.toolCalls.filter((item) => item.id === "rc1#2")).toHaveLength(1);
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
    expect(state.compactions).toMatchObject([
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

  });

  test("a cancelled run stopped the compaction; a failed run or an error ended it", () => {
    const seed = createStreamView(1, "hi", [], null);
    const runEnd = (status: string): AgentStreamEvent => ({
      type: "run_end",
      data: { run_id: 1, status },
    });
    const stopped = [compactionStart, start, runEnd("cancelled")].reduce(
      applyStreamEvent,
      seed,
    );
    expect(stopped.compactions?.[0]?.status).toBe("stopped");
    expect(stopped.compactions?.[0]?.fallbackReason).toBeNull();

    const failed = [compactionStart, start, runEnd("failed")].reduce(
      applyStreamEvent,
      seed,
    );
    expect(failed.compactions?.[0]?.status).toBe("ended");

    const errored = play(seed, [
      compactionStart,
      start,
      { type: "error", data: { code: "provider_error", detail: "boom" } },
    ]);
    expect(errored.compactions?.[0]?.status).toBe("ended");
  });

  test("the server's stopped status means nothing changed", () => {
    const seed = createStreamView(1, "hi", [], null);
    const stoppedEnd: AgentStreamEvent = {
      type: "compaction_end",
      data: {
        compaction_run_id: "run-a",
        entry_id: null,
        status: "stopped",
        fallback_reason: null,
      },
    };
    const state = [compactionStart, start, stoppedEnd].reduce(applyStreamEvent, seed);
    expect(state.compactions?.[0]).toMatchObject({
      runId: "run-a",
      auto: true,
      status: "stopped",
      fallbackReason: null,
      entryId: null,
    });
  });

  test("the server's ended status reads as ended before finishing", () => {
    const seed = createStreamView(1, "hi", [], null);
    const endedEnd: AgentStreamEvent = {
      type: "compaction_end",
      data: {
        compaction_run_id: "run-a",
        entry_id: null,
        status: "ended",
        fallback_reason: null,
      },
    };
    const state = [compactionStart, start, endedEnd].reduce(applyStreamEvent, seed);
    expect(state.compactions?.[0]?.status).toBe("ended");
  });

  test("a compaction still open when the stream closes keeps running until it settles", () => {
    const seed = createStreamView(1, "hi", [], null);
    const open = [compactionStart, start, text("Open threads")].reduce(
      applyStreamEvent,
      seed,
    );
    expect(open.compactions?.[0]?.status).toBe("running");
    // The reader pressed Stop: the fetch was aborted.
    expect(
      settleInterruptedStream(open, "done").compactions?.[0]?.status,
    ).toBe("stopped");
    // The connection dropped: the turn ended before it finished.
    expect(
      settleInterruptedStream(open, "failed").compactions?.[0]?.status,
    ).toBe("ended");
  });

  test("a compaction step's usage and finish status never reach the answer header", () => {
    const seed = createStreamView(1, "hi", [], null);
    const end = (finish: string, total: number): AgentStreamEvent => ({
      type: "message_end",
      data: { entry_id: null, usage: { total_tokens: total }, finish_reason: finish },
    });
    const answered = [start, text("First."), end("tool_calls", 40)].reduce(
      applyStreamEvent,
      seed,
    );
    const compacted = [
      compactionStart,
      start,
      text("The handoff note."),
      end("stop", 900),
    ].reduce(applyStreamEvent, answered);
    expect(compacted.finishReason).toBe("tool_calls");
    expect(compacted.usage).toEqual({ total_tokens: 40 });

    const next = [compactionEnd, start, text("The answer."), end("stop", 70)].reduce(
      applyStreamEvent,
      compacted,
    );
    expect(next.finishReason).toBe("stop");
    expect(next.usage).toEqual({ total_tokens: 70 });
  });
});

describe("manual compaction stream", () => {
  test("carries its purpose and streams the turn into the compaction", () => {
    const seed = createStreamView(4, "", [], null, "compaction");
    expect(seed.purpose).toBe("compaction");
    const state = play(seed, [
      {
        type: "run_start",
        data: {
          run_id: 12,
          user_entry_id: 30,
          page_context_entry_id: null,
          page_context_attached: false,
          resumed: false,
          purpose: "compaction",
        },
      },
      {
        type: "compaction_start",
        data: { compaction_run_id: "run-m", reason: "manual", auto: false },
      },
      start,
      toolStart("note"),
      start,
      text("## Goal"),
      {
        type: "compaction_end",
        data: {
          compaction_run_id: "run-m",
          entry_id: 33,
          status: "agent_summary",
          fallback_reason: null,
        },
      },
      { type: "run_end", data: { run_id: 12, status: "completed" } },
    ]);
    expect(state.purpose).toBe("compaction");
    expect(state.runId).toBe(12);
    expect(state.status).toBe("done");
    expect(state.assistantText).toBe("");
    expect(state.segments.every((segment) => segment.compactionRunId === "run-m")).toBe(
      true,
    );
    expect(state.compactions).toMatchObject([
      { runId: "run-m", auto: false, status: "done", fallbackReason: null, entryId: 33 },
    ]);
  });

  test("a stream without a model turn records the code-built boundary", () => {
    const seed = createStreamView(4, "", [], null, "compaction");
    const state = play(seed, [
      {
        type: "compaction_start",
        data: { compaction_run_id: null, reason: "manual", auto: false },
      },
      {
        type: "compaction_end",
        data: {
          compaction_run_id: null,
          entry_id: 40,
          status: "fallback",
          fallback_reason: "nothing_to_summarize",
        },
      },
    ]);
    expect(state.runId).toBeNull();
    expect(state.compactions).toMatchObject([
      {
        runId: null,
        auto: false,
        status: "failed",
        fallbackReason: "nothing_to_summarize",
        entryId: 40,
      },
    ]);
  });
});

describe("compaction progress", () => {
  function progress(
    runId: string,
    phase: "working" | "writing_note" | "saving",
    attempt: number,
    step: number | null,
    extra: Partial<{
      retry_reason: string | null;
      fallback: boolean;
      fallback_reason: string | null;
    }> = {},
  ): AgentStreamEvent {
    return {
      type: "compaction_progress",
      data: {
        compaction_run_id: runId,
        phase,
        attempt,
        max_attempts: 2,
        step,
        max_tool_steps: 4,
        tools_offered: phase === "working",
        remaining_s: 290,
        retry_reason: extra.retry_reason ?? null,
        fallback: extra.fallback ?? false,
        fallback_reason: extra.fallback_reason ?? null,
      },
    };
  }
  const begin: AgentStreamEvent = {
    type: "compaction_start",
    data: { compaction_run_id: "run-p", reason: "auto_context_threshold", auto: true },
  };

  test("times the turn and keeps the newest progress", () => {
    let state = createStreamView(1, "hi", [], null);
    state = applyStreamEventAt(state, begin, 1_000);
    expect(state.compactions?.[0]?.startedAt).toBe(1_000);
    expect(state.compactions?.[0]?.progress).toBeNull();
    state = applyStreamEventAt(state, progress("run-p", "working", 1, 1), 1_100);
    state = applyStreamEventAt(state, start, 1_100);
    state = applyStreamEventAt(state, toolStart("mem"), 1_200);
    state = applyStreamEventAt(state, progress("run-p", "working", 1, 2), 1_300);
    expect(state.compactions?.[0]?.progress).toEqual({
      phase: "working",
      attempt: 1,
      maxAttempts: 2,
      step: 2,
      maxToolSteps: 4,
      toolsOffered: true,
      retryReason: null,
      fallback: false,
      fallbackReason: null,
    });
    state = applyStreamEventAt(
      state,
      progress("run-p", "saving", 2, null, { fallback: true, fallback_reason: "empty" }),
      1_400,
    );
    expect(state.compactions?.[0]?.progress?.phase).toBe("saving");
    expect(state.compactions?.[0]?.progress?.fallback).toBe(true);
    state = applyStreamEventAt(
      state,
      {
        type: "compaction_end",
        data: {
          compaction_run_id: "run-p",
          entry_id: 9,
          status: "fallback",
          fallback_reason: "empty",
        },
      },
      4_000,
    );
    expect(state.compactions?.[0]?.status).toBe("failed");
    expect(state.compactions?.[0]?.endedAt).toBe(4_000);
  });

  test("progress for another or a settled turn changes nothing", () => {
    const seed = createStreamView(1, "hi", [], null);
    const started = applyStreamEventAt(seed, begin, 1_000);
    const other = applyStreamEventAt(started, progress("run-x", "working", 1, 1), 1_100);
    expect(other.compactions?.[0]?.progress).toBeNull();
    const stopped = applyStreamEventAt(
      started,
      { type: "run_end", data: { run_id: 1, status: "cancelled" } },
      2_000,
    );
    expect(stopped.compactions?.[0]).toMatchObject({ status: "stopped", endedAt: 2_000 });
    const late = applyStreamEventAt(stopped, progress("run-p", "saving", 1, null), 2_100);
    expect(late.compactions?.[0]?.progress).toBeNull();
  });

  test("progress is a structural event and clears a retry notice", () => {
    expect(isDeltaEvent(progress("run-p", "working", 1, 1))).toBe(false);
    const seed = createStreamView(1, "hi", [], null);
    const retrying = play(seed, [
      begin,
      start,
      {
        type: "step_retry",
        data: {
          reason: "server_error",
          kind: "reconnect",
          retry: 1,
          max_retries: 3,
          delay_s: 1,
          discarded: false,
          provider: null,
        },
      },
    ]);
    expect(retrying.retrying).not.toBeNull();
    const next = applyStreamEvent(retrying, progress("run-p", "writing_note", 2, 1));
    expect(next.retrying ?? null).toBeNull();
  });
});

describe("run_code program calls", () => {
  test("land in the step of their run_code call with its id as parent", () => {
    const view = play(createStreamView(1, "", [], null), [
      start,
      text("Let me look."),
      {
        type: "tool_start",
        data: { entry_id: null, tool_call_id: "rc1", name: "run_code", arguments: {} },
      },
      start,
      text("Another step."),
      {
        type: "tool_start",
        data: {
          entry_id: 9,
          tool_call_id: "rc1#1",
          parent_tool_call_id: "rc1",
          name: "read_file",
          arguments: {},
        },
      },
    ]);
    const first = view.segments[0];
    expect(first.toolCalls.map((tool) => tool.id)).toEqual(["rc1", "rc1#1"]);
    expect(first.toolCalls[1].parentId).toBe("rc1");
    expect(view.segments[1].toolCalls).toEqual([]);
  });
});

function argDelta(
  callIndex: number,
  delta: string,
  name: string | null = null,
): AgentStreamEvent {
  return {
    type: "tool_call_delta",
    data: { call_index: callIndex, name, arguments_delta: delta },
  };
}

function modelToolStart(
  id: string,
  name: string,
  args: Record<string, unknown>,
  position?: number,
): AgentStreamEvent {
  return {
    type: "tool_start",
    data: {
      entry_id: null,
      tool_call_id: id,
      name,
      arguments: args,
      ...(position === undefined ? {} : { parallel_index: position }),
    },
  };
}

function drafts(state: ChatStreamView): unknown[] {
  return (state.segments.at(-1)?.toolDrafts ?? []).map((draft) => ({
    index: draft.callIndex,
    name: draft.name,
    text: draft.argumentsText,
  }));
}

describe("tool call drafts", () => {
  const seed = createStreamView(1, "hi", [], null);

  test("fragments accumulate per call index, in call order", () => {
    const state = play(seed, [
      start,
      text("Let me check."),
      argDelta(1, '{"query"', "search_knowledge"),
      argDelta(0, '{"code": "pri', "run_code"),
      argDelta(0, 'nt(1)"}'),
      argDelta(1, ': "tea"}'),
    ]);
    expect(drafts(state)).toEqual([
      { index: 0, name: "run_code", text: '{"code": "print(1)"}' },
      { index: 1, name: "search_knowledge", text: '{"query": "tea"}' },
    ]);
    // Drafts are display only: no tool call exists yet.
    expect(state.toolCalls).toEqual([]);
    expect(state.segments).toHaveLength(1);
  });

  test("a later name fills a draft that started unnamed", () => {
    const state = play(seed, [start, argDelta(0, "{"), argDelta(0, '"code"', "run_code")]);
    expect(drafts(state)).toEqual([{ index: 0, name: "run_code", text: '{"code"' }]);
  });

  test("a call's fragment closes the step's thinking span", () => {
    const state = [start, reasoning("plan")].reduce(
      (current, event) => applyStreamEventAt(current, event, 100),
      seed,
    );
    const after = applyStreamEventAt(state, argDelta(0, "{", "run_code"), 400);
    expect(after.segments[0]?.reasoningSince).toBeNull();
    expect(after.segments[0]?.reasoningMs).toBe(300);
  });

  test("each real tool_start replaces its own draft in the same transition", () => {
    const streamed = play(seed, [
      start,
      argDelta(0, '{"code": "a"}', "run_code"),
      argDelta(1, '{"code": "b"}', "run_code"),
      {
        type: "message_end",
        data: { entry_id: 5, usage: {}, finish_reason: "tool_calls" },
      },
    ]);
    // message_end keeps the drafts until the calls start.
    expect(drafts(streamed)).toHaveLength(2);
    const first = applyStreamEvent(
      streamed,
      modelToolStart("call-a", "run_code", { code: "a" }, 0),
    );
    expect(first.segments[0]?.toolCalls.map((tool) => tool.id)).toEqual(["call-a"]);
    expect(drafts(first)).toEqual([{ index: 1, name: "run_code", text: '{"code": "b"}' }]);
    const second = applyStreamEvent(
      first,
      modelToolStart("call-b", "run_code", { code: "b" }, 1),
    );
    expect(second.segments[0]?.toolCalls.map((tool) => tool.id)).toEqual([
      "call-a",
      "call-b",
    ]);
    expect(drafts(second)).toEqual([]);
  });

  test("without a position, tool_start replaces the earliest draft", () => {
    const state = play(seed, [
      start,
      argDelta(0, "{", "run_code"),
      argDelta(1, "{", "run_code"),
      modelToolStart("call-a", "run_code", {}),
    ]);
    expect(drafts(state)).toEqual([{ index: 1, name: "run_code", text: "{" }]);
  });

  test("a position without a draft leaves the other drafts alone", () => {
    const state = play(seed, [
      start,
      argDelta(1, "{", "run_code"),
      modelToolStart("call-a", "search_knowledge", {}, 0),
    ]);
    expect(drafts(state)).toEqual([{ index: 1, name: "run_code", text: "{" }]);
  });

  test("a program's own call never consumes a draft", () => {
    const state = play(seed, [
      start,
      argDelta(0, '{"code": "x"}', "run_code"),
      argDelta(1, '{"code": "y', "run_code"),
      modelToolStart("call-a", "run_code", { code: "x" }, 0),
      {
        type: "tool_start",
        data: {
          entry_id: null,
          tool_call_id: "call-a#1",
          parent_tool_call_id: "call-a",
          name: "search_knowledge",
          arguments: {},
        },
      },
    ]);
    expect(drafts(state)).toEqual([{ index: 1, name: "run_code", text: '{"code": "y' }]);
  });

  test("a discarded retry drops the step's drafts; a continued one keeps them", () => {
    const streamed = play(seed, [start, argDelta(0, '{"code": "x', "run_code")]);
    const retry = (discarded: boolean): AgentStreamEvent => ({
      type: "step_retry",
      data: {
        reason: "provider_error",
        kind: discarded ? "reconnect" : "continue",
        retry: 1,
        max_retries: 2,
        delay_s: 0,
        discarded,
        provider: null,
      },
    });
    expect(drafts(applyStreamEvent(streamed, retry(true)))).toEqual([]);
    expect(drafts(applyStreamEvent(streamed, retry(false)))).toHaveLength(1);
    // The retried attempt streams its own call from scratch.
    const again = play(applyStreamEvent(streamed, retry(true)), [
      argDelta(0, '{"code": "z"}', "run_code"),
    ]);
    expect(drafts(again)).toEqual([{ index: 0, name: "run_code", text: '{"code": "z"}' }]);
    expect(again.retrying).toBeNull();
  });

  test("a stale draft is dropped when the next step starts", () => {
    const state = play(seed, [start, argDelta(0, "{", "run_code"), start, text("next")]);
    expect(state.segments.every((segment) => (segment.toolDrafts ?? []).length === 0)).toBe(
      true,
    );
  });

  test("the run's end, an error, or a failed attempt drops every draft", () => {
    const streamed = play(seed, [start, argDelta(0, "{", "run_code")]);
    const ended = applyStreamEvent(streamed, {
      type: "run_end",
      data: { run_id: 1, status: "failed" },
    });
    expect(drafts(ended)).toEqual([]);
    const failed = applyStreamEvent(streamed, {
      type: "error",
      data: { code: "provider_error", detail: "x" },
    });
    expect(drafts(failed)).toEqual([]);
    const stepFailed = applyStreamEvent(streamed, {
      type: "step_failed",
      data: {
        entry_id: 3,
        code: "provider_error",
        detail: "x",
        provider: null,
        recovery: "retry",
      },
    });
    expect(drafts(stepFailed)).toEqual([]);
    expect(drafts(settleInterruptedStream(streamed, "failed"))).toEqual([]);
  });

  test("fragments are buffered and merged per call", () => {
    expect(isDeltaEvent(argDelta(0, "{"))).toBe(true);
    const merged = coalesceDeltas([
      argDelta(0, '{"co', "run_code"),
      argDelta(0, 'de": '),
      argDelta(1, "{"),
      argDelta(0, '"x'),
    ]);
    expect(merged).toEqual([
      argDelta(0, '{"code": ', "run_code"),
      argDelta(1, "{"),
      argDelta(0, '"x'),
    ]);
    const events = [start, argDelta(0, '{"code": "a', "run_code"), argDelta(0, 'b"}')];
    expect(drafts(applyStreamEvents(seed, events, 1))).toEqual(
      drafts(events.reduce((state, event) => applyStreamEventAt(state, event, 1), seed)),
    );
  });
});
