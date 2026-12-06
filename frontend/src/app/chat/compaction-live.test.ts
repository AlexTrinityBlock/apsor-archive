// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  compactionActivity,
  compactionActivityKey,
  compactionRetry,
  compactionStepPosition,
  liveNoteText,
  splitCompactionSegments,
} from "./compaction-live";
import { emptySegment } from "./hook/reasoning-stream";
import type {
  ChatStreamCompaction,
  ChatStreamCompactionProgress,
  ChatStreamSegment,
  ChatStreamTool,
} from "./hook/stream-reducer";

function tool(name: string, status: string): ChatStreamTool {
  return {
    id: `call-${name}`,
    name,
    arguments: null,
    status,
    resource: null,
    entryId: null,
    data: null,
    durationMs: null,
    errorCode: null,
  };
}

function segment(
  index: number,
  patch: Partial<ChatStreamSegment> = {},
): ChatStreamSegment {
  return { ...emptySegment(index), compactionRunId: "run-a", ...patch };
}

function progress(
  patch: Partial<ChatStreamCompactionProgress> = {},
): ChatStreamCompactionProgress {
  return {
    phase: "working",
    attempt: 1,
    maxAttempts: 2,
    step: 1,
    maxToolSteps: 4,
    toolsOffered: true,
    retryReason: null,
    fallback: false,
    fallbackReason: null,
    ...patch,
  };
}

function compaction(
  value: ChatStreamCompactionProgress | null,
): ChatStreamCompaction {
  return {
    runId: "run-a",
    auto: true,
    status: "running",
    fallbackReason: null,
    entryId: null,
    startedAt: 0,
    endedAt: null,
    progress: value,
  };
}

describe("splitting the live steps", () => {
  test("the newest step without tools holds the note as it streams", () => {
    const toolStep = segment(1, { toolCalls: [tool("save_memory", "ok")] });
    const note = segment(2, { text: "## Goal" });
    const split = splitCompactionSegments([toolStep, note]);
    expect(split.steps).toEqual([toolStep]);
    expect(split.current).toBe(note);
    expect(liveNoteText(split)).toBe("## Goal");
  });

  test("a step with tool calls is a step, never the note", () => {
    const step = segment(1, { text: "Saving first.", toolCalls: [tool("save_memory", "running")] });
    const split = splitCompactionSegments([step]);
    expect(split.steps).toEqual([step]);
    expect(split.current).toBeNull();
    expect(liveNoteText(split)).toBeNull();
  });

  test("an unusable first reply stays as an earlier step when it is asked again", () => {
    const first = segment(1, { text: "ok" });
    const retry = segment(2, { reasoning: "Let me write it properly.", reasoningSince: 5 });
    const split = splitCompactionSegments([first, retry]);
    expect(split.steps).toEqual([first]);
    expect(split.current).toBe(retry);
    expect(liveNoteText(split)).toBeNull();
  });
});

describe("what the agent is doing", () => {
  test("follows the step from reading to thinking, a tool, and the note", () => {
    const live = compaction(progress());
    expect(compactionActivity(live, [])).toEqual({ kind: "reading" });
    expect(compactionActivity(live, [segment(1, { reasoningSince: 10 })])).toEqual({
      kind: "thinking",
    });
    expect(
      compactionActivity(live, [segment(1, { toolCalls: [tool("history_message", "running")] })]),
    ).toEqual({ kind: "tool", tool: "history_message" });
    // Tools settled and the next step has not streamed yet.
    expect(
      compactionActivity(live, [segment(1, { toolCalls: [tool("history_message", "ok")] })]),
    ).toEqual({ kind: "reading" });
    expect(compactionActivity(live, [segment(2, { text: "## Goal" })])).toEqual({
      kind: "writing",
    });
  });

  test("saving names the fallback when the note could not be used", () => {
    const segments = [segment(1, { text: "ok" })];
    expect(
      compactionActivity(compaction(progress({ phase: "saving", step: null })), segments),
    ).toEqual({ kind: "saving", fallback: false });
    expect(
      compactionActivity(
        compaction(progress({ phase: "saving", step: null, fallback: true })),
        segments,
      ),
    ).toEqual({ kind: "saving", fallback: true });
  });

  test("every activity has a label, and an unknown tool a generic one", () => {
    expect(compactionActivityKey({ kind: "tool", tool: "save_memory" })).toBe(
      "chat.compaction.activityMemory",
    );
    expect(compactionActivityKey({ kind: "tool", tool: "web_fetch" })).toBe(
      "chat.compaction.activityTool",
    );
    expect(compactionActivityKey({ kind: "writing" })).toBe(
      "chat.compaction.activityWriting",
    );
    expect(compactionActivityKey({ kind: "saving", fallback: true })).toBe(
      "chat.compaction.activityFallback",
    );
    expect(compactionActivityKey({ kind: "reading" })).toBe(
      "chat.compaction.activityReading",
    );
  });
});

describe("where the turn stands in its budget", () => {
  test("a step that may use tools counts against the tool steps", () => {
    expect(compactionStepPosition(compaction(progress({ step: 3 })), [])).toEqual({
      step: 3,
      max: 4,
    });
  });

  test("the note-only step and saving show no step count", () => {
    expect(
      compactionStepPosition(
        compaction(progress({ phase: "writing_note", step: 5, toolsOffered: false })),
        [],
      ),
    ).toBeNull();
    expect(
      compactionStepPosition(
        compaction(progress({ phase: "saving", step: null, toolsOffered: false })),
        [],
      ),
    ).toBeNull();
  });

  test("without server progress the live step number stands alone", () => {
    expect(compactionStepPosition(compaction(null), [])).toBeNull();
    expect(compactionStepPosition(compaction(null), [segment(1), segment(2)])).toEqual({
      step: 2,
      max: null,
    });
  });

  test("the attempt shows only once the note is asked for again", () => {
    expect(compactionRetry(compaction(progress()))).toBeNull();
    expect(compactionRetry(compaction(null))).toBeNull();
    expect(
      compactionRetry(compaction(progress({ attempt: 2, retryReason: "empty" }))),
    ).toEqual({ attempt: 2, max: 2 });
  });
});
