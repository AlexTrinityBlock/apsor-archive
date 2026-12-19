// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { expect, test } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import {
  buildTimeline,
  hasUnsettledCompaction,
  toolResultRows,
  type TimelineItem,
} from "./timeline";

interface Call {
  readonly id: string;
  readonly name: string;
}

/** A persisted assistant entry carrying one text step and its tool calls. */
function assistant(
  id: number,
  text: string,
  calls: readonly Call[] = [],
): AgentEntrySchema {
  return {
    by_run_id: 1,
    speaker: null,
    tool_status: null,
    commit_seq: id,
    conversation_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    data: { step: id },
    edits: null,
    head_entry_id: null,
    id,
    kind: "pi.assistant",
    model: [
      {
        role: "assistant",
        content: text,
        tool_calls: calls.map((call) => ({
          id: call.id,
          type: "function",
          function: { name: call.name, arguments: "{}" },
        })),
      },
    ],
  };
}

/** A persisted tool result, including its structured preview payload. */
function toolResult(id: number, callId: string): AgentEntrySchema {
  return {
    by_run_id: 1,
    speaker: null,
    tool_status: null,
    commit_seq: id,
    conversation_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    data: {
      tool: "web_search",
      status: "ok",
      arguments: { query: "archive" },
      duration_ms: 12,
    },
    edits: null,
    head_entry_id: null,
    id,
    kind: "pi.tool-result",
    model: [{ role: "tool", tool_call_id: callId, content: "<tool_result />" }],
  };
}

function boundary(id: number, kind: "pi.compaction" | "pi.reset"): AgentEntrySchema {
  return {
    by_run_id: 1,
    speaker: null,
    tool_status: null,
    commit_seq: id,
    conversation_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    data: { reason: "manual" },
    edits: null,
    head_entry_id: null,
    id,
    kind,
    model: null,
  };
}

/** The entry of a plain timeline item; fails the test for any other kind. */
function entryOf(item: TimelineItem): AgentEntrySchema {
  if (item.kind !== "entry") {
    throw new Error(`expected a plain entry, got ${item.kind}`);
  }
  return item.entry;
}

/** Tag an entry as part of one compaction turn. */
function inRun(
  entry: AgentEntrySchema,
  runId: string,
  extra: Record<string, unknown> = {},
): AgentEntrySchema {
  const data =
    entry.data !== null && typeof entry.data === "object" && !Array.isArray(entry.data)
      ? entry.data
      : {};
  return { ...entry, data: { ...data, compaction_run_id: runId, ...extra } };
}

function request(id: number): AgentEntrySchema {
  return {
    ...boundary(id, "pi.compaction"),
    kind: "pi.compaction-request",
    model: [{ role: "user", content: "<compaction_request>…</compaction_request>" }],
  };
}

test("assistant prose, tool result, and the next assistant prose stay in order", () => {
  const timeline = buildTimeline([
    assistant(1, "First pass.", [{ id: "call-1", name: "web_search" }]),
    toolResult(2, "call-1"),
    assistant(3, "Second pass."),
  ]);

  expect(timeline.map((item) => item.kind)).toEqual([
    "assistant",
    "assistant",
  ]);
  const first = timeline[0];
  const second = timeline[1];
  expect(first.kind).toBe("assistant");
  expect(second.kind).toBe("assistant");
  if (first.kind !== "assistant" || second.kind !== "assistant") {
    return;
  }
  expect(first.text).toBe("First pass.");
  expect(first.results.map((result) => result.entry.id)).toEqual([2]);
  expect(first.step).toBe(1);
  expect(second.text).toBe("Second pass.");
  expect(second.results).toHaveLength(0);
  expect(second.step).toBe(3);
});

