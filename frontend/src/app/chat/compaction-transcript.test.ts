// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { expect, test } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import { readRetryState, transcriptText } from "./types";

function entry(
  id: number,
  kind: AgentEntrySchema["kind"],
  data: Record<string, unknown>,
  model: AgentEntrySchema["model"],
): AgentEntrySchema {
  return {
    by_run_id: 1,
    speaker: null,
    tool_status: null,
    commit_seq: id,
    conversation_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    data,
    edits: null,
    head_entry_id: null,
    id,
    kind,
    model,
  };
}

function user(id: number, text: string, data: Record<string, unknown> = {}) {
  return entry(id, "pi.user", data, [{ role: "user", content: text }]);
}

function assistant(id: number, text: string, data: Record<string, unknown> = {}) {
  return entry(id, "pi.assistant", data, [{ role: "assistant", content: text }]);
}

function request(id: number, runId: string) {
  return entry(id, "pi.compaction-request", { compaction_run_id: runId }, [
    { role: "user", content: "<compaction_request>Write a handoff note.</compaction_request>" },
  ]);
}

function boundary(id: number, runId: string) {
  return entry(
    id,
    "pi.compaction",
    { compaction_run_id: runId, compaction_status: "agent_summary" },
    [{ role: "user", content: "<compaction><summary>note</summary></compaction>" }],
  );
}

const STOPPED_STEP = { finish_reason: "cancelled" };

test("the transcript leaves out the compaction turn and carried copies", () => {
  const text = transcriptText(
    [
      user(1, "What did Mira play?"),
      request(2, "run-a"),
      assistant(3, "## Goal\n- the handoff", {
        compaction_run_id: "run-a",
        compaction_handoff: true,
      }),
      boundary(4, "run-a"),
      user(5, "What did Mira play?", { carried_from_entry_id: 1 }),
      assistant(6, "The nocturne."),
    ],
    "en",
  );
  expect(text).toBe(
    [
      "User: What did Mira play?",
      "(Tidied up the earlier conversation)",
      "Assistant: The nocturne.",
    ].join("\n\n"),
  );
});

test("a stopped manual compaction never offers Retry of an answered message", () => {
  const state = readRetryState(
    [
      user(1, "Hello"),
      assistant(2, "Hi there."),
      request(3, "run-b"),
      assistant(4, "Open threads", { ...STOPPED_STEP, compaction_run_id: "run-b" }),
    ],
    null,
    "en",
  );
  expect(state.retryable).toBe(false);
  expect(state.lastUserText).toBe("Hello");
});

test("a stream failure after a compaction still finds the unanswered message", () => {
  const entries = [
    user(1, "Hello"),
    request(2, "run-c"),
    assistant(3, "## Goal", { compaction_run_id: "run-c", compaction_handoff: true }),
    boundary(4, "run-c"),
    user(5, "Hello", { carried_from_entry_id: 1 }),
  ];
  const state = readRetryState(entries, { detail: "The stream closed." }, "en");
  expect(state.retryable).toBe(true);
  expect(state.reason).toBe("stream_failure");
  expect(state.lastUserText).toBe("Hello");

  // The compaction's own reply is not an answer to the message either way.
  const answered = readRetryState(
    [...entries, assistant(6, "Hi.")],
    { detail: "The stream closed." },
    "en",
  );
  expect(answered.retryable).toBe(false);
});

test("a failed answer stays retryable after a manual compaction", () => {
  const state = readRetryState(
    [
      user(1, "Hello"),
      assistant(2, "", {
        finish_reason: "error",
        error: { code: "provider_error", detail: "The endpoint failed." },
      }),
      request(3, "run-d"),
      assistant(4, "## Goal", { compaction_run_id: "run-d", compaction_handoff: true }),
      boundary(5, "run-d"),
    ],
    null,
    "en",
  );
  expect(state.retryable).toBe(true);
  expect(state.reason).toBe("assistant_failure");
  expect(state.errorCode).toBe("provider_error");
});
