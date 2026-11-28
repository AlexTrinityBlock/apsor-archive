// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { expect, test } from "bun:test";

import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import { splitLiveApprovals } from "./live-approvals";

function approval(id: number, runId: number): AgentApprovalSchema {
  return {
    arguments: {},
    conversation_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    id,
    preview: {},
    requested_at: "2026-01-01T00:00:00Z",
    resolved_at: null,
    resolved_by_entry_id: null,
    run_id: runId,
    status: "pending",
    tool_call_id: `call-${id}`,
    tool_name: "save_memory",
  } as AgentApprovalSchema;
}

test("a live run's pending save_memory follows its user message", () => {
  const split = splitLiveApprovals([approval(1, 7)], { runId: 7 });
  expect(split.before).toEqual([]);
  expect(split.after.map((item) => item.id)).toEqual([1]);
});

test("approvals from an earlier run stay ahead of the live turn", () => {
  const split = splitLiveApprovals([approval(1, 6), approval(2, 7)], {
    runId: 7,
  });
  expect(split.before.map((item) => item.id)).toEqual([1]);
  expect(split.after.map((item) => item.id)).toEqual([2]);
});

test("a live run without an id yet owns no approval", () => {
  const split = splitLiveApprovals([approval(1, 7)], { runId: null });
  expect(split.before.map((item) => item.id)).toEqual([1]);
  expect(split.after).toEqual([]);
});

test("with no live run every approval trails the transcript", () => {
  const split = splitLiveApprovals([approval(1, 6), approval(2, 7)], null);
  expect(split.before).toEqual([]);
  expect(split.after.map((item) => item.id)).toEqual([1, 2]);
});