test("multiple tool results after one assistant step are all kept", () => {
  const timeline = buildTimeline([
    assistant(1, "Collect both.", [
      { id: "call-1", name: "web_search" },
      { id: "call-2", name: "web_fetch" },
    ]),
    toolResult(2, "call-1"),
    toolResult(3, "call-2"),
  ]);

  expect(timeline).toHaveLength(1);
  const step = timeline[0];
  expect(step.kind).toBe("assistant");
  if (step.kind !== "assistant") {
    return;
  }
  expect(step.results.map((result) => result.entry.id)).toEqual([2, 3]);
  expect(step.results.map((result) => result.call?.name)).toEqual([
    "web_search",
    "web_fetch",
  ]);
});

test("a tool result with no matching call is not dropped", () => {
  const timeline = buildTimeline([
    assistant(1, "Only prose."),
    toolResult(2, "missing-call"),
    toolResult(3, "another-missing-call"),
  ]);

  const step = timeline[0];
  expect(step.kind).toBe("assistant");
  if (step.kind !== "assistant") {
    return;
  }
  expect(step.results.map((result) => result.entry.id)).toEqual([2, 3]);
  expect(step.results.map((result) => result.call)).toEqual([null, null]);

  const orphan = buildTimeline([toolResult(4, "orphan-call")]);
  expect(orphan).toHaveLength(1);
  expect(orphan[0].kind).toBe("entry");
  expect(entryOf(orphan[0]).id).toBe(4);
});

test("a compaction or reset boundary is not merged into a tool group", () => {
  for (const kind of ["pi.compaction", "pi.reset"] as const) {
    const timeline = buildTimeline([
      assistant(1, "Before the boundary.", [
        { id: "call-1", name: "web_search" },
      ]),
      boundary(2, kind),
      toolResult(3, "call-1"),
    ]);

    expect(timeline.map((item) => item.kind)).toEqual([
      "assistant",
      "entry",
      "entry",
    ]);
    const step = timeline[0];
    expect(step.kind).toBe("assistant");
    if (step.kind !== "assistant") {
      continue;
    }
    expect(step.results).toHaveLength(0);
    expect(entryOf(timeline[1]).kind).toBe(kind);
    expect(entryOf(timeline[2]).id).toBe(3);
  }
});

test("empty assistant steps do not produce empty bubbles", () => {
  const timeline = buildTimeline([
    assistant(1, "   "),
    assistant(2, "A real answer."),
  ]);

  expect(timeline).toHaveLength(1);
  const step = timeline[0];
  expect(step.kind).toBe("assistant");
  if (step.kind !== "assistant") {
    return;
  }
  expect(step.entry.id).toBe(2);
  expect(step.step).toBe(2);
});

test("a compaction turn becomes one item grouped by its run id", () => {
  const notice: AgentEntrySchema = {
    ...boundary(5, "pi.reset"),
    kind: "ui.notice",
  };
  const timeline = buildTimeline([
    assistant(1, "Earlier answer."),
    inRun(request(2), "run-a", { auto: true }),
    inRun(assistant(3, "", [{ id: "call-m", name: "save_memory" }]), "run-a"),
    inRun(toolResult(4, "call-m"), "run-a"),
    // An entry in the middle cannot split the turn.
    notice,
    inRun(assistant(6, "## Goal\n- the handoff"), "run-a", {
      compaction_handoff: true,
    }),
    inRun(boundary(7, "pi.compaction"), "run-a", {
      compaction_status: "agent_summary",
    }),
    assistant(8, "The answer after it."),
  ]);

  expect(timeline.map((item) => item.kind)).toEqual([
    "assistant",
    "compaction",
    "entry",
    "assistant",
  ]);
  const card = timeline[1];
  if (card.kind !== "compaction") {
    throw new Error("expected the compaction card");
  }
  expect(card.runId).toBe("run-a");
  expect(card.requests.map((entry) => entry.id)).toEqual([2]);
  expect(card.steps.map((step) => step.entry.id)).toEqual([3]);
  expect(card.steps[0].results.map((result) => result.entry.id)).toEqual([4]);
  expect(card.handoff?.id).toBe(6);
  expect(card.boundary?.id).toBe(7);
  expect(card.state).toBe("done");
  expect(card.fallbackReason).toBeNull();
  expect(entryOf(timeline[2]).id).toBe(5);
});

