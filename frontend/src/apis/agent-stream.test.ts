// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  parseAgentAttachSnapshot,
  parseAgentStreamFrame,
  stepRetryKind,
} from "./agent-stream";

function frame(event: string, data: Record<string, unknown>): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}`;
}

describe("step_retry frames", () => {
  test("keep the server's recovery kind", () => {
    const event = parseAgentStreamFrame(
      frame("step_retry", {
        reason: "output_limit",
        kind: "continue",
        retry: 1,
        max_retries: 1,
        delay_s: 0,
        discarded: false,
        provider: null,
      }),
    );
    expect(event?.type).toBe("step_retry");
    if (event?.type === "step_retry") {
      expect(event.data.kind).toBe("continue");
      expect(event.data.discarded).toBe(false);
    }
  });

  test("older frames without a kind fall back by reason", () => {
    const outputLimit = parseAgentStreamFrame(
      frame("step_retry", { reason: "output_limit", retry: 1, discarded: true }),
    );
    const overloaded = parseAgentStreamFrame(
      frame("step_retry", { reason: "provider_overloaded", retry: 2, discarded: true }),
    );
    expect(outputLimit?.type === "step_retry" && outputLimit.data.kind).toBe(
      "compaction",
    );
    expect(overloaded?.type === "step_retry" && overloaded.data.kind).toBe(
      "reconnect",
    );
  });

  test("an unknown kind is treated like a missing one", () => {
    expect(stepRetryKind("teleport", "provider_timeout")).toBe("reconnect");
    expect(stepRetryKind(null, "output_limit")).toBe("compaction");
    expect(stepRetryKind("tool_retry", "output_limit")).toBe("tool_retry");
  });
});

describe("step_failed frames", () => {
  test("carry the stored entry, the provider details, and the recovery", () => {
    const event = parseAgentStreamFrame(
      frame("step_failed", {
        entry_id: 12,
        code: "context_too_long",
        detail: "The provider rejected the context.",
        provider: { category: "context_too_long", status_code: 400 },
        recovery: "compaction",
      }),
    );
    expect(event).toEqual({
      type: "step_failed",
      data: {
        entry_id: 12,
        code: "context_too_long",
        detail: "The provider rejected the context.",
        provider: { category: "context_too_long", status_code: 400 },
        recovery: "compaction",
      },
    });
  });

  test("an unknown recovery reads as a plain retry", () => {
    const event = parseAgentStreamFrame(
      frame("step_failed", { entry_id: 3, code: "output_limit", detail: "x" }),
    );
    expect(event?.type === "step_failed" && event.data.recovery).toBe("retry");
  });
});

describe("compaction frames", () => {
  test("a start carries the turn's limits when the server sends them", () => {
    const event = parseAgentStreamFrame(
      frame("compaction_start", {
        compaction_run_id: "run-a",
        reason: "auto_context_threshold",
        auto: true,
        max_tool_steps: 4,
        max_attempts: 2,
        timeout_s: 300,
      }),
    );
    expect(event).toEqual({
      type: "compaction_start",
      data: {
        compaction_run_id: "run-a",
        reason: "auto_context_threshold",
        auto: true,
        max_tool_steps: 4,
        timeout_s: 300,
      },
    });
    const older = parseAgentStreamFrame(
      frame("compaction_start", { compaction_run_id: null, reason: "manual", auto: false }),
    );
    expect(older?.type === "compaction_start" && older.data.max_tool_steps).toBeNull();
  });

  test("progress is parsed, and an unknown phase is ignored", () => {
    const event = parseAgentStreamFrame(
      frame("compaction_progress", {
        compaction_run_id: "run-a",
        phase: "writing_note",
        attempt: 2,
        max_attempts: 2,
        step: 1,
        max_tool_steps: 4,
        tools_offered: false,
        remaining_s: 211,
        retry_reason: "empty",
        fallback: false,
        fallback_reason: null,
      }),
    );
    expect(event).toEqual({
      type: "compaction_progress",
      data: {
        compaction_run_id: "run-a",
        phase: "writing_note",
        attempt: 2,
        max_attempts: 2,
        step: 1,
        max_tool_steps: 4,
        tools_offered: false,
        remaining_s: 211,
        retry_reason: "empty",
        fallback: false,
        fallback_reason: null,
      },
    });
    expect(
      parseAgentStreamFrame(
        frame("compaction_progress", { compaction_run_id: "run-a", phase: "dreaming", attempt: 1 }),
      ),
    ).toBeNull();
  });
});

describe("attach snapshot", () => {
  test("parses run, entries, approvals and the live flag", () => {
    const snapshot = parseAgentAttachSnapshot(
      JSON.stringify({
        run: { id: 4 },
        entries: [{ id: 1 }, "bad"],
        pending_approvals: [{ id: 9 }],
        live: false,
      }),
    );
    expect(snapshot?.run.id).toBe(4);
    expect(snapshot?.entries).toHaveLength(1);
    expect(snapshot?.pendingApprovals).toHaveLength(1);
    expect(snapshot?.live).toBe(false);
  });

  test("rejects a frame without a run", () => {
    expect(parseAgentAttachSnapshot("{}")).toBeNull();
    expect(parseAgentAttachSnapshot("nope")).toBeNull();
  });
});