test("a fell-back compaction turn is failed with its reason", () => {
  const fellBack = buildTimeline([
    inRun(request(1), "run-b"),
    inRun(boundary(2, "pi.compaction"), "run-b", {
      compaction_status: "fallback",
      fallback_reason: "timeout",
    }),
  ]);
  expect(fellBack).toHaveLength(1);
  const failed = fellBack[0];
  if (failed.kind !== "compaction") {
    throw new Error("expected the compaction card");
  }
  expect(failed.state).toBe("failed");
  expect(failed.fallbackReason).toBe("timeout");
  expect(failed.handoff).toBeNull();
});

/** The compaction card of a one-item timeline; fails for any other shape. */
function onlyCompaction(items: readonly TimelineItem[]) {
  const card = items.find((item) => item.kind === "compaction");
  if (card === undefined || card.kind !== "compaction") {
    throw new Error("expected the compaction card");
  }
  return card;
}

test("a turn without a boundary takes its state from its run's stored status", () => {
  // `request()` entries carry by_run_id 1.
  const turn = [
    inRun(request(3), "run-c"),
    inRun(assistant(4, "", [{ id: "call-n", name: "text_edit" }]), "run-c"),
    inRun(toolResult(5, "call-n"), "run-c"),
  ];
  const running = onlyCompaction(buildTimeline(turn, { "1": "running" }));
  expect(running.boundary).toBeNull();
  expect(running.state).toBe("running");
  expect(running.fallbackReason).toBeNull();

  expect(onlyCompaction(buildTimeline(turn, { "1": "cancelled" })).state).toBe(
    "stopped",
  );
  expect(onlyCompaction(buildTimeline(turn, { "1": "failed" })).state).toBe(
    "ended",
  );
  // A reload that knows nothing about the run never claims the person stopped it.
  const unknown = onlyCompaction(buildTimeline(turn));
  expect(unknown.state).toBe("ended");
  expect(unknown.fallbackReason).toBeNull();
});

test("a boundary decides the state even while the run is still going", () => {
  const card = onlyCompaction(
    buildTimeline(
      [
        inRun(request(1), "run-d"),
        inRun(boundary(2, "pi.compaction"), "run-d", {
          compaction_status: "agent_summary",
        }),
      ],
      { "1": "running" },
    ),
  );
  expect(card.state).toBe("done");
});

test("carried copies of a waiting message and its page context are hidden", () => {
  const user: AgentEntrySchema = {
    ...boundary(1, "pi.reset"),
    kind: "pi.user",
    data: {},
    model: [{ role: "user", content: "What did Mira play?" }],
  };
  const page: AgentEntrySchema = {
    ...boundary(2, "pi.reset"),
    kind: "pi.page-context",
    data: { key: "library" },
  };
  const timeline = buildTimeline([
    user,
    page,
    inRun(request(3), "run-e", { auto: true }),
    inRun(boundary(4, "pi.compaction"), "run-e", {
      compaction_status: "agent_summary",
    }),
    { ...user, id: 5, commit_seq: 5, data: { carried_from_entry_id: 1 } },
    { ...page, id: 6, commit_seq: 6, data: { key: "library", carried_from_entry_id: 2 } },
    assistant(7, "She played the nocturne."),
  ]);
  expect(timeline.map((item) => item.kind)).toEqual([
    "entry",
    "entry",
    "compaction",
    "assistant",
  ]);
  expect(entryOf(timeline[0]).id).toBe(1);
  expect(entryOf(timeline[1]).id).toBe(2);
  const answer = timeline[3];
  if (answer.kind !== "assistant") {
    throw new Error("expected the answer");
  }
  expect(answer.entry.id).toBe(7);
});

test("an older compaction without a run id keeps its own boundary card", () => {
  const timeline = buildTimeline([boundary(1, "pi.compaction")]);
  expect(timeline.map((item) => item.kind)).toEqual(["entry"]);
});

test("polling stops once the compaction turn has its boundary", () => {
  const turn = [inRun(request(10), "run-a"), inRun(boundary(11, "pi.compaction"), "run-x")];
  // The run is still running and no boundary carries run-a yet.
  expect(hasUnsettledCompaction(turn, { "1": "running" })).toBe(true);
  // The boundary exists: the turn is settled while the message run goes on.
  const settled = [...turn, inRun(boundary(12, "pi.compaction"), "run-a")];
  expect(hasUnsettledCompaction(settled, { "1": "running" })).toBe(false);
  // A cancelled run is settled too.
  expect(hasUnsettledCompaction(turn, { "1": "cancelled" })).toBe(false);
});

/** A run_code program's step: never sent to the provider, so its id is data. */
function programStep(
  id: number,
  callId: string,
  parent: string,
  tool = "read_file",
): AgentEntrySchema {
  return {
    ...toolResult(id, callId),
    data: { tool, status: "ok", call_id: callId, parent_call_id: parent },
    model: [],
  };
}

function runCodeResult(id: number, callId: string): AgentEntrySchema {
  const entry = toolResult(id, callId);
  return { ...entry, data: { tool: "run_code", status: "ok", code: "1", output: "" } };
}

test("a run_code result carries its program's steps", () => {
  const items = buildTimeline([
    assistant(1, "", [{ id: "rc1", name: "run_code" }]),
    programStep(2, "rc1#1", "rc1"),
    programStep(3, "rc1#2", "rc1"),
    runCodeResult(4, "rc1"),
  ]);
  const step = items[0];
  if (step.kind !== "assistant") {
    throw new Error("expected an assistant step");
  }
  expect(step.results.map((result) => result.info.callId)).toEqual(["rc1"]);
  expect(step.results[0].call?.name).toBe("run_code");
  expect(step.results[0].nested?.map((result) => result.info.callId)).toEqual([
    "rc1#1",
    "rc1#2",
  ]);
});

test("a paused program's steps stay visible before its result exists", () => {
  const items = buildTimeline([
    assistant(1, "", [{ id: "rc1", name: "run_code" }]),
    programStep(2, "rc1#1", "rc1"),
  ]);
  const step = items[0];
  if (step.kind !== "assistant") {
    throw new Error("expected an assistant step");
  }
  expect(step.results.map((result) => result.info.callId)).toEqual(["rc1#1"]);
  expect(step.results[0].nested).toBeUndefined();
});

test("a program's tool calls follow its card as rows; its lookups do not", () => {
  const items = buildTimeline([
    assistant(1, "", [{ id: "rc1", name: "run_code" }]),
    programStep(2, "rc1#1", "rc1", "search_tools"),
    programStep(3, "rc1#2", "rc1", "get_tools"),
    programStep(4, "rc1#3", "rc1"),
    programStep(5, "rc1#4", "rc1", "web_search"),
    runCodeResult(6, "rc1"),
  ]);
  const step = items[0];
  if (step.kind !== "assistant") {
    throw new Error("expected an assistant step");
  }
  expect(step.results[0].nested?.map((result) => result.info.callId)).toEqual([
    "rc1#1",
    "rc1#2",
    "rc1#3",
    "rc1#4",
  ]);
  expect(toolResultRows(step.results).map((result) => result.info.callId)).toEqual([
    "rc1",
    "rc1#3",
    "rc1#4",
  ]);
});

test("a paused program's lookups wait unseen for its result", () => {
  const items = buildTimeline([
    assistant(1, "", [{ id: "rc1", name: "run_code" }]),
    programStep(2, "rc1#1", "rc1", "get_tools"),
    programStep(3, "rc1#2", "rc1"),
  ]);
  const step = items[0];
  if (step.kind !== "assistant") {
    throw new Error("expected an assistant step");
  }
  expect(toolResultRows(step.results).map((result) => result.info.callId)).toEqual([
    "rc1#2",
  ]);
});
